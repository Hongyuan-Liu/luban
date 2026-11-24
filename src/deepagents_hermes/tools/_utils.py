"""Shared internal helpers for LangChain tool implementations."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_config

DEFAULT_TOOL_CONFIG: RunnableConfig = cast(RunnableConfig, None)


def _extract_thread_id(candidate: object) -> str | None:
    if isinstance(candidate, Mapping):
        configurable = candidate.get("configurable")
        if isinstance(configurable, Mapping):
            tid = configurable.get("thread_id")
            if tid is not None and str(tid).strip():
                return str(tid)
    return None


def resolve_tool_thread_id(
    config: RunnableConfig | None,
    *,
    default: str | None = None,
) -> str | None:
    """Resolve `configurable['thread_id']` from `config` or active LangGraph context."""
    if (tid := _extract_thread_id(config)) is not None:
        return tid
    try:
        active_cfg = get_config()
    except RuntimeError:
        active_cfg = None
    if (tid := _extract_thread_id(active_cfg)) is not None:
        return tid
    return default


__all__ = ["DEFAULT_TOOL_CONFIG", "resolve_tool_thread_id"]
