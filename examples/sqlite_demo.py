"""Use a stable, read-only dataset with a bounded, retry-safe async fetcher."""

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import BaseModel

from mcp_autopage import Pager, Scope


class Row(BaseModel):
    id: int
    title: str


async def collect(path: Path) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE docs(id INTEGER PRIMARY KEY, title TEXT)")
        db.executemany(
            "INSERT INTO docs VALUES (?,?)", ((i, "春" * 25) for i in range(1, 201))
        )

    reads = []

    def select(offset: int, limit: int) -> list[Row]:
        with closing(sqlite3.connect(path)) as db:
            return [
                Row(id=i, title=title)
                for i, title in db.execute(
                    "SELECT id, title FROM docs ORDER BY id LIMIT ? OFFSET ?",
                    (limit, offset),
                )
            ]

    async def fetch(offset: int, limit: int) -> list[Row]:
        batch = await asyncio.to_thread(select, offset, limit)
        reads.append((offset, limit, len(batch)))
        return batch

    pager = Pager(Row)
    scope = Scope("demo", "docs", "snapshot-1")
    ids: list[int] = []
    cursor = None
    while True:
        page = await pager.page(
            source=fetch, scope=scope, cursor=cursor, max_items=49, max_bytes=3_350
        )
        ids.extend(row.id for row in page.items)
        cursor = page.next_cursor
        if cursor is None:
            break
    assert ids == list(range(1, 201))
    assert all(n <= limit <= 50 for _, limit, n in reads)
    print(
        f"records={len(ids)} reads={len(reads)} rows_fetched={sum(row[2] for row in reads)} "
        f"(offset,limit,returned)={reads}"
    )


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        asyncio.run(collect(Path(tmp) / "docs.sqlite3"))
