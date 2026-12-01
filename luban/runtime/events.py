"""Typed streaming event, HITL approval, and callback definitions for `runtime`."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class TextDelta:
    """Incremental assistant text token or chunk streamed during a turn."""

    text: str


@dataclass(frozen=True, slots=True)
class ToolCallStart:
    """Notification that the model issued a tool invocation."""

    name: str
    args: dict[str, Any]
    call_id: str


@dataclass(frozen=True, slots=True)
class ToolCallResult:
    """Notification that a tool invocation completed and produced output."""

    name: str
    content: str
    call_id: str


@dataclass(frozen=True, slots=True)
class ApprovalRequired:
    """Human-in-the-loop approval prompt emitted when a dangerous action pauses."""

    command: str
    description: str
    action_index: int


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    """Caller decision resolving an `ApprovalRequired` prompt."""

    decision: Literal["approve", "approve_session", "approve_permanent", "reject", "edit"]
    edited_command: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class StatusNotice:
    """Informational runtime status update (allowlist changes, cancellations, notices)."""

    message: str


@dataclass(frozen=True, slots=True)
class TurnCompleted:
    """Terminal event emitted when a conversation turn finishes successfully."""

    thread_id: str
    final_text: str
    run_id: str = ""
    latency_ms: int = 0
    stop_reason: str = "completed"
    tool_calls: int = 0


@dataclass(frozen=True, slots=True)
class TurnError:
    """Terminal error event emitted when a conversation turn raises an exception."""

    error: str


RuntimeEvent = (
    TextDelta
    | ToolCallStart
    | ToolCallResult
    | ApprovalRequired
    | StatusNotice
    | TurnCompleted
    | TurnError
)

ApprovalHandler = Callable[[ApprovalRequired], Awaitable[ApprovalDecision]]
EventCallback = Callable[[RuntimeEvent], Awaitable[None] | None]

__all__ = [
    "ApprovalDecision",
    "ApprovalHandler",
    "ApprovalRequired",
    "EventCallback",
    "RuntimeEvent",
    "StatusNotice",
    "TextDelta",
    "ToolCallResult",
    "ToolCallStart",
    "TurnCompleted",
    "TurnError",
]
