"""Checkpoint undo/compress and HITL interrupt helpers for `AgentSessionRuntime`."""

from __future__ import annotations

import inspect
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from deepagents.middleware.summarization import SummarizationEvent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, Interrupt, Overwrite

from deepagents_hermes.agent.models import create_chat_model
from deepagents_hermes.config import HermesConfig
from deepagents_hermes.runtime.events import (
    ApprovalDecision,
    ApprovalHandler,
    ApprovalRequired,
    EventCallback,
    RuntimeEvent,
    StatusNotice,
)
from deepagents_hermes.security import ApprovalPolicy
from deepagents_hermes.storage import SessionArchive

logger = logging.getLogger(__name__)

_RESTORABLE_CHANNELS: tuple[tuple[str, Any], ...] = (
    ("_summarization_event", None),
    ("_summarization_session_id", None),
    ("last_summarization_cutoff", None),
    ("archived_message_count", 0),
    ("turns_since_learning", 0),
    ("tool_calls_in_window", 0),
    ("pending_learning_nudge", False),
    ("frozen_context", None),
    ("frozen_memory_block", None),
    ("skills_metadata", None),
    ("skills_load_errors", []),
    ("_skill_tools_disclosed", {}),
    ("hitl_edited_tool_calls", {}),
)


def extract_text(content: Any) -> str:
    """Extract plain text from string or structured block message content."""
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
        return "".join(parts)
    return str(content) if content is not None else ""


async def emit_event(on_event: EventCallback | None, event: RuntimeEvent) -> None:
    """Invoke a sync or async `RuntimeEvent` callback if configured."""
    if on_event is None:
        return
    maybe = on_event(event)
    if inspect.isawaitable(maybe):
        await maybe


def _is_user_human_message(msg: AnyMessage) -> bool:
    return isinstance(msg, HumanMessage) and not msg.additional_kwargs.get("lc_source")


def _resolve_event_cutoff(messages: list[AnyMessage], event: Mapping[str, Any]) -> int:
    cutoff_id = event.get("cutoff_message_id")
    if isinstance(cutoff_id, str) and cutoff_id:
        for idx, msg in enumerate(messages):
            if msg.id == cutoff_id:
                return idx
    raw_cutoff = event.get("cutoff_index", 0)
    return int(raw_cutoff) if isinstance(raw_cutoff, int) else 0


def _effective_messages_for_summary(
    messages: list[AnyMessage],
    event: Mapping[str, Any] | None,
) -> tuple[list[AnyMessage], bool]:
    if not messages:
        return [], False
    if event is None or not isinstance(event.get("summary_message"), HumanMessage):
        return list(messages), False
    cutoff = _resolve_event_cutoff(messages, event)
    if cutoff >= len(messages):
        return [event["summary_message"]], True
    return [event["summary_message"], *messages[cutoff:]], False


def _format_transcript_for_summary(messages: Sequence[AnyMessage]) -> str:
    lines: list[str] = []
    for msg in messages:
        text = extract_text(msg.content).strip()
        if not text:
            continue
        lines.append(f"{msg.type.upper()}: {text[:1500]}")
    return "\n".join(lines) or "(empty conversation)"


def _fallback_summary(messages: Sequence[AnyMessage]) -> str:
    snippets: list[str] = []
    for msg in messages:
        if isinstance(msg, (HumanMessage, AIMessage)):
            text = extract_text(msg.content).strip()
            if text:
                snippets.append(f"{msg.type}: {text[:120]}")
    return " | ".join(snippets[-6:]) if snippets else "Previous conversation condensed."


@dataclass(frozen=True, slots=True)
class PendingApproval:
    """Deferred allowlist update applied after `HumanInTheLoopMiddleware` finishes resume."""

    kind: Literal["session", "permanent"]
    command: str


async def apply_pending_approvals(
    approval_policy: ApprovalPolicy,
    pending_approvals: list[PendingApproval],
    thread_id: str,
    *,
    on_event: EventCallback | None,
) -> None:
    """Apply deferred session/permanent approvals after HITL resume validation."""
    if not pending_approvals:
        return
    batch = list(pending_approvals)
    pending_approvals.clear()
    for item in batch:
        if item.kind == "session":
            approval_policy.approve_for_session(item.command, session_id=thread_id)
            await emit_event(
                on_event, StatusNotice(message=f"Approved for session: {item.command}")
            )
        else:
            approval_policy.approve_permanently(item.command)
            await emit_event(
                on_event, StatusNotice(message=f"Approved permanently: {item.command}")
            )


async def _decide_hitl_payload(
    hitl_payload: Mapping[str, Any],
    pending_approvals: list[PendingApproval],
    *,
    on_event: EventCallback | None,
    approval_handler: ApprovalHandler | None,
) -> dict[str, Any]:
    action_requests = list(hitl_payload.get("action_requests") or ())
    decisions: list[dict[str, Any]] = []
    for idx, action_req in enumerate(action_requests):
        action_name = str(action_req.get("name") or "")
        action_args = dict(action_req.get("args") or {})
        raw_cmd = action_args.get("command")
        command = (
            str(raw_cmd)
            if isinstance(raw_cmd, str) and raw_cmd
            else (json.dumps(action_args) if action_args else action_name)
        )
        req = ApprovalRequired(
            command=command,
            description=str(action_req.get("description") or ""),
            action_index=idx,
        )
        await emit_event(on_event, req)

        if approval_handler is None:
            decision = ApprovalDecision(
                decision="reject",
                reason="Command execution denied: no approval handler configured.",
            )
        else:
            maybe = approval_handler(req)
            decision = await maybe if inspect.isawaitable(maybe) else maybe

        if decision.decision == "approve":
            decisions.append({"type": "approve"})
        elif decision.decision == "approve_session":
            if isinstance(raw_cmd, str) and raw_cmd.strip():
                pending_approvals.append(PendingApproval(kind="session", command=raw_cmd))
            decisions.append({"type": "approve"})
        elif decision.decision == "approve_permanent":
            if isinstance(raw_cmd, str) and raw_cmd.strip():
                pending_approvals.append(PendingApproval(kind="permanent", command=raw_cmd))
            decisions.append({"type": "approve"})
        elif decision.decision == "edit":
            if decision.edited_command is None:
                decisions.append(
                    {
                        "type": "reject",
                        "message": decision.reason or "Edit decision missing command.",
                    }
                )
            else:
                edited_args = {**action_args, "command": decision.edited_command}
                decisions.append(
                    {
                        "type": "edit",
                        "edited_action": {"name": action_name, "args": edited_args},
                    }
                )
        else:
            decisions.append({"type": "reject", "message": decision.reason or "Rejected by user."})
    return {"decisions": decisions}


async def resolve_hitl_interrupts(
    interrupts: tuple[Interrupt, ...],
    *,
    on_event: EventCallback | None,
    approval_handler: ApprovalHandler | None,
) -> tuple[Command[Any], list[PendingApproval]]:
    """Translate pending `Interrupt` payloads into `Command(resume=...)` and deferred approvals."""
    pending_approvals: list[PendingApproval] = []
    if len(interrupts) == 1:
        payload = interrupts[0].value if isinstance(interrupts[0].value, Mapping) else {}
        decision_payload = await _decide_hitl_payload(
            payload,
            pending_approvals,
            on_event=on_event,
            approval_handler=approval_handler,
        )
        return Command(resume=decision_payload), pending_approvals

    resume_map: dict[str, Any] = {}
    for intr in interrupts:
        payload = intr.value if isinstance(intr.value, Mapping) else {}
        resume_map[intr.id] = await _decide_hitl_payload(
            payload,
            pending_approvals,
            on_event=on_event,
            approval_handler=approval_handler,
        )
    return Command(resume=resume_map), pending_approvals


def _resolve_terminal_node(graph: CompiledStateGraph[Any, Any, Any, Any]) -> str | None:
    builder = getattr(graph, "builder", None)
    edges = getattr(builder, "edges", None)
    if not edges:
        return None
    candidates = sorted(
        str(src) for src, dst in edges if dst == END and src != END and str(src) in graph.nodes
    )
    return candidates[-1] if candidates else None


async def undo_last_turn_on_graph(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    session_archive: SessionArchive,
    thread_id: str,
) -> tuple[str, str | None]:
    """Walk checkpoint history back before the latest user message and restore state."""
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    state = await graph.aget_state(config)
    current_values = state.values if isinstance(state.values, Mapping) else {}
    messages = list(current_values.get("messages") or [])

    target_index = -1
    target_msg: HumanMessage | None = None
    for idx in range(len(messages) - 1, -1, -1):
        candidate = messages[idx]
        if _is_user_human_message(candidate):
            assert isinstance(candidate, HumanMessage)
            target_index = idx
            target_msg = candidate
            break

    if target_msg is None:
        return "Nothing to undo.", None

    prior_snapshot = None
    async for snapshot in graph.aget_state_history(config):
        snap_values = snapshot.values if isinstance(snapshot.values, Mapping) else {}
        snap_msgs = list(snap_values.get("messages") or [])
        if target_msg.id is not None:
            if all(m.id != target_msg.id for m in snap_msgs):
                prior_snapshot = snapshot
                break
        elif len(snap_msgs) <= target_index:
            prior_snapshot = snapshot
            break

    if prior_snapshot is None:
        return "Nothing to undo.", None

    prior_values = prior_snapshot.values if isinstance(prior_snapshot.values, Mapping) else {}
    prior_messages = list(prior_values.get("messages") or [])
    restore_update: dict[str, Any] = {
        "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *prior_messages],
        "pinned_skills": Overwrite(list(prior_values.get("pinned_skills") or [])),
    }

    channels = graph.channels
    for key, default in _RESTORABLE_CHANNELS:
        if key in channels and (key in current_values or key in prior_values):
            restore_update[key] = prior_values.get(key, default)

    active_segment = session_archive.get_active_session_for_thread(thread_id)
    if "active_archive_session_id" in channels:
        if active_segment is not None:
            restore_update["active_archive_session_id"] = active_segment.session_id
        elif "active_archive_session_id" in current_values:
            restore_update["active_archive_session_id"] = prior_values.get(
                "active_archive_session_id"
            )

    terminal_node = _resolve_terminal_node(graph)
    if terminal_node is not None:
        await graph.aupdate_state(config, restore_update, as_node=terminal_node)
    else:
        await graph.aupdate_state(config, restore_update)
        await graph.aupdate_state(config, None, as_node=END)
    undone_prompt = extract_text(target_msg.content)
    preview = undone_prompt if len(undone_prompt) <= 60 else f"{undone_prompt[:57]}..."
    return f"Undid last turn: {preview}", undone_prompt


async def compress_thread_on_graph(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    session_archive: SessionArchive,
    config: HermesConfig,
    model_override: BaseChatModel | None,
    model_name: str,
    thread_id: str,
) -> str:
    """Generate a summary, write `_summarization_event`, and split archive lineage."""
    run_cfg: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    state = await graph.aget_state(run_cfg)
    if state.interrupts:
        return (
            "Cannot compress while a tool approval interrupt is pending. "
            "Resolve the pending approval or run /undo first."
        )
    values = state.values if isinstance(state.values, Mapping) else {}
    messages = list(values.get("messages") or [])
    if not messages:
        return "Nothing to compress."

    raw_prev = values.get("_summarization_event")
    prev_event = raw_prev if isinstance(raw_prev, Mapping) else None
    effective, already_at_end = _effective_messages_for_summary(messages, prev_event)
    if already_at_end:
        return "Thread is already compressed (no new messages since last compression)."

    before_tokens = count_tokens_approximately(effective)
    summary_text = ""
    try:
        model = model_override if model_override is not None else create_chat_model(config.model)
        transcript = _format_transcript_for_summary(effective)
        response = await model.ainvoke(
            [
                SystemMessage(
                    content=(
                        "Summarize the conversation concisely, preserving key user goals, "
                        "decisions, file paths, commands, and pending tasks."
                    )
                ),
                HumanMessage(content=f"Conversation to compress:\n\n{transcript}"),
            ]
        )
        summary_text = extract_text(getattr(response, "content", "")).strip()
    except Exception as exc:  # noqa: BLE001 - fall back to deterministic summary on model error
        logger.warning(
            "Compression model call failed for thread %s; using fallback summary: %s",
            thread_id,
            exc,
        )
    if not summary_text:
        summary_text = _fallback_summary(effective)

    cutoff_index = len(messages)
    summary_message = HumanMessage(
        content=f"[CONTEXT SUMMARY]: {summary_text}",
        additional_kwargs={"lc_source": "summarization"},
    )
    event: SummarizationEvent = {
        "cutoff_index": cutoff_index,
        "cutoff_message_id": None,
        "summary_message": summary_message,
        "file_path": None,
        "created_at_index": cutoff_index,
    }
    after_tokens = count_tokens_approximately([summary_message])

    created = session_archive.split_session_on_compression(
        thread_id,
        uuid.uuid4().hex,
        model=model_name,
    )
    await graph.aupdate_state(
        run_cfg,
        {
            "_summarization_event": event,
            "last_summarization_cutoff": cutoff_index,
            "active_archive_session_id": created.session_id,
            "archived_message_count": cutoff_index,
        },
    )
    return (
        f"Compressed {len(effective)} messages (~{before_tokens} -> ~{after_tokens} tokens); "
        f"archive split to segment {created.session_id[:8]}."
    )
