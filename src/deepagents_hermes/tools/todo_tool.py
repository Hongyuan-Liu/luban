"""In-session structured todo list LangChain tool."""

from __future__ import annotations

import json
import threading
from typing import Any

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool

from deepagents_hermes.tools._utils import DEFAULT_TOOL_CONFIG, resolve_tool_thread_id

_VALID_STATUSES = frozenset({"pending", "in_progress", "completed", "cancelled"})


def _normalize_item(
    raw: dict[str, Any], fallback_id: str
) -> tuple[dict[str, str] | None, str | None]:
    content = str(raw.get("content", "")).strip()
    if not content:
        return None, "Each todo item must have non-empty 'content'."
    item_id = str(raw.get("id", "")).strip() or fallback_id
    status = str(raw.get("status", "pending")).strip() or "pending"
    if status not in _VALID_STATUSES:
        allowed = ", ".join(sorted(_VALID_STATUSES))
        return None, f"Invalid todo status {status!r}; expected one of [{allowed}]."
    return {"id": item_id, "content": content, "status": status}, None


def _next_available_id(existing_ids: set[str], start: int) -> str:
    candidate = start
    while str(candidate) in existing_ids:
        candidate += 1
    return str(candidate)


def _counts(items: list[dict[str, str]]) -> dict[str, int]:
    summary = {status: 0 for status in sorted(_VALID_STATUSES)}
    for item in items:
        summary[item["status"]] = summary.get(item["status"], 0) + 1
    return summary


def create_todo_tool() -> BaseTool:
    """Create a stateful per-thread `todo` tool."""
    lock = threading.Lock()
    states: dict[str, list[dict[str, str]]] = {}

    def _response(
        action: str,
        state: list[dict[str, str]],
        *,
        message: str = "",
    ) -> str:
        snapshot = [dict(item) for item in state]
        return json.dumps(
            {
                "success": True,
                "action": action,
                "items": snapshot,
                "total": len(snapshot),
                "counts": _counts(snapshot),
                "message": message,
            },
            ensure_ascii=False,
        )

    @tool("todo")
    def todo_tool(
        action: str = "get",
        items: list[dict[str, Any]] | None = None,
        id: str | None = None,
        content: str | None = None,
        status: str | None = None,
        config: RunnableConfig = DEFAULT_TOOL_CONFIG,
    ) -> str:
        """Track and update structured tasks for the current session.

        Args:
            action: One of "get", "list", "set", "add", "update", or "clear".
            items: List of `{id, content, status}` dicts for "set" or "add".
            id: Task ID for single-item "add" or "update".
            content: Task description for single-item "add" or "update".
            status: Task status ("pending", "in_progress", "completed", "cancelled").
        """
        thread_id = resolve_tool_thread_id(config, default="default") or "default"
        with lock:
            state = states.setdefault(thread_id, [])
            if action in ("get", "list"):
                return _response(action, state)

            if action == "clear":
                state.clear()
                return _response(action, state, message="Cleared todo list.")

            if action == "set":
                if items is None:
                    return json.dumps(
                        {
                            "success": False,
                            "action": action,
                            "error": "'items' is required for set.",
                        },
                        ensure_ascii=False,
                    )
                normalized: list[dict[str, str]] = []
                seen_ids: set[str] = set()
                for idx, raw in enumerate(items, start=1):
                    if not isinstance(raw, dict):
                        return json.dumps(
                            {
                                "success": False,
                                "action": action,
                                "error": "Each item must be a dict.",
                            },
                            ensure_ascii=False,
                        )
                    entry, err = _normalize_item(raw, _next_available_id(seen_ids, idx))
                    if err is not None or entry is None:
                        return json.dumps(
                            {"success": False, "action": action, "error": err},
                            ensure_ascii=False,
                        )
                    if entry["id"] in seen_ids:
                        return json.dumps(
                            {
                                "success": False,
                                "action": action,
                                "error": f"Duplicate todo id {entry['id']!r}.",
                            },
                            ensure_ascii=False,
                        )
                    seen_ids.add(entry["id"])
                    normalized.append(entry)
                state[:] = normalized
                return _response(action, state, message=f"Set {len(state)} todo item(s).")

            if action == "add":
                existing_ids = {item["id"] for item in state}
                to_add = list(items) if items is not None else []
                if not to_add and content is not None:
                    to_add = [
                        {
                            "id": id or _next_available_id(existing_ids, len(state) + 1),
                            "content": content,
                            "status": status or "pending",
                        }
                    ]
                if not to_add:
                    return json.dumps(
                        {
                            "success": False,
                            "action": action,
                            "error": "Provide 'items' or 'content' for add.",
                        },
                        ensure_ascii=False,
                    )
                added: list[dict[str, str]] = []
                for raw in to_add:
                    if not isinstance(raw, dict):
                        return json.dumps(
                            {
                                "success": False,
                                "action": action,
                                "error": "Each item must be a dict.",
                            },
                            ensure_ascii=False,
                        )
                    entry, err = _normalize_item(
                        raw, _next_available_id(existing_ids, len(state) + 1)
                    )
                    if err is not None or entry is None:
                        return json.dumps(
                            {"success": False, "action": action, "error": err},
                            ensure_ascii=False,
                        )
                    if entry["id"] in existing_ids:
                        return json.dumps(
                            {
                                "success": False,
                                "action": action,
                                "error": f"Todo id {entry['id']!r} already exists.",
                            },
                            ensure_ascii=False,
                        )
                    existing_ids.add(entry["id"])
                    added.append(entry)
                state.extend(added)
                return _response(action, state, message=f"Added {len(added)} todo item(s).")

            if action == "update":
                if not id:
                    return json.dumps(
                        {
                            "success": False,
                            "action": action,
                            "error": "'id' is required for update.",
                        },
                        ensure_ascii=False,
                    )
                target = next((item for item in state if item["id"] == id), None)
                if target is None:
                    return json.dumps(
                        {
                            "success": False,
                            "action": action,
                            "error": f"Todo item {id!r} not found.",
                        },
                        ensure_ascii=False,
                    )
                if status is not None:
                    if status not in _VALID_STATUSES:
                        allowed = ", ".join(sorted(_VALID_STATUSES))
                        return json.dumps(
                            {
                                "success": False,
                                "action": action,
                                "error": f"Invalid todo status {status!r}; expected [{allowed}].",
                            },
                            ensure_ascii=False,
                        )
                    target["status"] = status
                if content is not None:
                    cleaned = content.strip()
                    if not cleaned:
                        return json.dumps(
                            {
                                "success": False,
                                "action": action,
                                "error": "Todo 'content' cannot be empty.",
                            },
                            ensure_ascii=False,
                        )
                    target["content"] = cleaned
                return _response(action, state, message=f"Updated todo item {id!r}.")

        return json.dumps(
            {
                "success": False,
                "action": action,
                "error": (
                    f"Unsupported todo action {action!r}. "
                    "Expected 'get', 'list', 'set', 'add', 'update', or 'clear'."
                ),
            },
            ensure_ascii=False,
        )

    return todo_tool
