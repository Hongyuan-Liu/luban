"""FastAPI HTTP & Webhook adapter with optional timing-safe Bearer authentication and SSE."""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from deepagents_hermes.cron import CronStore
from deepagents_hermes.gateway.protocol import IncomingMessage, MessageHandler, OutgoingMessage
from deepagents_hermes.gateway.router import SessionRouter, WebhookRuntimeNotConfiguredError
from deepagents_hermes.gateway.web_ui import mount_web_ui
from deepagents_hermes.runtime import (
    RuntimeEvent,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from deepagents_hermes.storage import SessionArchive


class ChatRequest(BaseModel):
    """Inbound payload for `POST /v1/chat`."""

    chat_id: str = "default"
    user_id: str = "http-user"
    text: str
    stream: bool = False
    metadata: dict[str, Any] = Field(default_factory=dict)


def _format_sse(event_name: str, payload: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _encode_runtime_event(event: RuntimeEvent) -> str | None:
    if isinstance(event, TextDelta):
        return _format_sse("text_delta", {"type": "text_delta", "text": event.text})
    if isinstance(event, ToolCallStart):
        return _format_sse(
            "tool_call_start",
            {
                "type": "tool_call_start",
                "name": event.name,
                "args": event.args,
                "call_id": event.call_id,
            },
        )
    if isinstance(event, ToolCallResult):
        return _format_sse(
            "tool_call_result",
            {
                "type": "tool_call_result",
                "name": event.name,
                "content": event.content,
                "call_id": event.call_id,
            },
        )
    if isinstance(event, StatusNotice):
        return _format_sse("status", {"type": "status", "message": event.message})
    if isinstance(event, TurnCompleted):
        return _format_sse(
            "done",
            {
                "type": "done",
                "thread_id": event.thread_id,
                "reply": event.final_text,
            },
        )
    if isinstance(event, TurnError):
        return _format_sse("error", {"type": "error", "error": event.error})
    return None


def _build_webhook_prompt(source: str, payload: dict[str, Any]) -> str:
    raw_text = payload.get("text")
    if not isinstance(raw_text, str) or not raw_text.strip():
        for alt_key in ("prompt", "message"):
            alt_val = payload.get(alt_key)
            if isinstance(alt_val, str) and alt_val.strip():
                raw_text = alt_val
                break
    event_name = payload.get("event")
    if isinstance(raw_text, str) and raw_text.strip():
        if isinstance(event_name, str) and event_name.strip():
            return f"[webhook:{source} event={event_name.strip()}] {raw_text.strip()}"
        return f"[webhook:{source}] {raw_text.strip()}"
    return f"[webhook:{source}] {json.dumps(payload, ensure_ascii=False)}"


def create_http_app(
    router: SessionRouter,
    archive: SessionArchive,
    *,
    bearer_token: str | None = None,
    cron_store: CronStore | None = None,
) -> FastAPI:
    """Create the FastAPI application exposing health, chat, webhook, and session endpoints."""
    app = FastAPI(title="DeepAgents-Hermes Gateway", version="0.1.0")
    expected_token = bearer_token if bearer_token else None

    async def _verify_auth(authorization: str | None = Header(default=None)) -> None:
        if expected_token is None:
            return
        if not authorization:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing Bearer token.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        scheme, sep, token = authorization.partition(" ")
        if not sep or scheme.lower() != "bearer" or not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Authorization header.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not hmac.compare_digest(token.encode("utf-8"), expected_token.encode("utf-8")):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Bearer token.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "webhook_enabled": router.webhook_runtime is not None,
        }

    @app.post("/v1/chat", dependencies=[Depends(_verify_auth)])
    async def chat(req: ChatRequest) -> Any:
        sanitized_metadata = {k: v for k, v in req.metadata.items() if k != "webhook"}
        incoming = IncomingMessage(
            platform="http",
            chat_id=req.chat_id,
            user_id=req.user_id,
            text=req.text,
            metadata=sanitized_metadata,
            is_webhook=False,
        )
        if not req.stream:
            outgoing = await router.dispatch(incoming)
            return {
                "platform": outgoing.platform,
                "chat_id": outgoing.chat_id,
                "thread_id": outgoing.metadata.get("thread_id"),
                "reply": outgoing.text,
                "metadata": outgoing.metadata,
            }

        queue: asyncio.Queue[str | None] = asyncio.Queue()
        emitted_terminal = False

        async def _on_event(event: RuntimeEvent) -> None:
            nonlocal emitted_terminal
            if isinstance(event, (TurnCompleted, TurnError)):
                emitted_terminal = True
            encoded = _encode_runtime_event(event)
            if encoded is not None:
                await queue.put(encoded)

        async def _run_turn() -> None:
            try:
                outgoing = await router.dispatch(incoming, on_event=_on_event)
                if not emitted_terminal:
                    await queue.put(
                        _format_sse(
                            "done",
                            {
                                "type": "done",
                                "thread_id": outgoing.metadata.get("thread_id"),
                                "reply": outgoing.text,
                                "metadata": outgoing.metadata,
                            },
                        )
                    )
            except asyncio.CancelledError:
                if not emitted_terminal:
                    await queue.put(
                        _format_sse("status", {"type": "status", "message": "Cancelled"})
                    )
            except Exception as exc:  # noqa: BLE001 - stream error frame to SSE client
                if not emitted_terminal:
                    await queue.put(_format_sse("error", {"type": "error", "error": str(exc)}))
            finally:
                await queue.put(None)

        async def _event_stream() -> AsyncIterator[str]:
            task = asyncio.create_task(_run_turn())
            try:
                while True:
                    chunk = await queue.get()
                    if chunk is None:
                        break
                    yield chunk
            finally:
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task

        return StreamingResponse(
            _event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/v1/webhook/{source}", dependencies=[Depends(_verify_auth)])
    async def webhook(source: str, request: Request) -> dict[str, Any]:
        raw_body = await request.body()
        if not raw_body.strip():
            payload: dict[str, Any] = {}
        else:
            try:
                parsed = json.loads(raw_body)
            except json.JSONDecodeError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Invalid JSON payload: {exc}",
                ) from exc
            payload = parsed if isinstance(parsed, dict) else {"payload": parsed}

        chat_suffix = str(payload.get("chat_id") or source)
        incoming = IncomingMessage(
            platform="webhook",
            chat_id=f"{source}:{chat_suffix}",
            user_id=f"webhook:{source}",
            text=_build_webhook_prompt(source, payload),
            metadata={"webhook": True, "source": source, "payload": payload},
            is_webhook=True,
        )
        try:
            outgoing = await router.dispatch(incoming, use_webhook=True)
        except WebhookRuntimeNotConfiguredError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=str(exc),
            ) from exc

        return {
            "status": "ok",
            "source": source,
            "thread_id": outgoing.metadata.get("thread_id"),
            "reply": outgoing.text,
            "metadata": outgoing.metadata,
        }

    @app.get("/v1/sessions", dependencies=[Depends(_verify_auth)])
    async def list_sessions(
        limit: int = Query(default=20, ge=1, le=200),
        include_cron: bool = True,
    ) -> dict[str, Any]:
        sessions = archive.browse_sessions(limit=limit, include_cron=include_cron)
        return {"sessions": [asdict(item) for item in sessions]}

    mount_web_ui(app, router, archive, verify_auth=_verify_auth, cron_store=cron_store)

    return app


class HttpWebhookAdapter:
    """FastAPI + Uvicorn `ChannelAdapter` serving `/v1/chat`, `/v1/webhook/{source}`, and health."""

    def __init__(
        self,
        router: SessionRouter,
        archive: SessionArchive,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        bearer_token: str | None = None,
        cron_store: CronStore | None = None,
        name: str = "http",
    ) -> None:
        self.name = name
        self.router = router
        self.archive = archive
        self.host = host
        self.port = port
        self.bearer_token = bearer_token
        self.app = create_http_app(
            router,
            archive,
            bearer_token=bearer_token,
            cron_store=cron_store,
        )
        self.sent_messages: list[OutgoingMessage] = []
        self._on_message: MessageHandler | None = None
        self._server: uvicorn.Server | None = None
        self._serve_task: asyncio.Task[None] | None = None

    @property
    def bound_port(self) -> int | None:
        """Return the active TCP port once Uvicorn has bound its listening sockets."""
        if self._server is None or not getattr(self._server, "servers", None):
            return None
        for srv in self._server.servers:
            for sock in getattr(srv, "sockets", ()) or ():
                addr = sock.getsockname()
                if isinstance(addr, tuple) and len(addr) >= 2:
                    return int(addr[1])
        return None

    async def start(self, on_message: MessageHandler) -> None:
        """Launch the embedded Uvicorn server without overriding host signal handlers."""
        self._on_message = on_message
        config = uvicorn.Config(
            self.app,
            host=self.host,
            port=self.port,
            log_level="warning",
            access_log=False,
        )
        server = uvicorn.Server(config)
        # GatewayHost manages SIGINT/SIGTERM for the whole process.
        server.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
        self._server = server
        self._serve_task = asyncio.create_task(server.serve())
        while not server.started:
            if self._serve_task.done():
                await self._serve_task
                break
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        """Request graceful Uvicorn shutdown and await server exit."""
        if self._server is not None:
            self._server.should_exit = True
        if self._serve_task is not None:
            try:
                await asyncio.wait_for(self._serve_task, timeout=5.0)
            except TimeoutError:
                self._serve_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._serve_task
        self._serve_task = None
        self._server = None
        self._on_message = None

    async def send(self, outgoing: OutgoingMessage) -> None:
        """Record outbound notifications targeted at the HTTP channel."""
        self.sent_messages.append(outgoing)


__all__ = [
    "ChatRequest",
    "HttpWebhookAdapter",
    "create_http_app",
]
