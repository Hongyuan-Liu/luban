"""LangGraph 异步 SQLite 检查点上下文管理器封装。

背景与痛点：
    LangGraph 提供的 `AsyncSqliteSaver.from_conn_string` 在打开本地 SQLite 文件前不会自动创建
    不存在的父目录，也不会在进入上下文后自动建表；如果调用方漏掉任一步，首次写入检查点时就会报错。

核心设计：
    通过 `open_checkpointer` 异步上下文管理器统一处理两件事：对非 `:memory:` 路径提前创建父目录，
    打开 `AsyncSqliteSaver` 后立刻执行 `await saver.setup()` 完成表初始化，退出时自动关闭连接。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


@asynccontextmanager
async def open_checkpointer(db_path: Path) -> AsyncIterator[AsyncSqliteSaver]:
    """打开并初始化基于 `db_path` 的 LangGraph 异步 SQLite 检查点保存器。

    Args:
        db_path: SQLite 数据库文件路径；传入 `Path(":memory:")` 时使用内存数据库。

    Yields:
        AsyncSqliteSaver: 已完成 `setup()` 建表初始化的异步检查点保存器实例。
    """
    raw_path = str(db_path)
    if raw_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(raw_path) as saver:
        await saver.setup()
        yield saver
