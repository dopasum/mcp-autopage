"""Compare result sizing with fixed batches using a real local stdio server."""

import asyncio
import json
import sys
from pathlib import Path
from time import perf_counter

import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel

from mcp_autopage import Page, Pager, Scope

BUDGET = 16_384
BATCH = 50
SERIES = ("abc", "日本語", "🍎🥝🍊")


class Row(BaseModel):
    id: int
    title: str


data = {
    label: [
        Row(id=i, title=label * (500 if i % 17 == 0 else 20)) for i in range(1, 201)
    ]
    for label in SERIES
}
server = FastMCP("Local result sizing", log_level="WARNING")
pager = Pager(Row)


@server.tool()
async def budgeted(label: str, cursor: str | None = None) -> Page[Row]:
    return await pager.page(
        source=data[label],
        cursor=cursor,
        scope=Scope("demo", "budgeted", label),
        max_items=BATCH,
        max_bytes=BUDGET,
    )


@server.tool()
async def fixed(label: str, cursor: str | None = None) -> Page[Row]:
    # Keep both the envelope and the cursor length identical for comparison.
    return await pager.page(
        source=data[label],
        cursor=cursor,
        scope=Scope("demo", "fixed", label),
        max_items=BATCH,
        max_bytes=1_000_000,
    )


async def benchmark() -> None:
    params = StdioServerParameters(
        command=sys.executable, args=[str(Path(__file__).resolve()), "--server"]
    )
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        for label in SERIES:
            for name in ("budgeted", "fixed"):
                schema = tools[name].outputSchema
                assert schema and "items" in schema["properties"]
                validator = jsonschema.validators.validator_for(schema)(schema)
                rows, sizes = [], []
                args = {"label": label}
                start = perf_counter()
                while True:
                    result = await client.call_tool(name, args)
                    assert not result.isError, result.content
                    # Independent UTF-8 count on the client, including both copies.
                    wire = json.dumps(
                        result.model_dump(
                            mode="json", by_alias=True, exclude_none=True
                        ),
                        ensure_ascii=False,
                        separators=(",", ":"),
                        allow_nan=False,
                    ).encode()
                    sizes.append(len(wire))
                    if name == "budgeted":
                        assert len(wire) <= BUDGET
                    page = result.structuredContent
                    validator.validate(page)
                    assert page and 0 < len(page["items"]) <= BATCH
                    rows.extend(page["items"])
                    assert len(rows) <= 200
                    if not page["has_more"]:
                        assert page["next_cursor"] is None
                        break
                    assert page["next_cursor"]
                    args["cursor"] = page["next_cursor"]
                assert rows == [r.model_dump() for r in data[label]]
                print(
                    f"{label} {name}: records={len(rows)} pages={len(sizes)} "
                    f"max={max(sizes)} over={sum(n > BUDGET for n in sizes)} "
                    f"seconds={perf_counter() - start:.3f} bytes={sizes}"
                )


if __name__ == "__main__":
    if sys.argv[1:] == ["--server"]:
        server.run(transport="stdio")
    else:
        asyncio.run(benchmark())
