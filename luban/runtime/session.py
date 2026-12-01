"""Unified async session runtime with streaming, HITL resume, undo, and compress."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Self

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.types import Checkpointer

from luban.agent import BUILTIN_SKILLS_DIR, HermesAgentBundle, build_hermes_agent
from luban.agent.models import unwrap_chat_model
from luban.config import HermesConfig, HermesPaths, ModelConfig
from luban.runtime._state_ops import (
    PendingApproval,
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


class AgentSessionRuntime:
    """Shared async orchestration layer for streaming turns, HITL resume, undo, and compress."""

    def __init__(
        self,
        config: HermesConfig,
        paths: HermesPaths,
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
        self.bundle: HermesAgentBundle = self._build_bundle(config, model_override)

    def _build_bundle(
        self,
        config: HermesConfig,
        model_override: BaseChatModel | None,
        *,
        previous_bundle: HermesAgentBundle | None = None,
    ) -> HermesAgentBundle:
        bundle = build_hermes_agent(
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
        )
        if previous_bundle is not None:
            # Preserve runtime session/permanent approvals across mid-session bundle rebuilds.
            prev_policy = previous_bundle.approval_policy
            for sid, patterns in prev_policy._session_patterns.items():
                for pat in patterns:
                    bundle.approval_policy.approve_for_session(pat, session_id=sid)
            for pat in prev_policy.permanent_patterns:
                if pat not in bundle.approval_policy.permanent_patterns:
                    bundle.approval_policy._permanent_patterns.append(pat)
        return bundle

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
        self._approval_mode_override = mode
        self.bundle = self._build_bundle(
            self.config,
            self._model_override,
            previous_bundle=self.bundle,
        )
        return self.bundle.approval_policy.approval_mode

    def update_config(
        self,
        new_config: HermesConfig,
        *,
        sync_approval_mode: bool = False,
        extra_tools: Sequence[BaseTool] | None = None,
    ) -> HermesConfig:
        """Hot-reload the agent graph with an updated behavioral `HermesConfig`."""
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
        self._last_undone_prompts.pop(thread_id, None)
        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_tasks[thread_id] = current_task

        config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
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
            while True:
                async for mode, chunk in self.bundle.graph.astream(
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
                                self.bundle.approval_policy,
                                pending_approvals,
                                thread_id,
                                on_event=on_event,
                            )

                        model_update = chunk.get("model")
                        if isinstance(model_update, Mapping):
                            for msg in model_update.get("messages") or ():
                                if not isinstance(msg, AIMessage):
                                    continue
                                for tc in getattr(msg, "tool_calls", ()) or ():
                                    call_id = str(tc.get("id") or "")
                                    if call_id and call_id in emitted_tool_calls:
                                        continue
                                    if call_id:
                                        emitted_tool_calls.add(call_id)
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
                            if node_name == "model" or not isinstance(node_update, Mapping):
                                continue
                            for msg in node_update.get("messages") or ():
                                if not isinstance(msg, ToolMessage):
                                    continue
                                result_key = str(msg.id or msg.tool_call_id or "")
                                if result_key and result_key in emitted_tool_results:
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

                state = await self.bundle.graph.aget_state(config)
                if not state.interrupts:
                    if pending_approvals:
                        await apply_pending_approvals(
                            self.bundle.approval_policy,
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
            completed = TurnCompleted(thread_id=thread_id, final_text=final_text)
            await emit_event(on_event, completed)
            return completed
        except asyncio.CancelledError:
            await emit_event(on_event, StatusNotice(message="Turn cancelled."))
            raise
        except Exception as exc:
            await emit_event(on_event, TurnError(error=str(exc)))
            raise
        finally:
            if self._active_tasks.get(thread_id) is current_task:
                self._active_tasks.pop(thread_id, None)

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
