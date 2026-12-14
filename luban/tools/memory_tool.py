"""长期精选记忆（`MEMORY.md` / `USER.md`）LangChain 工具实现。

本模块将 `CuratedMemoryStore` 的增删改能力封装为可供大模型调用的 `memory` 工具，
使 Agent 能在对话过程中自主维护 `MEMORY.md`（项目与事实记忆）和 `USER.md`（用户偏好记忆）。
所有操作结果均通过 `_serialize_memory_result` 统一序列化为不转义中文的 JSON 字符串，
包含当前条目列表、字符数与上限统计、错误信息及可选的 `drift_backup` 备份路径，方便模型
根据结构化反馈决定后续动作。
"""

from __future__ import annotations

import json
from typing import Any, cast

from langchain_core.tools import BaseTool, tool

from luban.memory import CuratedMemoryStore, MemoryResult, MemoryTarget


def _serialize_memory_result(action: str, result: MemoryResult) -> str:
    """将 `MemoryResult` 序列化为统一的 JSON 字符串。

    Args:
        action: 本次执行的记忆操作名（如 `"add"`、`"replace"`、`"remove"`）。
        result: `CuratedMemoryStore` 返回的结构化操作结果。

    Returns:
        UTF-8 明文 JSON 字符串；仅当 `result.drift_backup` 非 `None` 时包含
        `drift_backup` 字段。
    """
    payload: dict[str, Any] = {
        "success": result.success,
        "action": action,
        "target": result.target,
        "entries": result.entries,
        "char_count": result.char_count,
        "char_limit": result.char_limit,
        "message": result.message,
        "error": result.error,
    }
    if result.drift_backup is not None:
        payload["drift_backup"] = result.drift_backup
    return json.dumps(payload, ensure_ascii=False)


def create_memory_tool(store: CuratedMemoryStore) -> BaseTool:
    """创建绑定到指定 `CuratedMemoryStore` 实例的 `memory` 工具。

    功能描述:
        封装 `store.add`、`store.replace` 和 `store.remove` 三个写操作，对不支持的
        `action` 返回结构化失败 JSON，而不是直接抛出异常中断模型调用链路。

    Args:
        store: 负责读写与字符上限校验的 `CuratedMemoryStore` 实例。

    Returns:
        可直接注册给 LangChain / DeepAgents 使用的 `BaseTool` 实例（工具名 `memory`）。
    """

    @tool("memory")
    def memory_tool(
        action: str,
        target: str = "memory",
        content: str = "",
        old_text: str = "",
    ) -> str:
        """Manage curated long-term memory entries in MEMORY.md or USER.md.

        Args:
            action: Operation to perform: "add", "replace", or "remove".
            target: Target memory file: "memory" (MEMORY.md) or "user" (USER.md).
            content: Entry text for "add" or replacement text for "replace".
            old_text: Unique substring matching the existing entry for "replace" or "remove".
        """
        mem_target = cast(MemoryTarget, target)
        if action == "add":
            return _serialize_memory_result(action, store.add(mem_target, content))
        if action == "replace":
            return _serialize_memory_result(action, store.replace(mem_target, old_text, content))
        if action == "remove":
            return _serialize_memory_result(action, store.remove(mem_target, old_text))
        return json.dumps(
            {
                "success": False,
                "action": action,
                "target": target,
                "error": f"Unsupported memory action {action!r}. Expected 'add', 'replace', or 'remove'.",
            },
            ensure_ascii=False,
        )

    return memory_tool
