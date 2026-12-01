"""Unified async session runtime with streaming, HITL resume, undo, and compress."""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.errors import GraphRecursionError
from langgraph.graph import END
from langgraph.types import Checkpointer

from luban.agent import BUILTIN_SKILLS_DIR, LubanAgentBundle, build_luban_agent
from luban.agent.models import (
    ModelNotConfiguredError,
    is_missing_credentials_error,
    unwrap_chat_model,
)
from luban.config import (
    LubanConfig,
    LubanPaths,
    ModelConfig,
    ProviderStore,
    load_env_secrets,
    redact_secrets,
)
from luban.middleware import (
    LoopCircuitBreakerError,
    LoopIterationLimitError,
    loop_guard_turn_scope,
)
from luban.middleware.session_archive import _IGNORED_LC_SOURCES, _message_uid
from luban.runtime._state_ops import (
    PendingApproval,
    _resolve_terminal_node,
    apply_pending_approvals,
    compress_thread_on_graph,
    emit_event,
    extract_text,
    resolve_hitl_interrupts,
    undo_last_turn_on_graph,
)
from luban.runtime.commands import SlashCommandResult, dispatch_slash_command
from luban.runtime.events import (
    ApprovalHandler,
    EventCallback,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from luban.skills import discover_all_skills
from luban.storage import SessionArchive

logger = logging.getLogger(__name__)


class _TurnBudgetTimeoutError(TimeoutError):
    """Internal sentinel raised only when a turn's wall-clock budget expires."""


def _extract_ai_usage(msg: AIMessage) -> tuple[int, int, int]:
    """Extract `(input_tokens, output_tokens, cache_read_tokens)` from an `AIMessage`."""
    usage = getattr(msg, "usage_metadata", None)
    if not isinstance(usage, Mapping):
        return 0, 0, 0
    in_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    cache_tok = 0
    details = usage.get("input_token_details")
    if isinstance(details, Mapping):
        cache_tok = int(details.get("cache_read") or 0)
    elif "cache_read_input_tokens" in usage:
        cache_tok = int(usage.get("cache_read_input_tokens") or 0)
    return in_tok, out_tok, cache_tok


class AgentSessionRuntime:
    """Shared async orchestration layer for streaming turns, HITL resume, undo, and compress."""

    def __init__(
        self,
        config: LubanConfig,
        paths: LubanPaths,
        workspace_dir: Path,
        checkpointer: Checkpointer,
        *,
        model_override: BaseChatModel | None = None,
        session_archive: SessionArchive | None = None,
        source: str = "cli",
        approval_mode_override: Literal["prompt", "auto_allow", "deny_dangerous"] | None = None,
        enabled_toolsets: Sequence[str] | None = None,
        read_only_backend: bool = False,
        extra_tools: Sequence[BaseTool] = (),
    ) -> None:
        self.config = config
        self.paths = paths
        self.workspace_dir = Path(workspace_dir)
        self.checkpointer = checkpointer
        self._owns_archive = session_archive is None
        self.session_archive = (
            session_archive if session_archive is not None else SessionArchive(paths.archive_db)
        )
        self._model_override = model_override
        self._source = source
        self._approval_mode_override = approval_mode_override
        self._enabled_toolsets = tuple(enabled_toolsets) if enabled_toolsets is not None else None
        self._read_only_backend = read_only_backend
        self._extra_tools = tuple(extra_tools)
        self._last_undone_prompts: dict[str, str] = {}
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self.bundle: LubanAgentBundle = self._build_bundle(config, model_override)
        if not self.bundle.model_configured and model_override is None:
            self._try_adopt_ready_provider()

    def _build_bundle(
        self,
        config: LubanConfig,
        model_override: BaseChatModel | None,
        *,
        previous_bundle: LubanAgentBundle | None = None,
        allow_unconfigured: bool = True,
    ) -> LubanAgentBundle:
        bundle = build_luban_agent(
            config,
            self.paths,
            workspace_dir=self.workspace_dir,
            checkpointer=self.checkpointer,
            model=model_override,
            session_archive=self.session_archive,
            enabled_toolsets=self._enabled_toolsets,
            extra_tools=self._extra_tools,
            approval_mode_override=self._approval_mode_override,
            read_only_backend=self._read_only_backend,
            source=self._source,
            allow_unconfigured_model=allow_unconfigured,
        )
        if previous_bundle is not None:
            bundle.approval_policy.copy_runtime_approvals_from(previous_bundle.approval_policy)
        return bundle

    @property
    def is_model_configured(self) -> bool:
        """Return True when the active agent bundle holds a real, credentialed model."""
        return self.bundle.model_configured

    @property
    def unconfigured_reason(self) -> str | None:
        """Return the setup guidance message if the active model lacks credentials."""
        return self.bundle.unconfigured_reason

    def _try_adopt_ready_provider(self) -> bool:
        """Auto-adopt the first ready provider in `providers.json` when default config lacks a key."""
        for key, value in load_env_secrets(self.paths).items():
            if value:
                os.environ.setdefault(key, value)
        providers_file = self.paths.home / "providers.json"
        if not providers_file.is_file():
            return False
        store = ProviderStore(providers_file)
        for prov in store.list_providers():
            if not prov.models:
                continue
            has_key = (not prov.requires_key) or bool(os.environ.get(prov.api_key_env))
            if not has_key:
                continue
            candidate_model = self.config.model.model_copy(
                update={
                    "primary": f"{prov.protocol}:{prov.models[0]}",
                    "base_url": prov.base_url or None,
                    "api_key_env": prov.api_key_env,
                }
            )
            candidate_cfg = self.config.model_copy(update={"model": candidate_model})
            try:
                adopted_bundle = self._build_bundle(
                    candidate_cfg,
                    None,
                    previous_bundle=self.bundle,
                    allow_unconfigured=False,
                )
            except Exception:
                logger.debug("Skipping provider %s during auto-adopt", prov.id, exc_info=True)
                continue
            self.config = candidate_cfg
            self.bundle = adopted_bundle
            return True
        return False

    def _ensure_model_configured(self) -> None:
        """Attempt lazy reload from `.env` if unconfigured, or raise `ModelNotConfiguredError`."""
        if self.bundle.model_configured:
            return
        for key, value in load_env_secrets(self.paths).items():
            if value:
                os.environ.setdefault(key, value)
        try:
            self.bundle = self._build_bundle(
                self.config,
                self._model_override,
                previous_bundle=self.bundle,
                allow_unconfigured=False,
            )
            return
        except Exception as exc:
            if is_missing_credentials_error(exc):
                if self._model_override is None and self._try_adopt_ready_provider():
                    return
                raise ModelNotConfiguredError(
                    self.bundle.unconfigured_reason or f"尚未配置模型 API Key：{exc}"
                ) from exc
            raise

    @property
    def extra_tools(self) -> tuple[BaseTool, ...]:
        """Return currently loaded external/MCP tools."""
        return self._extra_tools

    def current_model_name(self) -> str:
        """Return the active model identifier for status displays and archive tags."""
        if self._model_override is not None:
            active, _ = unwrap_chat_model(self._model_override)
            return str(
                getattr(active, "model_name", None)
                or getattr(active, "model", None)
                or self.config.model.primary
            )
        return self.config.model.primary

    def close(self) -> None:
        """Cancel active tasks and close any internally owned `SessionArchive`."""
        for task in list(self._active_tasks.values()):
            if not task.done():
                task.cancel()
        self._active_tasks.clear()
        if self._owns_archive:
            self.session_archive.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def cancel_turn(self, thread_id: str) -> bool:
        """Request cancellation of the currently active `run_turn` task on `thread_id`."""
        task = self._active_tasks.get(thread_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def rotate_session_thread(self, thread_id: str) -> str:
        """Mark the current archive segment reset and allocate a fresh `thread_id`."""
        active = self.session_archive.get_active_session_for_thread(thread_id)
        if active is not None:
            self.session_archive.end_session(active.session_id, end_reason="user_reset")
        self._last_undone_prompts.pop(thread_id, None)
        return f"thread-{uuid.uuid4().hex[:12]}"

    def discover_skills(self) -> list[dict[str, str]]:
        """List non-disabled skills across builtin, extra, and user skill directories."""
        return discover_all_skills(
            self.paths.skills_dir,
            builtin_dir=BUILTIN_SKILLS_DIR,
            extra_dirs=self.config.skills.extra_dirs,
            disabled=self.config.skills.disabled,
        )

    def switch_model(self, model_spec: str) -> str:
        """Rebuild the agent graph using `model_spec` while preserving checkpointer state."""
        cleaned = model_spec.strip()
        if not cleaned:
            raise ValueError("Model specification must not be empty.")
        updated_model = self.config.model.model_copy(update={"primary": cleaned})
        self.update_model_config(updated_model)
        return f"已切换当前模型为：{cleaned}。"

    def update_model_config(self, model_config: ModelConfig) -> ModelConfig:
        """Hot-reload the agent graph with a validated `ModelConfig`."""
        cleaned_primary = model_config.primary.strip()
        if not cleaned_primary:
            raise ValueError("Model primary identifier must not be empty.")
        normalized = model_config.model_copy(
            update={
                "primary": cleaned_primary,
                "fallbacks": [fb.strip() for fb in model_config.fallbacks if fb.strip()],
                "base_url": model_config.base_url.strip() if model_config.base_url else None,
                "api_key_env": (
                    model_config.api_key_env.strip() if model_config.api_key_env else None
                ),
                "reasoning_effort": (
                    model_config.reasoning_effort.strip() if model_config.reasoning_effort else None
                ),
            }
        )
        new_cfg = self.config.model_copy(update={"model": normalized})
        new_bundle = self._build_bundle(
            new_cfg,
            None,
            previous_bundle=self.bundle,
            allow_unconfigured=False,
        )
        self.config = new_cfg
        self._model_override = None
        self.bundle = new_bundle
        return normalized

    def set_approval_mode(
        self,
        mode: Literal["prompt", "auto_allow", "deny_dangerous"],
    ) -> str:
        """Hot-reload the agent graph with a new Shell command approval mode."""
        prev_override = self._approval_mode_override
        new_sec = self.config.security.model_copy(update={"approval_mode": mode})
        new_cfg = self.config.model_copy(update={"security": new_sec})
        self._approval_mode_override = mode
        try:
            new_bundle = self._build_bundle(
                new_cfg,
                self._model_override,
                previous_bundle=self.bundle,
            )
        except Exception:
            self._approval_mode_override = prev_override
            raise
        self.config = new_cfg
        self.bundle = new_bundle
        return self.bundle.approval_policy.approval_mode

    def set_workspace(self, workspace_dir: Path | str) -> Path:
        """Hot-switch the active workspace directory and rebuild the agent bundle."""
        resolved = Path(workspace_dir).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"工作目录不存在或不是文件夹：{resolved}")
        if resolved == self.workspace_dir.resolve():
            return resolved
        prev_workspace = self.workspace_dir
        self.workspace_dir = resolved
        try:
            self.bundle = self._build_bundle(
                self.config,
                self._model_override,
                previous_bundle=self.bundle,
            )
        except Exception:
            self.workspace_dir = prev_workspace
            raise
        return resolved

    def update_config(
        self,
        new_config: LubanConfig,
        *,
        sync_approval_mode: bool = False,
        extra_tools: Sequence[BaseTool] | None = None,
    ) -> LubanConfig:
        """Hot-reload the agent graph with an updated behavioral `LubanConfig`."""
        prev_override = self._approval_mode_override
        prev_extra_tools = self._extra_tools
        if sync_approval_mode:
            self._approval_mode_override = new_config.security.approval_mode
        if extra_tools is not None:
            self._extra_tools = tuple(extra_tools)
        try:
            new_bundle = self._build_bundle(
                new_config,
                self._model_override,
                previous_bundle=self.bundle,
            )
        except Exception:
            self._approval_mode_override = prev_override
            self._extra_tools = prev_extra_tools
            raise
        self.config = new_config
        self.bundle = new_bundle
        return new_config

    async def handle_slash_command(self, thread_id: str, raw_input: str) -> SlashCommandResult:
        """Parse and execute a slash command against this runtime."""
        return await dispatch_slash_command(self, thread_id, raw_input)

    async def _repair_interrupted_turn(
        self,
        thread_id: str,
        escalation_text: str,
        stop_reason: str,
        *,
        bundle: LubanAgentBundle | None = None,
    ) -> None:
        """Close dangling `tool_calls`, append an escalation message, and archive it."""
        active_bundle = bundle or self.bundle
        run_cfg: RunnableConfig = {"configurable": {"thread_id": thread_id}}
        state = await active_bundle.graph.aget_state(run_cfg)
        values = state.values if isinstance(state.values, Mapping) else {}
        messages = list(values.get("messages") or [])

        responded_ids: set[str] = {
            str(m.tool_call_id)
            for m in messages
            if isinstance(m, ToolMessage) and getattr(m, "tool_call_id", None)
        }
        repair_messages: list[AnyMessage] = []
        for msg in messages:
            if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
                for tc in msg.tool_calls:
                    tc_id = str(tc.get("id") or "")
                    if tc_id and tc_id not in responded_ids:
                        responded_ids.add(tc_id)
                        repair_messages.append(
                            ToolMessage(
                                content=(
                                    f"[Turn aborted ({stop_reason}): tool execution interrupted]"
                                ),
                                name=str(tc.get("name") or "tool"),
                                tool_call_id=tc_id,
                                status="error",
                            )
                        )

        escalation_msg = AIMessage(
            content=escalation_text,
            id=f"guard-{uuid.uuid4().hex}",
        )
        repair_messages.append(escalation_msg)

        prior_session_id = values.get("active_archive_session_id")
        session_id = str(prior_session_id) if prior_session_id else None
        if not session_id:
            active = self.session_archive.get_active_session_for_thread(thread_id)
            if active is not None:
                session_id = active.session_id
            else:
                session_id = uuid.uuid4().hex
                self.session_archive.create_session(
                    session_id,
                    thread_id,
                    source=self._source,
                    model=self.current_model_name(),
                    workspace_dir=str(self.workspace_dir.resolve()),
                )

        prior_count = int(values.get("archived_message_count") or 0)
        start_idx = min(max(0, prior_count), len(messages))
        for idx in range(start_idx, len(messages)):
            msg = messages[idx]
            if isinstance(msg, HumanMessage):
                if msg.additional_kwargs.get("lc_source") in _IGNORED_LC_SOURCES:
                    continue
                text = extract_text(msg.content)
                if text.strip():
                    self.session_archive.append_message(
                        session_id,
                        "user",
                        text,
                        message_uid=_message_uid(idx, "user", msg, text),
                    )
            elif isinstance(msg, AIMessage):
                text = extract_text(msg.content)
                if text.strip():
                    self.session_archive.append_message(
                        session_id,
                        "assistant",
                        text,
                        message_uid=_message_uid(idx, "assistant", msg, text),
                    )

        self.session_archive.append_message(
            session_id,
            "assistant",
            escalation_text,
            message_uid=str(escalation_msg.id),
        )

        state_update: dict[str, Any] = {
            "messages": repair_messages,
            "active_archive_session_id": session_id,
            "archived_message_count": len(messages) + len(repair_messages),
        }
        terminal_node = _resolve_terminal_node(active_bundle.graph)
        if terminal_node is not None:
            await active_bundle.graph.aupdate_state(run_cfg, state_update, as_node=terminal_node)
        else:
            await active_bundle.graph.aupdate_state(run_cfg, state_update)
            await active_bundle.graph.aupdate_state(run_cfg, None, as_node=END)

    async def run_turn(
        self,
        thread_id: str,
        user_input: str,
        *,
        on_event: EventCallback | None = None,
        approval_handler: ApprovalHandler | None = None,
        pinned_skills: list[str] | None = None,
    ) -> TurnCompleted:
        """Stream an agent turn on `thread_id`, resolving any HITL interrupts inline."""
        self._ensure_model_configured()
        self._last_undone_prompts.pop(thread_id, None)
        bundle = self.bundle
        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_tasks[thread_id] = current_task

        run_id = uuid.uuid4().hex
        started_at = datetime.now(UTC).isoformat()
        turn_start_mono = time.monotonic()
        stop_reason = "completed"
        error_message: str | None = None
        latency_ms: int | None = None
        input_tokens = 0
        output_tokens = 0
        cache_read_tokens = 0
        tool_calls_count = 0
        seen_usage_msg_ids: set[str] = set()

        recursion_limit = max(1, int(self.config.loop.max_iterations)) * 8 + 16
        remaining_budget: float | None = (
            float(self.config.loop.max_turn_seconds)
            if self.config.loop.max_turn_seconds > 0
            else None
        )

        config: RunnableConfig = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": recursion_limit,
        }
        initial_payload: dict[str, Any] = {"messages": [HumanMessage(content=user_input)]}
        if pinned_skills:
            initial_payload["pinned_skills"] = list(pinned_skills)

        stream_input: Any = initial_payload
        pending_approvals: list[PendingApproval] = []
        streamed_parts: list[str] = []
        last_ai_text = ""
        emitted_tool_calls: set[str] = set()
        emitted_tool_results: set[str] = set()

        try:
            with loop_guard_turn_scope():
                while True:
                    if remaining_budget is not None and remaining_budget <= 0:
                        raise _TurnBudgetTimeoutError(
                            f"Turn exceeded {self.config.loop.max_turn_seconds}s time budget."
                        )
                    segment_start = time.monotonic()
                    try:
                        try:
                            async with asyncio.timeout(remaining_budget) as timeout_ctx:
                                async for mode, chunk in bundle.graph.astream(
                                    stream_input,
                                    config=config,
                                    stream_mode=["messages", "updates"],
                                ):
                                    if mode == "messages":
                                        if not isinstance(chunk, tuple) or len(chunk) != 2:
                                            continue
                                        msg, _meta = chunk
                                        if isinstance(msg, (AIMessageChunk, AIMessage)):
                                            text = extract_text(msg.content)
                                            if text:
                                                streamed_parts.append(text)
                                                await emit_event(on_event, TextDelta(text=text))
                                    elif mode == "updates" and isinstance(chunk, Mapping):
                                        if pending_approvals and any(
                                            k == "HumanInTheLoopMiddleware.after_model"
                                            or k.endswith(".after_model")
                                            or k in ("tools", "model")
                                            for k in chunk
                                        ):
                                            await apply_pending_approvals(
                                                bundle.approval_policy,
                                                pending_approvals,
                                                thread_id,
                                                on_event=on_event,
                                            )

                                        model_update = chunk.get("model")
                                        if isinstance(model_update, Mapping):
                                            for msg in model_update.get("messages") or ():
                                                if not isinstance(msg, AIMessage):
                                                    continue
                                                msg_id = str(getattr(msg, "id", None) or "")
                                                if not msg_id or msg_id not in seen_usage_msg_ids:
                                                    if msg_id:
                                                        seen_usage_msg_ids.add(msg_id)
                                                    in_tok, out_tok, cache_tok = _extract_ai_usage(
                                                        msg
                                                    )
                                                    input_tokens += in_tok
                                                    output_tokens += out_tok
                                                    cache_read_tokens += cache_tok
                                                for tc in getattr(msg, "tool_calls", ()) or ():
                                                    call_id = str(tc.get("id") or "")
                                                    if call_id and call_id in emitted_tool_calls:
                                                        continue
                                                    if call_id:
                                                        emitted_tool_calls.add(call_id)
                                                    tool_calls_count += 1
                                                    await emit_event(
                                                        on_event,
                                                        ToolCallStart(
                                                            name=str(tc.get("name") or ""),
                                                            args=dict(tc.get("args") or {}),
                                                            call_id=call_id,
                                                        ),
                                                    )
                                                ai_text = extract_text(msg.content)
                                                if ai_text:
                                                    last_ai_text = ai_text

                                        for node_name, node_update in chunk.items():
                                            if node_name == "model" or not isinstance(
                                                node_update, Mapping
                                            ):
                                                continue
                                            for msg in node_update.get("messages") or ():
                                                if not isinstance(msg, ToolMessage):
                                                    continue
                                                result_key = str(msg.id or msg.tool_call_id or "")
                                                if (
                                                    result_key
                                                    and result_key in emitted_tool_results
                                                ):
                                                    continue
                                                if result_key:
                                                    emitted_tool_results.add(result_key)
                                                await emit_event(
                                                    on_event,
                                                    ToolCallResult(
                                                        name=str(msg.name or ""),
                                                        content=extract_text(msg.content),
                                                        call_id=str(msg.tool_call_id or ""),
                                                    ),
                                                )
                        except TimeoutError as exc:
                            if timeout_ctx.expired():
                                raise _TurnBudgetTimeoutError(
                                    f"Turn exceeded {self.config.loop.max_turn_seconds}s time budget."
                                ) from exc
                            raise
                    finally:
                        if remaining_budget is not None:
                            remaining_budget = max(
                                0.0, remaining_budget - (time.monotonic() - segment_start)
                            )

                    state = await bundle.graph.aget_state(config)
                    if not state.interrupts:
                        if pending_approvals:
                            await apply_pending_approvals(
                                bundle.approval_policy,
                                pending_approvals,
                                thread_id,
                                on_event=on_event,
                            )
                        break
                    stream_input, pending_approvals = await resolve_hitl_interrupts(
                        state.interrupts,
                        on_event=on_event,
                        approval_handler=approval_handler,
                    )

            final_text = last_ai_text or "".join(streamed_parts)
            latency_ms = max(0, int((time.monotonic() - turn_start_mono) * 1000))
            completed = TurnCompleted(
                thread_id=thread_id,
                final_text=final_text,
                run_id=run_id,
                latency_ms=latency_ms,
                stop_reason=stop_reason,
                tool_calls=tool_calls_count,
            )
            await emit_event(on_event, completed)
            return completed
        except (
            LoopCircuitBreakerError,
            LoopIterationLimitError,
            GraphRecursionError,
            _TurnBudgetTimeoutError,
        ) as exc:
            if isinstance(exc, LoopCircuitBreakerError):
                stop_reason = "circuit_breaker"
                error_message = str(exc)
                escalation_text = (
                    f"Stopped: tool '{exc.tool_name}' failed {exc.failure_count} consecutive "
                    f"times ({exc.last_error}). Please review the error or provide guidance "
                    "to continue."
                )
            elif isinstance(exc, (LoopIterationLimitError, GraphRecursionError)):
                stop_reason = "max_iterations"
                error_message = str(exc)
                escalation_text = (
                    f"Stopped: reached the maximum iteration limit "
                    f"({self.config.loop.max_iterations} iterations). "
                    "Send a follow-up message to continue."
                )
            else:
                stop_reason = "timeout"
                error_message = (
                    str(exc) or f"Turn exceeded {self.config.loop.max_turn_seconds}s time budget."
                )
                escalation_text = (
                    f"Stopped: turn exceeded the time budget "
                    f"({self.config.loop.max_turn_seconds}s). "
                    "Send a follow-up message to continue."
                )
            escalation_text = redact_secrets(escalation_text)
            await self._repair_interrupted_turn(
                thread_id, escalation_text, stop_reason, bundle=bundle
            )
            await emit_event(on_event, StatusNotice(message=escalation_text))
            latency_ms = max(0, int((time.monotonic() - turn_start_mono) * 1000))
            completed = TurnCompleted(
                thread_id=thread_id,
                final_text=escalation_text,
                run_id=run_id,
                latency_ms=latency_ms,
                stop_reason=stop_reason,
                tool_calls=tool_calls_count,
            )
            await emit_event(on_event, completed)
            return completed
        except asyncio.CancelledError:
            stop_reason = "cancelled"
            error_message = "Turn cancelled."
            try:
                cur_state = await asyncio.shield(bundle.graph.aget_state(config))
                if not cur_state.interrupts:
                    await asyncio.shield(
                        self._repair_interrupted_turn(
                            thread_id, "Turn cancelled.", "cancelled", bundle=bundle
                        )
                    )
            except Exception as repair_exc:  # noqa: BLE001 - best-effort cleanup during cancellation
                logger.debug("Cancelled-turn repair skipped: %s", repair_exc)
            await emit_event(on_event, StatusNotice(message="Turn cancelled."))
            raise
        except Exception as exc:
            stop_reason = "error"
            safe_error = redact_secrets(str(exc))
            error_message = safe_error
            await emit_event(on_event, TurnError(error=safe_error))
            raise
        finally:
            if self._active_tasks.get(thread_id) is current_task:
                self._active_tasks.pop(thread_id, None)
            ended_at = datetime.now(UTC).isoformat()
            final_latency_ms = (
                latency_ms
                if latency_ms is not None
                else max(0, int((time.monotonic() - turn_start_mono) * 1000))
            )
            try:
                active_session = self.session_archive.get_active_session_for_thread(thread_id)
                self.session_archive.record_run(
                    run_id,
                    thread_id,
                    session_id=active_session.session_id if active_session is not None else None,
                    source=self._source,
                    model=self.current_model_name(),
                    started_at=started_at,
                    ended_at=ended_at,
                    latency_ms=final_latency_ms,
                    stop_reason=stop_reason,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cache_read_tokens=cache_read_tokens,
                    tool_calls=tool_calls_count,
                    error_message=error_message,
                )
            except Exception as rec_exc:  # noqa: BLE001 - never mask turn result with telemetry error
                logger.warning("Failed to record run telemetry for %s: %s", thread_id, rec_exc)

    async def undo_last_turn(self, thread_id: str) -> str:
        """Revert the latest user turn on `thread_id` using checkpointer history."""
        msg, undone_prompt = await undo_last_turn_on_graph(
            self.bundle.graph, self.session_archive, thread_id
        )
        if undone_prompt is not None:
            self._last_undone_prompts[thread_id] = undone_prompt
        return msg

    async def retry_last_turn(self, thread_id: str) -> tuple[str, str | None]:
        """Return the recently undone prompt or undo the active latest turn for retry."""
        pending = self._last_undone_prompts.pop(thread_id, None)
        if pending is not None:
            return f"Retrying last turn: {pending}", pending
        msg, prompt = await undo_last_turn_on_graph(
            self.bundle.graph, self.session_archive, thread_id
        )
        if prompt is None:
            return "Nothing to retry.", None
        return msg, prompt

    async def compress_thread(self, thread_id: str, *, focus: str | None = None) -> str:
        """Unconditionally summarize `thread_id` into `_summarization_event` and split archive."""
        return await compress_thread_on_graph(
            self.bundle.graph,
            self.session_archive,
            self.config,
            self._model_override,
            self.current_model_name(),
            thread_id,
            focus=focus,
        )

    async def inspect_context(self, thread_id: str) -> dict[str, Any]:
        """Return a structured breakdown of the active thread's context window usage."""
        from langchain_core.messages.utils import count_tokens_approximately

        from luban.runtime._state_ops import _effective_messages_for_summary

        run_cfg: RunnableConfig = {"configurable": {"thread_id": thread_id}}
        state = await self.bundle.graph.aget_state(run_cfg)
        values = state.values if isinstance(state.values, Mapping) else {}
        messages = list(values.get("messages") or [])
        raw_prev = values.get("_summarization_event")
        prev_event = raw_prev if isinstance(raw_prev, Mapping) else None
        effective, _ = (
            _effective_messages_for_summary(messages, prev_event) if messages else ([], False)
        )
        pinned = list(values.get("pinned_skills") or [])

        mem_store = self.bundle.memory_store
        mem_entries = mem_store.read_entries("memory")
        user_entries = mem_store.read_entries("user")
        mem_chars = len("\n".join(mem_entries))
        user_chars = len("\n".join(user_entries))

        return {
            "thread_id": thread_id,
            "total_messages": len(messages),
            "effective_messages": len(effective),
            "approx_tokens": count_tokens_approximately(effective) if effective else 0,
            "has_summary": prev_event is not None,
            "pinned_skills": pinned,
            "skills_count": len(self.discover_skills()),
            "memory_entries": len(mem_entries),
            "memory_chars": mem_chars,
            "memory_limit": self.config.memory.memory_char_limit,
            "user_entries": len(user_entries),
            "user_chars": user_chars,
            "user_limit": self.config.memory.user_char_limit,
            "auto_compact_threshold": self.config.context.auto_compact_threshold,
        }


__all__ = ["AgentSessionRuntime"]
