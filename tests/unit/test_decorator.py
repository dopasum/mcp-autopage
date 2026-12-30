"""Checks for the in-memory snapshot and authorization boundary."""

from __future__ import annotations

import inspect
from typing import get_type_hints

import pytest
from pydantic import BaseModel

from mcp_autopage import InvalidCursor, Page, Pager, Scope, paginate


class Row(BaseModel):
    tags: list[int]


SCOPE = Scope("reader", "list", "all")


async def test_snapshots_are_isolated_from_external_changes_and_other_tools():
    pager = Pager(Row)
    rows = [Row(tags=[n]) for n in range(4)]

    async def load() -> list[Row]:
        return rows

    wrap = paginate(pager, scope=lambda: SCOPE, max_items=1)
    first_tool = wrap(load)
    second_tool = wrap(load)
    cursor = (await first_tool()).next_cursor
    assert cursor
    rows[1].tags.append(100)
    with pytest.raises(InvalidCursor):
        await second_tool(cursor=cursor)
    with pytest.raises(InvalidCursor):
        await pager.page(source=rows, scope=SCOPE, cursor=cursor)
    second = await first_tool(cursor=cursor)
    second.items[0].tags.append(200)
    assert (await first_tool(cursor=cursor)).items == [Row(tags=[1])]


async def test_recheck_permissions_with_keyword_only_defaults_on_every_request():
    authorized = True
    attempts = []
    loads = []

    async def authorize(query, sort):
        attempts.append((query, sort))
        if not authorized:
            raise PermissionError
        return Scope("reader", "list", f"{query}/{sort}")

    @paginate(Pager(Row), scope=authorize, max_items=1)
    async def search(query: str, *, sort: str = "asc") -> list[Row]:
        """Search tags."""
        loads.append((query, sort))
        return [Row(tags=[1]), Row(tags=[2])]

    assert inspect.iscoroutinefunction(search)
    assert search.__name__ == "search"
    assert inspect.getdoc(search) == "Search tags."
    assert get_type_hints(search) == {
        "query": str,
        "sort": str,
        "cursor": str | None,
        "return": Page[Row],
    }
    assert (
        inspect.signature(search).parameters["cursor"].kind
        == inspect.Parameter.KEYWORD_ONLY
    )
    cursor = (await search("q")).next_cursor
    authorized = False
    with pytest.raises(PermissionError):
        await search(query="q", cursor=cursor)
    assert attempts == [("q", "asc")] * 2
    assert loads == [("q", "asc")]


def test_unsupported_signatures_fail_at_registration():
    wrap = paginate(Pager(Row), scope=lambda: SCOPE)

    async def reserved(cursor: str) -> list[Row]:
        return []

    async def wrong_model() -> list[int]:
        return []

    async def variadic(**kwargs: str) -> list[Row]:
        return []

    for target in (reserved, wrong_model, variadic, list):
        with pytest.raises(TypeError):
            wrap(target)


async def test_local_model_forward_reference():
    class LocalRecord(BaseModel):
        value: str

    @paginate(Pager(LocalRecord), scope=lambda: SCOPE)
    async def search() -> list[LocalRecord]:
        return [LocalRecord(value="local")]

    result = await search()
    assert type(result) is Page[LocalRecord]
