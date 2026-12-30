"""End-to-end checks. All measurements use decoded client results only."""

import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import jsonschema
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent


@asynccontextmanager
async def connect():
    server = StdioServerParameters(
        command=sys.executable,
        args=[str(Path(__file__).with_name("fixture_server.py"))],
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        await session.initialize()
        yield session


def response_size(response):
    # Include both representations, JSON escaping, metadata and cursor.
    return len(
        json.dumps(
            response.model_dump(mode="json", by_alias=True, exclude_none=True),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )


@pytest.mark.parametrize("text", ["abc", "日本語", "🍎🥝🍊"])
async def test_recover_every_record_and_measure_wire_result(text):
    async with connect() as client:
        await collect(client, text)


async def collect(client, text):
    tools = (await client.list_tools()).tools
    schema = next(t.outputSchema for t in tools if t.name == "explicit")
    assert set(schema["properties"]) >= {"items", "next_cursor", "has_more"}
    validator = jsonschema.validators.validator_for(schema)(schema)
    seen = []
    sizes = []
    cursor = None
    for _ in range(200):
        response = await client.call_tool("explicit", {"query": text, "cursor": cursor})
        assert not response.isError, response.content
        page = response.structuredContent
        validator.validate(page)
        assert response.content and all(
            isinstance(x, TextContent) for x in response.content
        )
        assert 1 <= len(page["items"]) <= 50
        seen.extend(page["items"])
        sizes.append(response_size(response))
        assert sizes[-1] <= 16_384
        if not page["has_more"]:
            assert page["next_cursor"] is None
            break
        assert page["next_cursor"] and cursor != page["next_cursor"]
        cursor = page["next_cursor"]
    else:
        pytest.fail("the server never reached the terminal page")

    expected = [
        {"id": i, "title": text * (20 if i % 17 else 500)} for i in range(1, 201)
    ]
    assert seen == expected
    print(f"{text}: {len(seen)} records, {len(sizes)} pages, peak {max(sizes)} bytes")


async def test_typed_decorator_scope_retry_and_no_repeated_work():
    async with connect() as client:
        await verify_decorator(client)


async def verify_decorator(client):
    tools = (await client.list_tools()).tools
    tool = next(t for t in tools if t.name == "cached")
    inputs = tool.inputSchema
    assert inputs["properties"]["start"]["default"] == 1
    assert inputs["properties"]["query"]["type"] == "string"
    assert "cursor" in inputs["properties"]
    assert inputs["required"] == ["query"]
    assert tool.outputSchema["properties"]["items"]["type"] == "array"

    query = '"line\n\\日'
    args = {"query": query, "start": 3}
    first = await client.call_tool("cached", args)
    assert not first.isError, first.content
    page = first.structuredContent
    jsonschema.validate(page, tool.outputSchema)
    assert page["items"][0] == {"id": 3, "title": query * 20}
    next_args = {**args, "cursor": page["next_cursor"]}
    for bad in [{"query": "other"}, {"start": 4}]:
        assert (await client.call_tool("cached", next_args | bad)).isError
    assert (
        await client.call_tool(
            "explicit", {"query": query, "cursor": next_args["cursor"]}
        )
    ).isError
    for _ in range(2):
        result = await client.call_tool("cached", next_args)
        assert not result.isError, result.content
        jsonschema.validate(result.structuredContent, tool.outputSchema)
        assert result.structuredContent["items"][0]["id"] == page["items"][-1]["id"] + 1
    count = await client.call_tool("call_count", {})
    assert count.structuredContent["result"] == 1


async def test_sdk_exact_boundaries_nested_null_dates_and_escaped_text():
    async with connect() as client:
        tools = (await client.list_tools()).tools
        schema = next(t.outputSchema for t in tools if t.name == "nested")
        for count, error in [(0, "BudgetTooSmall"), (1, "RecordTooLarge")]:
            args = {"count": count, "budget": 4096}
            initial = await client.call_tool("nested", args)
            assert not initial.isError
            measured = response_size(initial)
            args["budget"] = measured
            exact = await client.call_tool("nested", args)
            assert not exact.isError and response_size(exact) == measured
            obj = exact.structuredContent
            assert json.loads(exact.content[0].text) == obj
            jsonschema.validate(obj, schema)
            assert len(obj["items"]) == count
            if count:
                assert obj["items"][0] == {
                    "author": {"id": 7, "title": '日"line\n🍎\\'},
                    "published_at": "2020-02-29T00:00:00Z",
                    "archived_at": None,
                }
            args["budget"] -= 1
            failed = await client.call_tool("nested", args)
            assert failed.isError and error in failed.content[0].text


async def test_schema_uses_the_serialized_shape_for_nested_records():
    async with connect() as client:
        schemas = {t.name: t.outputSchema for t in (await client.list_tools()).tools}
        for name in ("measurements", "cached_measurements"):
            schema = schemas[name]
            response = await client.call_tool(name, {})
            assert not response.isError, response.content
            page = response.structuredContent
            assert page["items"] == [{"measurement": {"recordId": 7, "value": "42 mm"}}]
            assert json.loads(response.content[0].text) == page
            jsonschema.validate(page, schema)
            assert "internal" not in schema["$defs"]["Measurement"]["properties"]
