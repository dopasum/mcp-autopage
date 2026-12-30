"""Budgeted pages for the FastMCP implementation in the MCP Python SDK v1."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from math import isfinite
from secrets import token_urlsafe
from time import monotonic
from typing import Generic, Literal, TypeAlias, TypeVar, cast

from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel
from pydantic.json_schema import (
    DEFAULT_REF_TEMPLATE,
    GenerateJsonSchema,
    JsonSchemaMode,
    JsonSchemaValue,
)
from pydantic_core import to_json

T = TypeVar("T", bound=BaseModel)
Fetch: TypeAlias = Callable[[int, int], Awaitable[Sequence[T]]]
TokenCounter: TypeAlias = Callable[[str], int]


class Page(BaseModel, Generic[T]):
    """A typed tool result. A null cursor marks the end of the collection."""

    items: list[T]
    next_cursor: str | None
    has_more: bool

    @classmethod
    def model_json_schema(
        cls,
        by_alias: bool | None = True,
        ref_template: str = DEFAULT_REF_TEMPLATE,
        schema_generator: type[GenerateJsonSchema] = GenerateJsonSchema,
        mode: JsonSchemaMode = "serialization",
        *,
        union_format: Literal["any_of", "primitive_type_array"] = "any_of",
    ) -> JsonSchemaValue:
        """Describe serialized records by default, as required by tool outputs."""
        # FastMCP requests the default schema but serializes with by_alias=True.
        # Propagate the mode to nested models, including custom field serializers.
        return super().model_json_schema(
            by_alias=True if by_alias is None else by_alias,
            ref_template=ref_template,
            schema_generator=schema_generator,
            mode=mode,
            union_format=union_format,
        )


@dataclass(frozen=True, slots=True)
class Scope:
    """Server-selected principal, tool name and canonical query or snapshot key."""

    user: str
    tool: str
    query: str

    def __post_init__(self) -> None:
        if not all(isinstance(x, str) for x in (self.user, self.tool, self.query)):
            raise TypeError("Scope values must be strings")
        if not self.user or not self.tool:
            raise ValueError("Scope requires a user and a tool")


class InvalidCursor(ValueError):
    """Unknown, expired, evicted or mismatched cursor."""


class BudgetTooSmall(ValueError):
    """An empty result cannot fit the configured budget."""


class RecordTooLarge(BudgetTooSmall):
    """No nonempty prefix fits the configured budget."""


def result_json(page: Page[T]) -> str:
    """Serialize the successful FastMCP CallToolResult, excluding JSON-RPC framing."""
    text = to_json(page, fallback=str, indent=2).decode()
    result = CallToolResult(
        content=[TextContent(type="text", text=text)],
        structuredContent=page.model_dump(mode="json", by_alias=True),
    )
    return result.model_dump_json(by_alias=True, exclude_none=True)


@dataclass(frozen=True, slots=True)
class _SnapshotSource(Generic[T]):
    """A small list loader, invoked only when starting a decorated search."""

    owner: object
    load: Callable[[], Awaitable[list[T]]]


@dataclass(frozen=True, slots=True)
class _Resume(Generic[T]):
    scope: Scope
    offset: int
    expires: float
    parent: str | None
    owner: object | None
    snapshot: tuple[T, ...] | None


def _positive(value: int, name: str) -> None:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer")


class Pager(Generic[T]):
    """In-memory continuation store. Share one instance per event loop."""

    def __init__(
        self,
        model: type[T],
        *,
        ttl_seconds: float = 300,
        max_cursors: int = 1024,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be finite and positive")
        _positive(max_cursors, "max_cursors")
        self.model = model
        # Materialize the concrete generic so Pydantic honors the record schema.
        self.page_type = cast(type[Page[T]], Page.__class_getitem__(model))
        self._ttl = ttl_seconds
        self._capacity = max_cursors
        self._clock = clock
        self._states: OrderedDict[str, _Resume[T]] = OrderedDict()

    async def page(
        self,
        *,
        source: Sequence[T] | Fetch[T],
        scope: Scope,
        cursor: str | None = None,
        max_bytes: int = 16_384,
        max_items: int = 50,
        max_tokens: int | None = None,
        count_tokens: TokenCounter | None = None,
    ) -> Page[T]:
        """Return a fitting prefix of a stable sequence or async offset source.

        Authorize each call before passing the server-derived scope. A fetcher
        must honor (offset, limit), returning fewer than limit only at EOF.
        It may reread a suffix on subsequent calls and must be safe to retry.
        """
        return await self._page(
            source, scope, cursor, max_bytes, max_items, max_tokens, count_tokens
        )

    def _expire(self) -> None:
        now = self._clock()
        while self._states and next(iter(self._states.values())).expires <= now:
            self._states.popitem(last=False)

    async def _page(
        self,
        source: Sequence[T] | Fetch[T] | _SnapshotSource[T],
        scope: Scope,
        cursor: str | None,
        max_bytes: int,
        max_items: int,
        max_tokens: int | None,
        count_tokens: TokenCounter | None,
    ) -> Page[T]:
        _positive(max_bytes, "max_bytes")
        _positive(max_items, "max_items")
        if max_tokens is not None:
            _positive(max_tokens, "max_tokens")
            if count_tokens is None:
                raise ValueError("max_tokens requires count_tokens")
        if not isinstance(scope, Scope):
            raise TypeError("Pass a server-derived Scope")

        self._expire()
        owner = source.owner if isinstance(source, _SnapshotSource) else None
        offset = 0
        snapshot: tuple[T, ...] | None = None
        if cursor is not None:
            state = self._states.get(cursor)
            if not state or state.scope != scope or state.owner is not owner:
                raise InvalidCursor(
                    "InvalidCursor: restart the search without a cursor"
                )
            offset, snapshot = state.offset, state.snapshot

        limit = max_items + 1
        rows: Sequence[T]
        if isinstance(source, _SnapshotSource):
            if snapshot is None:
                snapshot = tuple(
                    row.model_copy(deep=True) for row in await source.load()
                )
            # Do not expose mutable objects from the saved snapshot.
            rows = [
                row.model_copy(deep=True) for row in snapshot[offset : offset + limit]
            ]
        elif callable(source):
            rows = await source(offset, limit)
        else:
            rows = source[offset : offset + limit]
        if len(rows) > limit:
            raise ValueError("The source exceeded its requested limit")

        # No awaits between deciding the continuation and saving it. Reuse an
        # active child token on retries, including overlapping calls.
        self._expire()
        previous = (
            {
                state.offset: key
                for key, state in self._states.items()
                if state.parent == cursor
            }
            if cursor is not None
            else {}
        )
        fresh = token_urlsafe(24)

        def candidate(n: int) -> Page[T]:
            more = n < len(rows)
            key = previous.get(offset + n, fresh) if more else None
            return self.page_type(items=list(rows[:n]), next_cursor=key, has_more=more)

        def fits(page: Page[T]) -> bool:
            body = result_json(page)
            if len(body.encode("utf-8")) > max_bytes:
                return False
            if max_tokens is None or count_tokens is None:
                return True
            used = count_tokens(body)
            if type(used) is not int or used < 0:
                raise ValueError("count_tokens must return a nonnegative integer")
            return used <= max_tokens

        # The terminal result can be smaller than a shorter nonterminal
        # prefix because it omits the token. Always test it separately.
        if len(rows) <= max_items:
            final = candidate(len(rows))
            if fits(final):
                return final
            if not rows:
                raise BudgetTooSmall("BudgetTooSmall: raise the empty result budget")

        # Fixed-width opaque tokens make nonterminal byte counts monotone.
        # Arbitrary token counters have no such guarantee.
        upper = min(max_items, len(rows) - 1)
        best: Page[T] | None = None
        if max_tokens is None:
            lower = 1
            while lower <= upper:
                mid = (lower + upper) // 2
                page = candidate(mid)
                if fits(page):
                    best = page
                    lower = mid + 1
                else:
                    upper = mid - 1
        else:
            for size in range(upper, 0, -1):
                page = candidate(size)
                if fits(page):
                    best = page
                    break

        if best is None:
            raise RecordTooLarge(
                f"RecordTooLarge at offset {offset}: raise the byte or token budget "
                "or project large fields out of the search result"
            )
        if best.next_cursor == fresh:
            self._states[fresh] = _Resume(
                scope,
                offset + len(best.items),
                self._clock() + self._ttl,
                cursor,
                owner,
                snapshot,
            )
            while len(self._states) > self._capacity:
                self._states.popitem(last=False)
        return best
