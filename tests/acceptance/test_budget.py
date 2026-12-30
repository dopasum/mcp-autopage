"""Public API invariants for byte, token and continuation budgets."""

import asyncio
import json
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from mcp_autopage import (
    BudgetTooSmall,
    InvalidCursor,
    Page,
    Pager,
    RecordTooLarge,
    Scope,
)


class Detail(BaseModel):
    created_at: datetime
    note: str | None = None


class Row(BaseModel):
    id: int
    detail: Detail


def row(number: int) -> Row:
    return Row(
        id=number,
        detail=Detail(
            created_at=datetime(2024, 5, 1, tzinfo=UTC),
            note='日本語 "quoted"\n\\🍎' if number % 2 else None,
        ),
    )


SCOPE = Scope(user="alice", tool="list", query="all")


def serialized(page: Page[Row]) -> str:
    """Independently reconstruct FastMCP's two representations."""
    obj = page.model_dump(mode="json", by_alias=True)
    text = json.dumps(obj, ensure_ascii=False, indent=2)
    return json.dumps(
        {
            "content": [{"type": "text", "text": text}],
            "structuredContent": obj,
            "isError": False,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


@pytest.mark.parametrize(
    "rows,error", [([], BudgetTooSmall), ([row(1)], RecordTooLarge)]
)
async def test_exact_budget_and_one_byte_short(rows, error):
    pager = Pager(Row)
    args = {"source": rows, "scope": SCOPE, "cursor": None}
    expected = Page[Row](items=rows, next_cursor=None, has_more=False)
    wire = serialized(expected)
    bytes_needed = len(wire.encode())
    actual = await pager.page(**args, max_bytes=bytes_needed)
    assert actual == expected
    if rows:
        assert isinstance(actual.items[0].detail.created_at, datetime)
    with pytest.raises(error):
        await pager.page(**args, max_bytes=bytes_needed - 1)
    with pytest.raises(error):
        await pager.page(
            **args, max_bytes=bytes_needed, max_tokens=len(wire) - 1, count_tokens=len
        )


async def test_huge_row_cannot_be_silently_skipped():
    rows = [row(1), row(2), row(3)]
    rows[1].detail.note = "🍎" * 20_000
    pager = Pager(Row)
    args = {"source": rows, "scope": SCOPE, "max_bytes": 16_384}
    first = await pager.page(**args, cursor=None)
    assert first.items == rows[:1] and first.has_more
    with pytest.raises(RecordTooLarge):
        await pager.page(**args, cursor=first.next_cursor)


@pytest.mark.parametrize("binding_constraint", ["bytes", "tokens"])
async def test_lookahead_is_bounded_and_does_not_advance_cursor(binding_constraint):
    pager = Pager(Row)
    source = [row(i) for i in range(1, 201)]
    probe = await pager.page(
        source=source, scope=SCOPE, max_items=13, max_bytes=65_536, cursor=None
    )
    assert probe.items == source[:13] and probe.has_more
    budget = serialized(probe)
    reads = []

    async def fetch(offset, limit):
        reads.append((offset, limit))
        await asyncio.sleep(0)
        return source[offset : offset + limit]

    args = {
        "source": fetch,
        "scope": SCOPE,
        "max_items": 49,
        "max_bytes": len(budget.encode()) if binding_constraint == "bytes" else 65_536,
        "max_tokens": len(budget) if binding_constraint == "tokens" else 65_536,
        "count_tokens": len,
    }
    first = await pager.page(**args, cursor=None)
    assert reads == [(0, 50)]
    assert first.items == source[:13] and first.has_more
    left, right = await asyncio.gather(
        pager.page(**args, cursor=first.next_cursor),
        pager.page(**args, cursor=first.next_cursor),
    )
    assert reads[1:] == [(13, 50), (13, 50)]
    assert left.items == right.items and left.items[0] == row(14)
    for page in [first, left, right]:
        wire = serialized(page)
        assert len(wire.encode()) <= args["max_bytes"]
        assert len(wire) <= args["max_tokens"]


async def test_scope_expiry_and_capacity():
    now = 0.0
    pager = Pager(Row, clock=lambda: now, ttl_seconds=10, max_cursors=2)
    args = {"source": [row(1), row(2)], "max_items": 1, "max_bytes": 4096}

    async def request(cursor=None, scope=SCOPE):
        return await pager.page(**args, cursor=cursor, scope=scope)

    cursor = (await request()).next_cursor
    assert cursor
    for other in [
        Scope(user="bob", tool="list", query="all"),
        Scope(user="alice", tool="delete", query="all"),
        Scope(user="alice", tool="list", query="other"),
    ]:
        with pytest.raises(InvalidCursor):
            await request(cursor, scope=other)
    for invalid in ["", "forged", cursor + "x"]:
        with pytest.raises(InvalidCursor):
            await request(invalid)
    assert (await request(cursor)).items == [row(2)]
    now = 11.0
    with pytest.raises(InvalidCursor):
        await request(cursor)
    old = (await request()).next_cursor
    await request()
    latest = (await request()).next_cursor
    with pytest.raises(InvalidCursor):
        await request(old)
    assert (await request(latest)).items == [row(2)]
