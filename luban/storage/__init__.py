"""Luban 存储包：提供检查点状态恢复与可检索会话归档的双轨 SQLite 存储。

各模块职责一览：
- `checkpointer.py`: 封装 LangGraph 异步 SQLite 检查点管理器 `open_checkpointer`，负责对话
  运行状态的保存与恢复；
- `models.py`: 定义会话归档库的建表 SQL、查询语句、不可变结果数据类与纯查询/切片辅助函数；
- `session_archive.py`: 提供线程安全的 `SessionArchive`，基于 SQLite 与 FTS5 保存原始消息、
  压缩分段链、每轮运行指标和 Token 用量，并支持跨会话全文检索。
"""

from __future__ import annotations

from luban.storage.checkpointer import open_checkpointer
from luban.storage.session_archive import (
    ArchivedMessage,
    ArchivedRun,
    ArchivedSession,
    DiscoveryHit,
    ScrollWindow,
    SessionArchive,
    UsageTotals,
)

__all__ = [
    "ArchivedMessage",
    "ArchivedRun",
    "ArchivedSession",
    "DiscoveryHit",
    "ScrollWindow",
    "SessionArchive",
    "UsageTotals",
    "open_checkpointer",
]
