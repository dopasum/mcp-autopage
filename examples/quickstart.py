"""Use an explicit Page return type, or adapt an async function for small lists."""

import asyncio

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel

from mcp_autopage import Page, Pager, Scope, paginate


class User(BaseModel):
    id: int
    name: str


mcp = FastMCP("Directory")
pager = Pager(User)
users = [User(id=n, name=f"Ada {n}") for n in range(1, 5)]


@mcp.tool()
async def search(query: str, cursor: str | None = None) -> Page[User]:
    rows = [user for user in users if query in user.name]
    return await pager.page(
        source=rows,
        scope=Scope("demo", "search", query),
        cursor=cursor,
        max_items=2,
        max_bytes=16_384,
    )


@mcp.tool()
@paginate(pager, scope=lambda query: Scope("demo", "lookup", query), max_items=2)
async def lookup(query: str) -> list[User]:
    return [user for user in users if query in user.name]


async def main() -> None:
    first = await search("Ada")
    last = await search("Ada", first.next_cursor)
    assert first.has_more and last.next_cursor is None
    assert first.items + last.items == users
    print(first.model_dump_json())
    print(last.model_dump_json())


if __name__ == "__main__":
    asyncio.run(main())
