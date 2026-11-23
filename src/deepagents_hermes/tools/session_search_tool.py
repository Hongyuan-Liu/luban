"""Three-mode archived session search LangChain tool (`browse`, `discover`, `scroll`)."""

from __future__ import annotations

import json
from dataclasses import asdict

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool

from deepagents_hermes.storage import SessionArchive
from deepagents_hermes.tools._utils import DEFAULT_TOOL_CONFIG, resolve_tool_thread_id


def create_session_search_tool(
    archive: SessionArchive,
    current_thread_id: str | None = None,
) -> BaseTool:
    """Create the `session_search` tool bound to a `SessionArchive`."""

    @tool("session_search")
    def session_search_tool(
        query: str | None = None,
        session_id: str | None = None,
        around_message_id: int | None = None,
        limit: int | None = None,
        window: int = 5,
        include_cron: bool = True,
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
        sessions = archive.browse_sessions(limit=effective_limit, include_cron=include_cron)
        return json.dumps(
            {
                "success": True,
                "mode": "browse",
                "sessions": [asdict(sess) for sess in sessions],
            },
            ensure_ascii=False,
        )

    return session_search_tool
