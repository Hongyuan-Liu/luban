"""长期记忆模块公开入口，统一导出精选记忆存储与系统提示词渲染接口。

背景与职责：
    本包负责管理智能体跨会话持久化的精选长期记忆（`MEMORY.md`）与用户画像（`USER.md`），
    并将启动时冻结的记忆快照渲染到系统提示词中。集中导出以下接口：
    - `store`：提供 `CuratedMemoryStore`、`MemoryResult`、`MemoryTarget` 及条目分隔符
      `ENTRY_DELIMITER`，负责文件加锁、原子写入、外部改动防护与增删改校验。
    - `formatter`：提供 `render_memory_system_block`，将冻结快照按字符预算格式化为
      系统提示词区块。
"""

from luban.memory.formatter import render_memory_system_block
from luban.memory.store import (
    ENTRY_DELIMITER,
    CuratedMemoryStore,
    MemoryResult,
    MemoryTarget,
)

__all__ = [
    "ENTRY_DELIMITER",
    "CuratedMemoryStore",
    "MemoryResult",
    "MemoryTarget",
    "render_memory_system_block",
]
