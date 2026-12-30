"""Signature-preserving FastMCP adapter for small async list tools."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any, ParamSpec, get_args, get_origin, get_type_hints

from .core import Page, Pager, Scope, T, TokenCounter, _SnapshotSource

P = ParamSpec("P")


def paginate(
    pager: Pager[T],
    *,
    scope: Callable[..., Scope | Awaitable[Scope]],
    max_bytes: int = 16_384,
    max_items: int = 50,
    max_tokens: int | None = None,
    count_tokens: TokenCounter | None = None,
) -> Callable[[Callable[P, Awaitable[list[T]]]], Callable[..., Awaitable[Page[T]]]]:
    """Wrap an async list tool before registering it with FastMCP.

    Adds a keyword-only cursor. The scope callback receives every original
    parameter by name, including defaults, on every request. Check permissions
    there because the list function only runs on the initial request.
    """

    def decorate(
        function: Callable[P, Awaitable[list[T]]],
    ) -> Callable[..., Awaitable[Page[T]]]:
        if not inspect.iscoroutinefunction(function):
            raise TypeError("paginate requires an async function returning list[Model]")
        hints = get_type_hints(
            function, localns={pager.model.__name__: pager.model}, include_extras=True
        )
        output = hints.get("return")
        if get_origin(output) is not list or get_args(output) != (pager.model,):
            raise TypeError("Return annotation must be list[Model] for this pager")
        original = inspect.signature(function)
        params = []
        for name, param in original.parameters.items():
            if name == "cursor" or param.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                raise TypeError("Use named parameters and reserve cursor for paginate")
            params.append(param.replace(annotation=hints.get(name, param.annotation)))
        params.append(
            inspect.Parameter(
                "cursor",
                inspect.Parameter.KEYWORD_ONLY,
                annotation=str | None,
                default=None,
            )
        )
        owner = object()

        @wraps(function)
        async def wrapped(*args: Any, **kwargs: Any) -> Page[T]:
            cursor = kwargs.pop("cursor", None)
            bound = original.bind(*args, **kwargs)
            bound.apply_defaults()
            checked = scope(**bound.arguments)
            current = await checked if inspect.isawaitable(checked) else checked

            async def load() -> list[T]:
                return await function(*args, **kwargs)

            return await pager._page(
                _SnapshotSource(owner, load),
                current,
                cursor,
                max_bytes,
                max_items,
                max_tokens,
                count_tokens,
            )

        # FastMCP reads both the signature and resolved hints. Freeze annotations
        # here while we can resolve forward references in the user's module.
        wrapped.__annotations__ = {
            **hints,
            "cursor": str | None,
            "return": pager.page_type,
        }
        wrapped.__dict__["__signature__"] = original.replace(
            parameters=params, return_annotation=pager.page_type
        )
        return wrapped

    return decorate
