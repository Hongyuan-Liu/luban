"""Per-chat session router, route persistence, `/stop` cancellation, and runtime factory."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Self

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.types import Checkpointer

from deepagents_hermes.config import HermesConfig, HermesPaths
from deepagents_hermes.gateway.protocol import IncomingMessage, OutgoingMessage
from deepagents_hermes.runtime import AgentSessionRuntime, ApprovalHandler, EventCallback
from deepagents_hermes.storage import SessionArchive

logger = logging.getLogger(__name__)

_STOP_CMD_RE = re.compile(r"^/stop(?:\s+.*)?$", re.IGNORECASE)
_GATEWAY_DISABLED_CMD_RE = re.compile(
    r"^/(model|personality)(?:\s+.*)?$",
    re.IGNORECASE | re.DOTALL,
)


class WebhookRuntimeNotConfiguredError(RuntimeError):
    """Raised when a webhook message arrives without an isolated `webhook_runtime`."""


@dataclass(slots=True)
class GatewayRuntimes:
    """Paired gateway chat runtime (`deny_dangerous`) and read-only webhook runtime."""

    runtime: AgentSessionRuntime
    webhook_runtime: AgentSessionRuntime

    def close(self) -> None:
        """Close both runtimes and any owned archive cleanly."""
        self.webhook_runtime.close()
        self.runtime.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def build_gateway_runtimes(
    config: HermesConfig,
    paths: HermesPaths,
    workspace_dir: Path,
    checkpointer: Checkpointer,
    *,
    session_archive: SessionArchive | None = None,
    cron_store: Any | None = None,
    model_override: BaseChatModel | None = None,
    webhook_model_override: BaseChatModel | None = None,
    extra_tools: Sequence[BaseTool] = (),
    personality: str | None = None,
) -> GatewayRuntimes:
    """Construct consistent gateway chat (`deny_dangerous`) and `webhook_safe` runtimes."""
    runtime = AgentSessionRuntime(
        config,
        paths,
        workspace_dir,
        checkpointer,
        model_override=model_override,
        session_archive=session_archive,
        cron_store=cron_store,
        source="gateway",
        approval_mode_override="deny_dangerous",
        extra_tools=extra_tools,
        personality=personality,
    )
    try:
        webhook_runtime = AgentSessionRuntime(
            config,
            paths,
            workspace_dir,
            checkpointer,
            model_override=(
                webhook_model_override if webhook_model_override is not None else model_override
            ),
            session_archive=runtime.session_archive,
            cron_store=None,
            source="gateway",
            approval_mode_override="deny_dangerous",
            enabled_toolsets=["webhook_safe"],
            read_only_backend=True,
            personality=personality,
        )
    except Exception:
        runtime.close()
        raise
    return GatewayRuntimes(runtime=runtime, webhook_runtime=webhook_runtime)


def _route_key(platform: str, chat_id: str) -> str:
    return f"{platform}:{chat_id}"


def _is_webhook_message(message: IncomingMessage, *, use_webhook: bool) -> bool:
    if use_webhook or message.is_webhook:
        return True
    return message.platform == "webhook" or message.platform.startswith("webhook:")


class SessionRouter:
    """Routes `(platform, chat_id)` to persisted `thread_id`s with per-chat locks."""

    def __init__(
        self,
        routes_file: Path,
        runtime: AgentSessionRuntime,
        *,
        webhook_runtime: AgentSessionRuntime | None = None,
    ) -> None:
        self.routes_file = Path(routes_file)
        self.runtime = runtime
        self.webhook_runtime = webhook_runtime
        self._routes_lock = threading.RLock()
        self._routes: dict[str, str] = self._load_routes()
        self._chat_locks: dict[tuple[str, str], asyncio.Lock] = {}
        self._active_tasks: dict[tuple[str, str], asyncio.Task[Any]] = {}
        self._stop_requested: set[asyncio.Task[Any]] = set()

    def _load_routes(self) -> dict[str, str]:
        if not self.routes_file.is_file():
            return {}
        raw = self.routes_file.read_text(encoding="utf-8").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise TypeError(f"Corrupt gateway routes payload in {self.routes_file}.")
        if "routes" in data and isinstance(data["routes"], dict) and len(data) == 1:
            data = data["routes"]
        return {str(k): str(v) for k, v in data.items() if isinstance(v, str) and v.strip()}

    def _persist_routes_locked(self) -> None:
        self.routes_file.parent.mkdir(parents=True, exist_ok=True)
        rendered = json.dumps(self._routes, indent=2, sort_keys=True, ensure_ascii=False)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=self.routes_file.parent,
                prefix=".gateway_routes.",
                suffix=".tmp",
                delete=False,
                encoding="utf-8",
            ) as handle:
                tmp_path = Path(handle.name)
                handle.write(rendered)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, self.routes_file)
        except BaseException:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def _set_thread(self, platform: str, chat_id: str, thread_id: str) -> str:
        key = _route_key(platform, chat_id)
        with self._routes_lock:
            self._routes[key] = thread_id
            self._persist_routes_locked()
        return thread_id

    def _get_chat_lock(self, platform: str, chat_id: str) -> asyncio.Lock:
        key = (platform, chat_id)
        lock = self._chat_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._chat_locks[key] = lock
        return lock

    def get_or_create_thread(self, platform: str, chat_id: str) -> str:
        """Return the persistent `thread_id` for `(platform, chat_id)`, creating one if absent."""
        key = _route_key(platform, chat_id)
        with self._routes_lock:
            existing = self._routes.get(key)
            if existing:
                return existing
            created = f"thread-{uuid.uuid4().hex[:12]}"
            self._routes[key] = created
            self._persist_routes_locked()
            return created

    def rotate_thread(self, platform: str, chat_id: str) -> str:
        """End any active archive segment for `(platform, chat_id)` and persist a fresh thread."""
        key = _route_key(platform, chat_id)
        with self._routes_lock:
            old_thread = self._routes.get(key)
            if old_thread:
                new_thread = self.runtime.rotate_session_thread(old_thread)
            else:
                new_thread = f"thread-{uuid.uuid4().hex[:12]}"
            self._routes[key] = new_thread
            self._persist_routes_locked()
            return new_thread

    async def cancel_active(self, platform: str, chat_id: str) -> bool:
        """Cancel the currently active turn on `(platform, chat_id)` without acquiring its lock."""
        turn_task = self._active_tasks.get((platform, chat_id))
        if turn_task is None or turn_task.done():
            return False
        self._stop_requested.add(turn_task)
        turn_task.cancel()
        return True

    async def dispatch(
        self,
        message: IncomingMessage,
        *,
        approval_handler: ApprovalHandler | None = None,
        on_event: EventCallback | None = None,
        use_webhook: bool = False,
    ) -> OutgoingMessage:
        """Dispatch an inbound message, serializing normal turns per chat and handling `/stop`."""
        is_webhook = _is_webhook_message(message, use_webhook=use_webhook)
        if is_webhook:
            if self.webhook_runtime is None:
                raise WebhookRuntimeNotConfiguredError(
                    "Webhook requests require `webhook_runtime` configured with `webhook_safe`."
                )
            target_runtime = self.webhook_runtime
        else:
            target_runtime = self.runtime

        stripped = message.text.strip()
        if not is_webhook and _STOP_CMD_RE.match(stripped):
            cancelled = await self.cancel_active(message.platform, message.chat_id)
            thread_id = self.get_or_create_thread(message.platform, message.chat_id)
            msg = (
                "Cancellation requested for active turn."
                if cancelled
                else "No active turn to stop."
            )
            return OutgoingMessage(
                platform=message.platform,
                chat_id=message.chat_id,
                text=msg,
                metadata={"thread_id": thread_id, "cancelled": cancelled},
            )

        chat_key = (message.platform, message.chat_id)
        chat_lock = self._get_chat_lock(message.platform, message.chat_id)
        async with chat_lock:
            thread_id = self.get_or_create_thread(message.platform, message.chat_id)
            prompt = message.text
            pinned_skills: list[str] | None = None

            if not is_webhook and stripped.startswith("/"):
                if (shared_cmd_match := _GATEWAY_DISABLED_CMD_RE.match(stripped)) is not None:
                    cmd_name = shared_cmd_match.group(1).lower()
                    return OutgoingMessage(
                        platform=message.platform,
                        chat_id=message.chat_id,
                        text=(
                            f"/{cmd_name} is disabled on shared gateway sessions "
                            "to prevent cross-chat state mutation."
                        ),
                        metadata={"thread_id": thread_id, "error": True},
                    )
                try:
                    cmd_res = await target_runtime.handle_slash_command(thread_id, message.text)
                except Exception as exc:  # noqa: BLE001 - return clean message instead of HTTP 500
                    logger.warning(
                        "Slash command failed on %s:%s (thread=%s): %s",
                        message.platform,
                        message.chat_id,
                        thread_id,
                        exc,
                    )
                    return OutgoingMessage(
                        platform=message.platform,
                        chat_id=message.chat_id,
                        text=f"Command failed: {exc}",
                        metadata={"thread_id": thread_id, "error": True},
                    )
                if cmd_res.handled:
                    if cmd_res.new_thread_id is not None:
                        self._set_thread(message.platform, message.chat_id, cmd_res.new_thread_id)
                        return OutgoingMessage(
                            platform=message.platform,
                            chat_id=message.chat_id,
                            text=cmd_res.output,
                            metadata={"thread_id": cmd_res.new_thread_id},
                        )
                    if cmd_res.forwarded_prompt is None:
                        return OutgoingMessage(
                            platform=message.platform,
                            chat_id=message.chat_id,
                            text=cmd_res.output,
                            metadata={
                                "thread_id": thread_id,
                                "pinned_skills": cmd_res.pinned_skills or [],
                            },
                        )
                    prompt = cmd_res.forwarded_prompt
                    pinned_skills = cmd_res.pinned_skills

            turn_task = asyncio.create_task(
                target_runtime.run_turn(
                    thread_id,
                    prompt,
                    on_event=on_event,
                    approval_handler=approval_handler,
                    pinned_skills=pinned_skills,
                )
            )
            self._active_tasks[chat_key] = turn_task
            try:
                completed = await turn_task
            except asyncio.CancelledError:
                if not turn_task.done():
                    turn_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await turn_task
                if turn_task in self._stop_requested:
                    return OutgoingMessage(
                        platform=message.platform,
                        chat_id=message.chat_id,
                        text="Turn cancelled.",
                        metadata={"thread_id": thread_id, "cancelled": True},
                    )
                raise
            finally:
                self._stop_requested.discard(turn_task)
                if self._active_tasks.get(chat_key) is turn_task:
                    self._active_tasks.pop(chat_key, None)

            return OutgoingMessage(
                platform=message.platform,
                chat_id=message.chat_id,
                text=completed.final_text,
                metadata={
                    "thread_id": completed.thread_id,
                    "pinned_skills": pinned_skills or [],
                },
            )


__all__ = [
    "GatewayRuntimes",
    "SessionRouter",
    "WebhookRuntimeNotConfiguredError",
    "build_gateway_runtimes",
]
