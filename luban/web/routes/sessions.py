"""历史归档会话检索与完整记录查询路由模块。

背景与职责：
    Web 工作台需要支持在浏览器里浏览过往对话列表、按关键词搜索历史消息片段，以及点开某次
    会话查看完整消息记录。本模块基于 `SessionArchive` 封装只读的 FastAPI 路由：
    - `GET /v1/sessions/search`：空查询词时按时间浏览最近会话，有查询词时返回带上下文锚点
      消息的全文检索结果；
    - `GET /v1/sessions/{session_id}`：按 `session_id` 返回对应会话元数据与全部消息列表。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status

from luban.storage import SessionArchive


def build_sessions_router(
    archive: SessionArchive,
    *,
    auth_dep: Sequence[Any],
) -> APIRouter:
    """构建 `/v1/sessions/search` 与 `/v1/sessions/{session_id}` 路由集合。

    Args:
        archive: 历史会话归档仓库实例，提供会话浏览、全文检索与记录读取能力。
        auth_dep: 注入到整个路由器的 FastAPI 鉴权依赖列表（例如 Bearer Token 校验）。

    Returns:
        APIRouter: 已注册历史会话检索与详情接口的 FastAPI 路由器。
    """
    router = APIRouter(dependencies=list(auth_dep))

    @router.get("/v1/sessions/search")
    async def search_sessions(
        q: str = Query(default="", max_length=500),
        limit: int = Query(default=15, ge=1, le=50),
    ) -> dict[str, Any]:
        """按关键词搜索历史归档会话，或无关键词时浏览最近非定时任务会话。

        功能描述：
            - 当去除空白后的 `q` 为空时，走浏览模式（`mode="browse"`），调用
              `archive.browse_sessions(limit=limit, include_cron=False)` 返回最近会话列表；
            - 当 `q` 非空时，走检索模式（`mode="discover"`），调用 `archive.search_discover`
              取命中消息前后各 3 条上下文，并从命中消息截取最多 240 字符作为预览片段 `snippet`。

        Args:
            q: 搜索关键词，允许为空字符串，最大长度 500。
            limit: 返回结果条数上限，范围 1 到 50，默认 15。

        Returns:
            dict[str, Any]: 浏览模式返回 `{"mode": "browse", "sessions": [...]}`；
            检索模式返回 `{"mode": "discover", "query": ..., "hits": [...]}`。
        """
        query = q.strip()
        if not query:
            sessions = archive.browse_sessions(limit=limit, include_cron=False)
            return {"mode": "browse", "sessions": [asdict(item) for item in sessions]}
        hits = archive.search_discover(query, limit=limit, window=3)
        formatted_hits: list[dict[str, Any]] = []
        for hit in hits:
            anchor_msg = next(
                (m for m in hit.anchor_messages if m.id == hit.matched_message_id),
                hit.anchor_messages[0] if hit.anchor_messages else None,
            )
            snippet = anchor_msg.content[:240] if anchor_msg is not None else ""
            formatted_hits.append(
                {
                    "session_id": hit.session_id,
                    "thread_id": hit.thread_id,
                    "source": hit.source,
                    "title": hit.title,
                    "snippet": snippet,
                    "matched_message_id": hit.matched_message_id,
                    "anchor_messages": [asdict(m) for m in hit.anchor_messages],
                }
            )
        return {
            "mode": "discover",
            "query": query,
            "hits": formatted_hits,
        }

    @router.get("/v1/sessions/{session_id}")
    async def session_transcript(session_id: str) -> dict[str, Any]:
        """按 `session_id` 查询单个归档会话的元数据与完整消息记录。

        Args:
            session_id: 目标归档会话 ID。

        Returns:
            dict[str, Any]: 包含 `session` 元数据字典与 `messages` 消息列表字典。

        Raises:
            HTTPException: 当指定 `session_id` 不存在时返回 404 错误。
        """
        result = archive.get_session_transcript(session_id)
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session '{session_id}' not found.",
            )
        session, messages = result
        return {
            "session": asdict(session),
            "messages": [asdict(m) for m in messages],
        }

    return router


__all__ = ["build_sessions_router"]
