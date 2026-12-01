"""Lightweight local FastAPI + Uvicorn server for the `luban web` workbench."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field

from luban.config import LubanConfig, LubanPaths
from luban.runtime import (
    AgentSessionRuntime,
    RuntimeEvent,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from luban.runtime.input_expander import expand_at_references
from luban.storage import SessionArchive, open_checkpointer
from luban.tools import MCPLoader, open_mcp_tools
from luban.utils import atomic_write_text
from luban.web.web_ui import mount_web_ui

logger = logging.getLogger(__name__)


class AttachedFilePayload(BaseModel):
    """A browser-uploaded text/code file attached to a chat turn."""

    name: str = Field(min_length=1, max_length=256)
    content: str = Field(default="", max_length=100_000)


class ChatRequest(BaseModel):
    """JSON payload for `POST /v1/chat`."""

    chat_id: str = Field(default="web-default", min_length=1, max_length=256)
    text: str = Field(min_length=1)
    stream: bool = False
    context_paths: list[str] = Field(default_factory=list, max_length=20)
    attached_files: list[AttachedFilePayload] = Field(default_factory=list, max_length=10)
    workspace_dir: str | None = None


class ThreadUpdateRequest(BaseModel):
    """JSON payload for `PATCH /v1/threads/{thread_id}`."""

    title: str | None = Field(default=None, max_length=200)
    archived: bool | None = None


class WebSessionManager:
    """Minimal chat_id -> thread_id router and per-chat lock for the local Web Workbench."""

    def __init__(self, runtime: AgentSessionRuntime, routes_file: Path) -> None:
        self.runtime = runtime
        self._routes_file = routes_file
        self._routes: dict[str, str] = self._load_routes()
        self._locks: dict[str, asyncio.Lock] = {}

    def _load_routes(self) -> dict[str, str]:
        if not self._routes_file.is_file():
            return {}
        try:
            raw = json.loads(self._routes_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}

    def _save_routes(self) -> None:
        atomic_write_text(
            self._routes_file,
            json.dumps(self._routes, indent=2, sort_keys=True),
            prefix=".routes-",
        )

    def resolve_thread_id(self, chat_id: str) -> str:
        tid = self._routes.get(chat_id)
        if tid is None:
            if chat_id.startswith(("web-", "thread-")) or (
                self.runtime.session_archive.get_thread_transcript(chat_id) is not None
            ):
                tid = chat_id
            else:
                tid = f"web-{uuid.uuid4().hex[:12]}"
            self._routes[chat_id] = tid
            self._save_routes()
        return tid

    def set_thread_id(self, chat_id: str, thread_id: str) -> None:
        self._routes[chat_id] = thread_id
        self._save_routes()

    def remove_routes_for_thread(self, thread_id: str) -> None:
        removed = [k for k, v in self._routes.items() if k == thread_id or v == thread_id]
        if removed:
            for k in removed:
                self._routes.pop(k, None)
            self._save_routes()

    def _lock_for(self, chat_id: str) -> asyncio.Lock:
        lock = self._locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[chat_id] = lock
        return lock

    async def handle_chat(
        self,
        chat_id: str,
        text: str,
        *,
        on_event: Any | None = None,
    ) -> tuple[str, str]:
        """Run a slash command or agent turn for `chat_id` and return `(thread_id, reply_text)`."""
        stripped = text.strip()
        thread_id = self.resolve_thread_id(chat_id)

        if stripped.lower() == "/stop":
            res = await self.runtime.handle_slash_command(thread_id, stripped)
            return thread_id, res.output

        async with self._lock_for(chat_id):
            thread_id = self.resolve_thread_id(chat_id)
            prompt_to_run: str | None = stripped
            pinned_skills: list[str] | None = None

            if stripped.startswith("/"):
                cmd_res = await self.runtime.handle_slash_command(thread_id, stripped)
                if cmd_res.handled:
                    if cmd_res.new_thread_id is not None:
                        self.set_thread_id(chat_id, cmd_res.new_thread_id)
                        thread_id = cmd_res.new_thread_id
                    if cmd_res.pinned_skills:
                        pinned_skills = list(cmd_res.pinned_skills)
                    if cmd_res.forwarded_prompt is None:
                        return thread_id, cmd_res.output
                    prompt_to_run = cmd_res.forwarded_prompt

            completed = await self.runtime.run_turn(
                thread_id,
                prompt_to_run or "",
                on_event=on_event,
                pinned_skills=pinned_skills,
            )
            return thread_id, completed.final_text


def _build_chat_prompt(req: ChatRequest, workspace_dir: Path) -> str:
    """Expand workspace `context_paths`, `@refs`, and uploaded `attached_files` into prompt text."""
    text = req.text
    if text.strip().startswith("/"):
        return text

    # Expand explicit workspace context_paths + inline @refs safely within workspace_dir
    ref_tokens = [f"@{p.strip()}" for p in req.context_paths if p and p.strip()]
    synthetic = f"{' '.join(ref_tokens)}\n{text}" if ref_tokens else text
    expanded, _ = expand_at_references(synthetic, workspace_dir)
    if ref_tokens and expanded.startswith(" ".join(ref_tokens) + "\n"):
        expanded = expanded[len(" ".join(ref_tokens)) + 1 :]

    if req.attached_files:
        blocks: list[str] = []
        used = 0
        for item in req.attached_files:
            remaining = 36_000 - used
            if remaining <= 0:
                break
            body = item.content[: min(12_000, remaining)]
            if len(item.content) > len(body):
                body += f"\n... [truncated {len(item.content) - len(body)} chars] ..."
            block = f'<uploaded_file name="{item.name}">\n{body}\n</uploaded_file>'
            blocks.append(block)
            used += len(block)
        if blocks:
            expanded = (
                f"{expanded}\n\n<uploaded_attachments>\n"
                + "\n\n".join(blocks)
                + "\n</uploaded_attachments>"
            )
    return expanded


def _serialize_event(event: RuntimeEvent) -> tuple[str, dict[str, Any]]:
    if isinstance(event, TextDelta):
        return "delta", {"text": event.text}
    if isinstance(event, ToolCallStart):
        return "tool_start", {"name": event.name, "args": event.args, "call_id": event.call_id}
    if isinstance(event, ToolCallResult):
        return "tool_result", {
            "name": event.name,
            "content": event.content,
            "call_id": event.call_id,
        }
    if isinstance(event, StatusNotice):
        return "status", {"message": event.message}
    if isinstance(event, TurnCompleted):
        return "done", {
            "thread_id": event.thread_id,
            "text": event.final_text,
            "run_id": event.run_id,
            "latency_ms": event.latency_ms,
            "stop_reason": event.stop_reason,
            "tool_calls": event.tool_calls,
        }
    if isinstance(event, TurnError):
        return "error", {"error": event.error}
    return "status", {"message": str(event)}


def _serialize_thread(session: Any, *, message_count: int | None = None) -> dict[str, Any]:
    """Serialize an `ArchivedSession` into the canonical `/v1/threads` API dict."""
    return {
        "thread_id": session.thread_id,
        "session_id": session.session_id,
        "source": session.source,
        "model": session.model,
        "title": session.title,
        "started_at": session.started_at,
        "message_count": session.message_count if message_count is None else message_count,
        "archived": session.end_reason == "archived",
        "workspace_dir": getattr(session, "workspace_dir", "") or "",
    }


def create_web_app(
    runtime: AgentSessionRuntime,
    archive: SessionArchive,
    *,
    bearer_token: str | None = None,
) -> FastAPI:
    """Create the local FastAPI application serving the Web Workbench and chat/config APIs."""
    app = FastAPI(title="Luban Workbench", version="0.1.0")
    sessions = WebSessionManager(runtime, runtime.paths.gateway_routes_file)
    expected_token = bearer_token

    async def _verify_auth(authorization: str | None = Header(default=None)) -> None:
        if not expected_token:
            return
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid Bearer token.",
            )
        provided = authorization.removeprefix("Bearer ").strip()
        if not secrets.compare_digest(provided, expected_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Bearer token.",
            )

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/chat", dependencies=[Depends(_verify_auth)])
    async def chat_endpoint(req: ChatRequest) -> Any:
        if req.workspace_dir and req.workspace_dir.strip():
            requested_ws = str(Path(req.workspace_dir.strip()).expanduser().resolve())
            if requested_ws != str(runtime.workspace_dir.resolve()):
                try:
                    runtime.set_workspace(requested_ws)
                except ValueError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=str(exc),
                    ) from exc
        prompt_text = _build_chat_prompt(req, runtime.workspace_dir)
        if not req.stream:
            try:
                thread_id, reply = await sessions.handle_chat(req.chat_id, prompt_text)
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=str(exc),
                ) from exc
            return {"thread_id": thread_id, "text": reply}

        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        done_emitted = False

        async def _on_event(ev: RuntimeEvent) -> None:
            nonlocal done_emitted
            ev_name, payload = _serialize_event(ev)
            if ev_name == "done":
                done_emitted = True
            await queue.put((ev_name, payload))

        async def _producer() -> None:
            try:
                thread_id, reply = await sessions.handle_chat(
                    req.chat_id, prompt_text, on_event=_on_event
                )
                if not done_emitted:
                    await queue.put(("done", {"thread_id": thread_id, "text": reply}))
            except Exception as exc:  # noqa: BLE001 - forward turn errors over SSE stream
                await queue.put(("error", {"error": str(exc)}))
            finally:
                await queue.put(None)

        async def _sse_stream() -> AsyncIterator[str]:
            task = asyncio.create_task(_producer())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    ev_name, payload = item
                    yield f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            finally:
                if not task.done():
                    task.cancel()

        return StreamingResponse(_sse_stream(), media_type="text/event-stream")

    @app.get("/v1/sessions", dependencies=[Depends(_verify_auth)])
    async def list_sessions(
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        items = archive.browse_sessions(limit=limit, include_cron=False)
        return {
            "sessions": [
                {
                    "session_id": s.session_id,
                    "thread_id": s.thread_id,
                    "source": s.source,
                    "model": s.model,
                    "title": s.title,
                    "started_at": s.started_at,
                    "message_count": s.message_count,
                }
                for s in items
            ]
        }

    @app.get("/v1/threads", dependencies=[Depends(_verify_auth)])
    async def list_threads(
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        items = archive.list_threads(limit=limit, include_cron=False)
        return {"threads": [_serialize_thread(s) for s in items]}

    @app.patch("/v1/threads/{thread_id}", dependencies=[Depends(_verify_auth)])
    async def update_thread_endpoint(thread_id: str, req: ThreadUpdateRequest) -> dict[str, Any]:
        if req.title is None and req.archived is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Must provide 'title' or 'archived'.",
            )
        updated = False
        if req.title is not None:
            cleaned_title = req.title.strip()
            if not cleaned_title:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Title must not be empty.",
                )
            updated = archive.rename_thread(thread_id, cleaned_title) or updated
        if req.archived is not None:
            updated = archive.set_thread_archived(thread_id, archived=req.archived) or updated
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Thread '{thread_id}' not found.",
            )
        result = archive.get_thread_transcript(thread_id)
        assert result is not None
        sess, msgs = result
        return {"thread": _serialize_thread(sess, message_count=len(msgs))}

    @app.get("/v1/threads/{thread_id}", dependencies=[Depends(_verify_auth)])
    async def get_thread_detail(thread_id: str) -> dict[str, Any]:
        result = archive.get_thread_transcript(thread_id)
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Thread '{thread_id}' not found.",
            )
        session, messages = result
        return {
            "thread": _serialize_thread(session, message_count=len(messages)),
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "tool_name": m.tool_name,
                    "created_at": m.created_at,
                }
                for m in messages
            ],
        }

    @app.delete("/v1/threads/{thread_id}", dependencies=[Depends(_verify_auth)])
    async def delete_thread_endpoint(thread_id: str) -> dict[str, Any]:
        deleted = archive.delete_thread(thread_id)
        sessions.remove_routes_for_thread(thread_id)
        if deleted == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Thread '{thread_id}' not found.",
            )
        return {"thread_id": thread_id, "deleted": deleted}

    @app.get("/v1/threads/{thread_id}/runs", dependencies=[Depends(_verify_auth)])
    async def list_thread_runs(
        thread_id: str,
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        runs = archive.list_runs(thread_id=thread_id, limit=limit)
        return {
            "runs": [
                {
                    "run_id": r.run_id,
                    "thread_id": r.thread_id,
                    "session_id": r.session_id,
                    "source": r.source,
                    "model": r.model,
                    "started_at": r.started_at,
                    "ended_at": r.ended_at,
                    "latency_ms": r.latency_ms,
                    "stop_reason": r.stop_reason,
                    "input_tokens": r.input_tokens,
                    "output_tokens": r.output_tokens,
                    "cache_read_tokens": r.cache_read_tokens,
                    "tool_calls": r.tool_calls,
                    "error_message": r.error_message,
                }
                for r in runs
            ]
        }

    mount_web_ui(app, runtime, archive, verify_auth=_verify_auth)
    return app


async def serve_web_workbench(
    config: LubanConfig,
    paths: LubanPaths,
    workspace_dir: Path,
    *,
    host: str | None = None,
    port: int | None = None,
    model_override: BaseChatModel | None = None,
) -> None:
    """Start the local `luban web` Uvicorn server and shut down cleanly on SIGINT/SIGTERM."""
    paths.ensure_dirs()
    bind_host = host or config.gateway.host
    bind_port = port if port is not None else config.gateway.port
    bearer_token = (
        os.environ.get(config.gateway.bearer_token_env) or os.environ.get("LUBAN_WEB_TOKEN") or None
    )

    async with (
        open_checkpointer(paths.checkpoints_db) as checkpointer,
        open_mcp_tools(config, loader_cls=MCPLoader) as mcp_tools,
    ):
        archive = SessionArchive(paths.archive_db)
        runtime = AgentSessionRuntime(
            config,
            paths,
            workspace_dir,
            checkpointer,
            model_override=model_override,
            session_archive=archive,
            source="web",
            approval_mode_override="deny_dangerous",
            extra_tools=mcp_tools,
        )
        try:
            if not runtime.is_model_configured:
                logger.warning(
                    "No model API key configured yet. Open http://%s:%s and configure a provider in Settings.",
                    bind_host,
                    bind_port,
                )
            app = create_web_app(runtime, archive, bearer_token=bearer_token)
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host=bind_host,
                    port=bind_port,
                    log_level="info",
                )
            )
            await server.serve()
        finally:
            runtime.close()
            archive.close()


__all__ = ["ChatRequest", "WebSessionManager", "create_web_app", "serve_web_workbench"]
