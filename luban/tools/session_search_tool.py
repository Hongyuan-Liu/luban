"""三模式历史会话检索（`browse`、`discover`、`scroll`）LangChain 工具实现。

本模块将 `SessionArchive` 的历史会话查询能力封装为 `session_search` 工具，帮助 Agent 在
需要回忆过往对话或排查历史决策时按需检索归档记录。工具根据传入参数自动切换三种模式：
传入 `query` 时执行全文检索（`discover`）并默认排除当前 `thread_id`；传入 `session_id`
与 `around_message_id` 时按消息锚点读取上下文窗口（`scroll`）；两者均未传入时列出近期
会话摘要（`browse`）。所有分支统一返回包含 `success` 和 `mode` 字段的 JSON 字符串。
"""

from __future__ import annotations

import json
from dataclasses import asdict

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool

from luban.storage import SessionArchive
from luban.tools._utils import DEFAULT_TOOL_CONFIG, resolve_tool_thread_id


def create_session_search_tool(
    archive: SessionArchive,
    current_thread_id: str | None = None,
) -> BaseTool:
    """创建绑定到指定 `SessionArchive` 的 `session_search` 工具实例。

    功能描述:
        构造支持 `discover`、`scroll`、`browse` 三种模式的检索工具闭包；在 `discover`
        模式下优先通过 `resolve_tool_thread_id` 从当前 `RunnableConfig` 或 LangGraph 上下文
        动态解析活跃 `thread_id`，解析不到时再回退到静态参数 `current_thread_id`，用于按需
        过滤当前对话自身的消息。

    Args:
        archive: 提供历史会话浏览、全文检索与消息窗口读取能力的 `SessionArchive` 实例。
        current_thread_id: 可选的静态当前 `thread_id`，在运行时未提供动态配置时作为回退值。

    Returns:
        可直接注册给 LangChain / DeepAgents 使用的 `BaseTool` 实例（工具名 `session_search`）。
    """

    @tool("session_search")
    def session_search_tool(
        query: str | None = None,
        session_id: str | None = None,
        around_message_id: int | None = None,
        limit: int | None = None,
        window: int = 5,
        exclude_current_thread: bool = True,
        config: RunnableConfig = DEFAULT_TOOL_CONFIG,
    ) -> str:
        """Search, browse, or scroll archived session transcripts.

        Mode is inferred automatically from arguments:
        - Pass `query` for full-text `discover` search across past sessions.
        - Pass `session_id` and `around_message_id` to `scroll` messages around an anchor.
        - Pass neither to `browse` recent archived sessions.
        """
        cleaned_query = query.strip() if query is not None else ""
        if cleaned_query:
            effective_limit = 5 if limit is None else limit
            active_thread_id = resolve_tool_thread_id(config, default=current_thread_id)
            exclude_tid = active_thread_id if exclude_current_thread else None
            hits = archive.search_discover(
                cleaned_query,
                limit=effective_limit,
                window=window,
                exclude_thread_id=exclude_tid,
            )
            return json.dumps(
                {
                    "success": True,
                    "mode": "discover",
                    "query": cleaned_query,
                    "hits": [asdict(hit) for hit in hits],
                },
                ensure_ascii=False,
            )

        if session_id is not None or around_message_id is not None:
            if not session_id or around_message_id is None:
                return json.dumps(
                    {
                        "success": False,
                        "mode": "scroll",
                        "error": "Both 'session_id' and 'around_message_id' are required for scroll mode.",
                    },
                    ensure_ascii=False,
                )
            try:
                scroll_win = archive.scroll_messages(session_id, around_message_id, window=window)
            except ValueError as exc:
                return json.dumps(
                    {"success": False, "mode": "scroll", "error": str(exc)},
                    ensure_ascii=False,
                )
            return json.dumps(
                {"success": True, "mode": "scroll", **asdict(scroll_win)},
                ensure_ascii=False,
            )

        effective_limit = 10 if limit is None else limit
        sessions = archive.browse_sessions(limit=effective_limit, include_cron=False)
        return json.dumps(
            {
                "success": True,
                "mode": "browse",
                "sessions": [asdict(sess) for sess in sessions],
            },
            ensure_ascii=False,
        )

    return session_search_tool
