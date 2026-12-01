"""Session archive middleware persisting transcripts, usage, and compression lineage."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, NotRequired, Optional

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ContextT,
    PrivateStateAttr,
    ResponseT,
    TracePolicy,
    omit_payload,
)
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_config
from langgraph.runtime import Runtime

from luban.storage import SessionArchive

_IGNORED_LC_SOURCES = frozenset({"learning_nudge", "pinned_skill"})


class SessionArchiveState(AgentState):
    """Private state tracking archived progress and compression cutoff lineage."""

    last_summarization_cutoff: NotRequired[Annotated[int | None, PrivateStateAttr]]
    active_archive_session_id: NotRequired[Annotated[str | None, PrivateStateAttr]]
    archived_message_count: NotRequired[Annotated[int, PrivateStateAttr]]


def _extract_thread_id(
    runtime: Runtime[Any] | None,
    config: RunnableConfig | None,
) -> str:
    if isinstance(config, Mapping):
        configurable = config.get("configurable")
        if isinstance(configurable, Mapping) and configurable.get("thread_id"):
            return str(configurable["thread_id"])

    if runtime is not None:
        rt_config = getattr(runtime, "config", None)
        if isinstance(rt_config, Mapping):
            configurable = rt_config.get("configurable")
            if isinstance(configurable, Mapping) and configurable.get("thread_id"):
                return str(configurable["thread_id"])

        exec_info = getattr(runtime, "execution_info", None)
        if exec_info is not None and getattr(exec_info, "thread_id", None):
            return str(exec_info.thread_id)

        context = getattr(runtime, "context", None)
        if isinstance(context, Mapping) and context.get("thread_id"):
            return str(context["thread_id"])
        if context is not None and getattr(context, "thread_id", None):
            return str(context.thread_id)

        if getattr(runtime, "thread_id", None):
            return str(runtime.thread_id)

    try:
        active_cfg = get_config()
    except RuntimeError:
        active_cfg = None
    if isinstance(active_cfg, Mapping):
        configurable = active_cfg.get("configurable")
        if isinstance(configurable, Mapping) and configurable.get("thread_id"):
            return str(configurable["thread_id"])

    return "default"


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "\n".join(parts)
    return str(content) if content is not None else ""


def _message_uid(index: int, role: str, message: AnyMessage, content: str) -> str:
    if getattr(message, "id", None):
        return str(message.id)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    return f"idx:{index}:{role}:{digest}"


def _extract_usage(message: AIMessage) -> tuple[int, int, int, int]:
    usage = getattr(message, "usage_metadata", None)
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    if isinstance(usage, Mapping):
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        details = usage.get("input_token_details")
        if isinstance(details, Mapping):
            cache_read_tokens = int(details.get("cache_read") or 0)
        elif "cache_read_input_tokens" in usage:
            cache_read_tokens = int(usage.get("cache_read_input_tokens") or 0)
    tool_calls = len(getattr(message, "tool_calls", []) or [])
    return input_tokens, output_tokens, cache_read_tokens, tool_calls


class SessionArchiveMiddleware(AgentMiddleware[SessionArchiveState, ContextT, ResponseT]):
    """Persist new human/assistant messages, token usage, and compression splits."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = SessionArchiveState

    def __init__(
        self,
        archive: SessionArchive,
        *,
        source: str = "cli",
        model_name: str = "",
        workspace_dir: str = "",
    ) -> None:
        self._archive = archive
        self._source = source
        self._model_name = model_name
        self._workspace_dir = workspace_dir

    def _archive_slice(
        self,
        session_id: str,
        messages: Sequence[AnyMessage],
        start_index: int,
    ) -> None:
        total_in = 0
        total_out = 0
        total_cache = 0
        total_tools = 0

        for offset, msg in enumerate(messages):
            idx = start_index + offset
            if isinstance(msg, HumanMessage):
                lc_source = msg.additional_kwargs.get("lc_source")
                if lc_source in _IGNORED_LC_SOURCES:
                    continue
                text = _extract_text(msg.content)
                if text.strip():
                    self._archive.append_message(
                        session_id,
                        "user",
                        text,
                        message_uid=_message_uid(idx, "user", msg, text),
                    )
            elif isinstance(msg, AIMessage):
                in_tok, out_tok, cache_tok, tc_count = _extract_usage(msg)
                total_in += in_tok
                total_out += out_tok
                total_cache += cache_tok
                total_tools += tc_count

                text = _extract_text(msg.content)
                if text.strip():
                    self._archive.append_message(
                        session_id,
                        "assistant",
                        text,
                        message_uid=_message_uid(idx, "assistant", msg, text),
                    )

        if total_in or total_out or total_cache or total_tools:
            self._archive.record_usage(
                session_id,
                input_tokens=total_in,
                output_tokens=total_out,
                cache_read_tokens=total_cache,
                tool_calls=total_tools,
            )

    def after_agent(
        self,
        state: SessionArchiveState,
        runtime: Runtime[ContextT] | None = None,
        # LangGraph RunnableCallable checks KWARGS_CONFIG_KEYS using string annotations
        # when `from __future__ import annotations` is active, rejecting `RunnableConfig | None`.
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> dict[str, Any] | None:
        """Record new messages/usage and split archive segments on summarization events."""
        thread_id = _extract_thread_id(runtime, config)
        messages = list(state.get("messages") or [])
        prior_session_id = state.get("active_archive_session_id")
        session_id = prior_session_id
        if not session_id:
            active = self._archive.get_active_session_for_thread(thread_id)
            if active is not None:
                session_id = active.session_id
            else:
                session_id = uuid.uuid4().hex
                self._archive.create_session(
                    session_id,
                    thread_id,
                    source=self._source,
                    model=self._model_name,
                    workspace_dir=self._workspace_dir,
                )

        prior_count = int(state.get("archived_message_count") or 0)
        start_idx = min(max(0, prior_count), len(messages))

        event = state.get("_summarization_event")
        last_cutoff = state.get("last_summarization_cutoff")
        new_cutoff: int | None = None
        if isinstance(event, Mapping) and isinstance(event.get("cutoff_index"), int):
            new_cutoff = int(event["cutoff_index"])

        split_happened = False
        if new_cutoff is not None and new_cutoff != last_cutoff:
            split_idx = min(max(start_idx, new_cutoff), len(messages))
            if split_idx > start_idx:
                self._archive_slice(session_id, messages[start_idx:split_idx], start_idx)
                start_idx = split_idx
            new_session_id = uuid.uuid4().hex
            self._archive.split_session_on_compression(
                thread_id, new_session_id, model=self._model_name
            )
            session_id = new_session_id
            split_happened = True

        if start_idx < len(messages):
            self._archive_slice(session_id, messages[start_idx:], start_idx)

        if (
            not split_happened
            and session_id == prior_session_id
            and len(messages) == prior_count
            and new_cutoff == last_cutoff
        ):
            return None

        update: dict[str, Any] = {
            "active_archive_session_id": session_id,
            "archived_message_count": len(messages),
        }
        if new_cutoff is not None:
            update["last_summarization_cutoff"] = new_cutoff
        return update

    def after_model(
        self,
        state: SessionArchiveState,
        runtime: Runtime[ContextT] | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> dict[str, Any] | None:
        """Incrementally persist messages & usage after each LLM step so timeouts retain telemetry."""
        return self.after_agent(state, runtime, config)

    async def aafter_model(
        self,
        state: SessionArchiveState,
        runtime: Runtime[ContextT] | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> dict[str, Any] | None:
        """Async hook incrementally persisting messages & usage after each LLM step."""
        return self.after_agent(state, runtime, config)

    async def aafter_agent(
        self,
        state: SessionArchiveState,
        runtime: Runtime[ContextT] | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> dict[str, Any] | None:
        """Async hook recording new messages/usage and splitting on compression."""
        return self.after_agent(state, runtime, config)
