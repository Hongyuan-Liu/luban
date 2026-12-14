"""LangChain 工具实现的内部公共辅助模块。

本模块解决工具在运行时获取当前会话 `thread_id` 的问题：在 LangGraph 执行期间，
工具可能显式收到 `RunnableConfig`，也可能依赖当前激活的 LangGraph 上下文。
通过提供 `DEFAULT_TOOL_CONFIG` 默认占位配置与 `resolve_tool_thread_id` 解析函数，
让各工具能够以一致的顺序读取 `configurable["thread_id"]`，避免重复编写容错逻辑。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_config

DEFAULT_TOOL_CONFIG: RunnableConfig = cast(RunnableConfig, None)


def _extract_thread_id(candidate: object) -> str | None:
    """从候选配置对象中提取非空的 `configurable["thread_id"]` 字符串。

    Args:
        candidate: 待解析的配置对象，通常为 `RunnableConfig` 或字典映射。

    Returns:
        提取并转为字符串后的 `thread_id`；若结构不匹配或值为空则返回 `None`。
    """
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
    """按优先级解析当前工具调用所属的 `thread_id`。

    功能描述:
        先尝试从显式传入的 `config` 中读取 `configurable["thread_id"]`；若未取到，
        再调用 LangGraph 的 `get_config()` 从当前运行上下文读取（未处于运行上下文时
        忽略 `RuntimeError`）；两者均缺失时返回 `default`。

    Args:
        config: 工具调用时传入的 `RunnableConfig`，允许为 `None`。
        default: 无法从 `config` 和当前 LangGraph 上下文解析时返回的默认值。

    Returns:
        解析得到的 `thread_id` 字符串；若无可用值则返回 `default`。
    """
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
