"""A real stdio server for black-box tests with the official MCP client."""

from __future__ import annotations

from datetime import UTC, datetime

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, Field, field_serializer

from mcp_autopage import Page, Pager, Scope, paginate


class Record(BaseModel):
    id: int
    title: str


def records(query: str) -> list[Record]:
    return [
        Record(id=i, title=query * (500 if i % 17 == 0 else 20)) for i in range(1, 201)
    ]


server = FastMCP("Acceptance server", log_level="WARNING")
pager = Pager(Record)
calls = 0


class Measurement(BaseModel):
    id: int = Field(serialization_alias="recordId")
    value: int
    internal: str = Field(exclude=True)

    @field_serializer("value")
    def with_unit(self, value: int) -> str:
        return f"{value} mm"


class Sample(BaseModel):
    measurement: Measurement


def sample() -> Sample:
    return Sample(measurement=Measurement(id=7, value=42, internal="omitted"))


@server.tool()
async def measurements() -> Page[Sample]:
    return await Pager(Sample).page(
        source=[sample()], scope=Scope("alice", "measurements", "")
    )


@server.tool()
@paginate(Pager(Sample), scope=lambda: Scope("alice", "cached_measurements", ""))
async def cached_measurements() -> list[Sample]:
    return [sample()]


class Note(BaseModel):
    author: Record
    published_at: datetime
    archived_at: datetime | None = None


@server.tool()
async def nested(count: int, budget: int) -> Page[Note]:
    row = Note(
        author=Record(id=7, title='日"line\n🍎\\'),
        published_at=datetime(2020, 2, 29, tzinfo=UTC),
    )
    return await Pager(Note).page(
        scope=Scope(user="alice", tool="nested", query=""),
        source=[row] if count else [],
        max_bytes=budget,
    )


@server.tool()
async def explicit(
    query: str, cursor: str | None = None, budget: int = 16_384
) -> Page[Record]:
    return await pager.page(
        source=records(query),
        cursor=cursor,
        scope=Scope(user="alice", tool="explicit", query=query),
        max_bytes=budget,
        max_items=50,
    )


@server.tool()
@paginate(
    pager,
    scope=lambda query, start=1: Scope(
        user="alice", tool="cached", query=f"{query}:{start}"
    ),
    max_items=50,
    max_bytes=16_384,
)
async def cached(query: str, start: int = 1) -> list[Record]:
    """Start a search exactly once per initial call."""
    global calls
    calls += 1
    return records(query)[start - 1 :]


@server.tool()
def call_count() -> int:
    return calls


if __name__ == "__main__":
    server.run(transport="stdio")
