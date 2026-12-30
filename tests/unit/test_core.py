"""Counterexamples to prefix selection and replay assumptions."""

import asyncio
import json
from itertools import product

import pytest
from pydantic import BaseModel, Field

from mcp_autopage import (
    InvalidCursor,
    Page,
    Pager,
    RecordTooLarge,
    Scope,
    result_json,
)


class Row(BaseModel):
    n: int
    note: str = Field(default="", serialization_alias="longer_label")


SCOPE = Scope("reader", "list", "all")
ROWS = [Row(n=i, note="日" * i) for i in range(10)]


async def test_terminal_page_can_be_cheaper_than_one_record_and_cursor():
    class Empty(BaseModel):
        pass

    rows = [Empty(), Empty()]
    pager = Pager(Empty)
    target = Page[Empty](items=rows, next_cursor=None, has_more=False)
    cap = len(result_json(target).encode())
    with pytest.raises(RecordTooLarge):
        await pager.page(source=rows, scope=SCOPE, max_items=1, max_bytes=cap)
    assert await pager.page(source=rows, scope=SCOPE, max_bytes=cap) == target


async def test_aliased_fields_and_fastmcp_text_are_counted_twice():
    page = await Pager(Row).page(source=ROWS, scope=SCOPE)
    obj = json.loads(result_json(page))
    assert json.loads(obj["content"][0]["text"]) == obj["structuredContent"]
    assert obj["structuredContent"]["items"][-1]["longer_label"] == ROWS[-1].note


async def test_binary_search_matches_exhaustive_prefix_selection():
    for limit, cap in product([1, 3, 7, 9, 10, 11], range(310, 1401, 41)):
        pager = Pager(Row)
        fits = []
        for n in range(1, min(limit, len(ROWS)) + 1):
            trial = Page[Row](
                items=ROWS[:n],
                next_cursor="a" * 32 if n < len(ROWS) else None,
                has_more=n < len(ROWS),
            )
            if len(result_json(trial).encode()) <= cap:
                fits.append(n)
        call = pager.page(source=ROWS, scope=SCOPE, max_items=limit, max_bytes=cap)
        if fits:
            page = await call
            assert page.items == ROWS[: max(fits)]
            assert len(result_json(page).encode()) <= cap
        else:
            with pytest.raises(RecordTooLarge):
                await call


async def test_counter_may_be_nonmonotone():
    def count(body: str) -> int:
        # A shorter prefix does not necessarily tokenize to fewer tokens.
        n = len(json.loads(body)["structuredContent"]["items"])
        return 1 if n in (2, 8) else 9

    page = await Pager(Row).page(
        source=ROWS, scope=SCOPE, max_tokens=1, count_tokens=count
    )
    assert page.items == ROWS[:8]


async def test_branches_keep_distinct_positions_and_retries_reuse_the_child():
    pager = Pager(Row)

    async def fetch(offset, limit):
        await asyncio.sleep(0)
        return ROWS[offset : offset + limit]

    first = await pager.page(source=fetch, scope=SCOPE, max_items=1)

    async def resume(size):
        return await pager.page(
            source=fetch, scope=SCOPE, max_items=size, cursor=first.next_cursor
        )

    a, b, c = await asyncio.gather(resume(3), resume(4), resume(3))
    assert a == c
    assert a.next_cursor != b.next_cursor
    for page in [a, b]:
        tail = await pager.page(source=fetch, scope=SCOPE, cursor=page.next_cursor)
        assert first.items + page.items + tail.items == ROWS


async def test_validate_before_read_and_reject_overfetch():
    reads = []

    async def fetch(offset, limit):
        reads.append((offset, limit))
        return ROWS

    pager = Pager(Row)
    with pytest.raises(InvalidCursor):
        await pager.page(source=fetch, scope=SCOPE, cursor="bogus")
    assert not reads
    with pytest.raises(ValueError, match="exceeded"):
        await pager.page(source=fetch, scope=SCOPE, max_items=1)
    assert reads == [(0, 2)]


@pytest.mark.parametrize(
    "options",
    [
        {"max_items": 0},
        {"max_items": True},
        {"max_bytes": -1},
        {"max_tokens": 10},
        {"max_tokens": 10, "count_tokens": lambda _: -1},
    ],
)
async def test_bad_budgets(options):
    with pytest.raises(ValueError):
        await Pager(Row).page(source=ROWS, scope=SCOPE, **options)


def test_bad_scope_and_cache():
    with pytest.raises(ValueError):
        Scope("", "tool", "")
    with pytest.raises(TypeError):
        Scope("user", "tool", {})
    with pytest.raises(ValueError):
        Pager(Row, max_cursors=0)
    with pytest.raises(ValueError):
        Pager(Row, ttl_seconds=float("nan"))


def test_input_schema_can_still_be_requested_explicitly():
    record = Page[Row]
    output = record.model_json_schema()["$defs"]["Row"]["properties"]
    assert "longer_label" in output and "note" not in output
    for options in ({"mode": "validation"}, {"by_alias": False}):
        properties = record.model_json_schema(**options)["$defs"]["Row"]["properties"]
        assert "note" in properties and "longer_label" not in properties
