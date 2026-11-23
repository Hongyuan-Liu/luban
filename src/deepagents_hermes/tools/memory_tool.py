"""Curated memory (`MEMORY.md` / `USER.md`) LangChain tool."""

from __future__ import annotations

import json
from typing import Any, Literal, cast

from langchain_core.tools import BaseTool, tool

from deepagents_hermes.memory import CuratedMemoryStore, MemoryResult, MemoryTarget


def _serialize_memory_result(action: str, result: MemoryResult) -> str:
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
    """Create the `memory` tool bound to a `CuratedMemoryStore` instance."""

    @tool("memory")
    def memory_tool(
        action: Literal["add", "replace", "remove"],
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
