"""Async LangGraph SQLite checkpointer wrapper."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


@asynccontextmanager
async def open_checkpointer(db_path: Path) -> AsyncIterator[AsyncSqliteSaver]:
    """Open and initialize an ``AsyncSqliteSaver`` backed by ``db_path``."""
    raw_path = str(db_path)
    if raw_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(raw_path) as saver:
        await saver.setup()
        yield saver
