# MCP AutoPage

[日本語](https://github.com/dopasum/mcp-autopage/blob/main/README.ja.md) · Python 3.11+ · MIT

Return as many complete Pydantic records as fit in one FastMCP result. A client follows
`next_cursor` to read the rest in order.

## Installation

```sh
python -m pip install mcp-autopage
```

The development version is available from [GitHub](https://github.com/dopasum/mcp-autopage).

```sh
python -m pip install https://github.com/dopasum/mcp-autopage/archive/refs/heads/main.zip
```

## Usage

The example below uses a four-row directory and a single demo identity.
[Run the full tool](https://github.com/dopasum/mcp-autopage/blob/main/examples/quickstart.py) or see the [stdio client and server](https://github.com/dopasum/mcp-autopage/blob/main/examples/benchmark.py).

```python
from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel
from mcp_autopage import Page, Pager, Scope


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
```

Run the `python examples/...` commands below from the project root of the extracted [source ZIP](https://github.com/dopasum/mcp-autopage/archive/refs/heads/main.zip).

## Reading a page

By default, `Page[User].model_json_schema()` describes the JSON sent to clients,
including serialization aliases and the declared return types of field serializers.
Use `Page[User].model_json_schema(mode="validation")` to inspect the input schema.

The [official Python SDK's FastMCP](https://py.sdk.modelcontextprotocol.io/v1/) uses the explicit
`Page[User]` annotation to advertise `outputSchema` in `tools/list`. Call `search` with the same
query and the last `structuredContent.next_cursor` on each `tools/call`. Append `items` in order.
Stop when `has_more` is false and `next_cursor` is null. A cursor for listing available tools
belongs to a separate protocol operation. See [MCP tool results](https://modelcontextprotocol.io/specification/latest/server/tools).

Changing `async def search(query: str) -> list[User]` to the example above changes the schema.
Publish a separate `search_paged` tool during migration so old clients can keep reading the old
list result. Update clients to loop before retiring the original. Preserve the concrete model type,
including nested models, optional fields and datetimes.

### Adapting a small list

With the same definitions, register an existing async list function as follows.

```python
from mcp_autopage import paginate


@mcp.tool()
@paginate(pager, scope=lambda query: Scope("demo", "lookup", query), max_items=2)
async def lookup(query: str) -> list[User]:
    return [user for user in users if query in user.name]
```

The wrapper adds a keyword-only `cursor`. It preserves named parameters, defaults and
async behavior in the SDK. The scope callback runs on every call with all original arguments
by name and may be async. The initial request deep-copies the list. Continuations use that
snapshot and never rerun the list function. Each fresh search can retain a separate snapshot.
Reserve `cursor`, avoid variadic and positional-only parameters, and make type hints resolvable.
Static checkers see the page return type but cannot express the added keyword via `ParamSpec`.
Prefer the explicit API for full static argument checking or lazy data.

## Sources, access and consistency

- Check authorization **on every call** before invoking `page`, or in the decorator's scope
  callback. Derive `Scope(user, tool, query)` on the server. Bind the authenticated principal,
  tool, canonical filters, sorting and snapshot version. Never accept a caller-supplied identity.
- Pass a stable sequence or `async fetch(offset, limit) -> Sequence[User]`. A short read must
  mean EOF. The pager reads at most `max_items + 1` rows once per call, including lookahead.
  If 13 of 50 fit, the next offset is 13. The remaining 37 can be read again. The source must
  be retry-safe. A cursor-only upstream needs its own bounded adapter to retain the suffix and
  the upstream cursor per snapshot. Direct use of a one-shot iterator is unsupported.
- Use a unique, stable order and a fixed snapshot. Inserts or deletes between offset reads can
  otherwise duplicate or omit rows. Run `python examples/sqlite_demo.py` for a fixed SQLite
  dataset with bounded queries in a worker thread. Offset scans may still cost database work.
- Keep one pager per event loop. The default store issues opaque random handles, expires each
  after 300 seconds and evicts the oldest above 1,024 (configure `ttl_seconds` and `max_cursors`).
  Retrying a live cursor reads the same offset. Restart, eviction, scope mismatch or use on
  another worker raises `InvalidCursor`. Start a new search and discard partial results.
  Deployments with multiple workers need routing to the owning process or an external design.

## What the budget measures

The default limits are 50 items and 16,384 bytes. `result_json(page)` models the successful
`CallToolResult` in **mcp 1.30.0**. The dependency is pinned because the SDK controls
serialization. Count UTF-8 bytes of compact Pydantic JSON with aliases and `exclude_none=True`,
including both the escaped, indented text copy and structured data, cursor, flags and field names.
The count excludes the JSON-RPC envelope, transport framing, headers, custom middleware and
error responses. Use deterministic serializers and keep the page unchanged after measurement.
Other SDKs and SDK versions need separate validation.

Pass both `max_tokens` and `count_tokens` for a second limit. The callback receives this entire
JSON string and must return a nonnegative integer. For example, pass `count_tokens=len` only
as a **character-count proxy**, never as a model token count. Inject your tokenizer for model
counts. Token counts can be nonmonotonic, so this mode tests candidates from largest down.
Keep `max_items` modest. With byte limits alone, the pager tests a terminal result separately
then searches nonterminal prefixes by size.

`RecordTooLarge` means no nonempty prefix fits. Increase the budget or project out large fields.
`BudgetTooSmall` also covers an empty page that exceeds the budget. Neither failure advances
the cursor. Across MCP, check `isError` and the returned error text before reading items.

## Reproduce the comparison

`python examples/benchmark.py` runs an official local client and stdio server, validates each
page against its schema and independently measures the decoded response. Linux x86-64,
CPython 3.13.13, mcp 1.30.0 and Pydantic 2.14.4. Each series has IDs 1–200 and repeats the
title 20 times, or 500 times at multiples of 17. The fixed baseline allows 50 items with a
nonbinding byte cap and uses the same result format.

| Title | Pages | Peak bytes | Fixed peak bytes | Fixed pages over 16,384 |
|---|---:|---:|---:|---:|
| abc | 5 | 16,297 | 18,897 | 3/4 |
| 日本語 | 12 | 16,377 | 48,177 | 4/4 |
| 🍎🥝🍊 | 23 | 16,257 | 62,817 | 4/4 |

All three returned 200 records in order. See [development and checks](https://github.com/dopasum/mcp-autopage/blob/main/CONTRIBUTING.md).
