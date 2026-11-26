"""Lightweight local FastAPI + Uvicorn server for the `dhermes web` workbench."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import uuid
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field

from deepagents_hermes.config import HermesConfig, HermesPaths
from deepagents_hermes.gateway.web_ui import mount_web_ui
from deepagents_hermes.runtime import (
    AgentSessionRuntime,
    RuntimeEvent,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from deepagents_hermes.storage import SessionArchive, open_checkpointer
from deepagents_hermes.tools import MCPLoader


class ChatRequest(BaseModel):
    """JSON payload for `POST /v1/chat`."""

    chat_id: str = Field(default="web-default", min_length=1, max_length=256)
    text: str = Field(min_length=1)
    stream: bool = False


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
        self._routes_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._routes_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._routes, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self._routes_file)

    def resolve_thread_id(self, chat_id: str) -> str:
        tid = self._routes.get(chat_id)
        if tid is None:
            tid = f"web-{uuid.uuid4().hex[:12]}"
            self._routes[chat_id] = tid
            self._save_routes()
        return tid

    def set_thread_id(self, chat_id: str, thread_id: str) -> None:
        self._routes[chat_id] = thread_id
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
        return "done", {"thread_id": event.thread_id, "text": event.final_text}
    if isinstance(event, TurnError):
        return "error", {"error": event.error}
    return "status", {"message": str(event)}


def create_web_app(
    runtime: AgentSessionRuntime,
    archive: SessionArchive,
    *,
    bearer_token: str | None = None,
) -> FastAPI:
    """Create the local FastAPI application serving the Web Workbench and chat/config APIs."""
    app = FastAPI(title="DeepAgents-Hermes Workbench", version="0.1.0")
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
        if not req.stream:
            try:
                thread_id, reply = await sessions.handle_chat(req.chat_id, req.text)
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=str(exc),
                ) from exc
            return {"thread_id": thread_id, "text": reply}

        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

        async def _on_event(ev: RuntimeEvent) -> None:
            await queue.put(_serialize_event(ev))

        async def _producer() -> None:
            try:
                thread_id, reply = await sessions.handle_chat(
                    req.chat_id, req.text, on_event=_on_event
                )
                if req.text.strip().startswith("/"):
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

    mount_web_ui(app, runtime, archive, verify_auth=_verify_auth)
    return app


async def serve_web_workbench(
    config: HermesConfig,
    paths: HermesPaths,
    workspace_dir: Path,
    *,
    host: str | None = None,
    port: int | None = None,
    model_override: BaseChatModel | None = None,
) -> None:
    """Start the local `dhermes web` Uvicorn server and shut down cleanly on SIGINT/SIGTERM."""
    paths.ensure_dirs()
    bind_host = host or config.gateway.host
    bind_port = port if port is not None else config.gateway.port
    bearer_token = os.environ.get(config.gateway.bearer_token_env) or None

    async with AsyncExitStack() as stack:
        checkpointer = await stack.enter_async_context(open_checkpointer(paths.checkpoints_db))
        enabled = set(config.toolsets.enabled)
        if config.mcp_servers and ("mcp" in enabled or "full" in enabled):
            mcp_loader = await stack.enter_async_context(MCPLoader(config.mcp_servers))
            mcp_tools = list(await mcp_loader.load_tools())
        else:
            mcp_tools = []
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
