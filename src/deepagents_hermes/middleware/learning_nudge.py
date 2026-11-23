"""Learning nudge middleware for non-intrusive next-turn knowledge capture reminders."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, NotRequired

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ContextT,
    ModelRequest,
    ModelResponse,
    PrivateStateAttr,
    ResponseT,
    TracePolicy,
    omit_payload,
)
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.runtime import Runtime

_LEARNING_TOOLS = frozenset({"memory", "skill_manage"})
_LEARNING_NUDGE_TEXT = (
    "[Learning Check] You completed a multi-step tool workflow recently. "
    "If you uncovered durable user preferences, environment facts, or a reusable procedure, "
    "consider saving it via `memory` or `skill_manage`; otherwise proceed normally."
)


class LearningNudgeState(AgentState):
    """Private state tracking tool/turn counters and pending next-turn nudge."""

    turns_since_learning: NotRequired[Annotated[int, PrivateStateAttr]]
    tool_calls_in_window: NotRequired[Annotated[int, PrivateStateAttr]]
    pending_learning_nudge: NotRequired[Annotated[bool, PrivateStateAttr]]


class LearningNudgeMiddleware(AgentMiddleware[LearningNudgeState, ContextT, ResponseT]):
    """Track tool activity and transiently piggyback a learning reminder on the next turn."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = LearningNudgeState

    def __init__(
        self,
        *,
        min_tool_calls: int = 5,
        interval_turns: int = 3,
        enabled: bool = True,
    ) -> None:
        self.min_tool_calls = min_tool_calls
        self.interval_turns = interval_turns
        self.enabled = enabled

    def after_model(
        self,
        state: LearningNudgeState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Update counters after each model step and schedule next-turn nudge when thresholds hit."""
        del runtime
        if not self.enabled or self.interval_turns <= 0:
            return None

        messages = state.get("messages", [])
        last_ai = messages[-1] if messages and isinstance(messages[-1], AIMessage) else None
        was_pending = bool(state.get("pending_learning_nudge", False))

        if last_ai is None:
            return {"pending_learning_nudge": False} if was_pending else None

        tool_calls = list(getattr(last_ai, "tool_calls", []) or [])
        tool_names = {
            tc.get("name") if isinstance(tc, dict) else getattr(tc, "name", None)
            for tc in tool_calls
        }
        if tool_names & _LEARNING_TOOLS:
            return {
                "turns_since_learning": 0,
                "tool_calls_in_window": 0,
                "pending_learning_nudge": False,
            }

        total_tools = int(state.get("tool_calls_in_window") or 0) + len(tool_calls)
        turns = int(state.get("turns_since_learning") or 0)

        if tool_calls:
            update: dict[str, Any] = {"tool_calls_in_window": total_tools}
            if was_pending:
                update["pending_learning_nudge"] = False
            return update

        next_turns = turns + 1
        if next_turns >= self.interval_turns and total_tools >= self.min_tool_calls:
            return {
                "turns_since_learning": 0,
                "tool_calls_in_window": 0,
                "pending_learning_nudge": True,
            }

        update = {"turns_since_learning": next_turns}
        if was_pending:
            update["pending_learning_nudge"] = False
        return update

    async def aafter_model(
        self,
        state: LearningNudgeState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Async hook updating learning nudge counters after each model call."""
        return self.after_model(state, runtime)

    def _maybe_append_nudge(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        if not self.enabled or not request.state.get("pending_learning_nudge"):
            return request
        nudge = HumanMessage(
            content=_LEARNING_NUDGE_TEXT,
            additional_kwargs={"lc_source": "learning_nudge"},
        )
        return request.override(messages=[*request.messages, nudge])

    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT]:
        """Inject a transient learning nudge into outgoing messages without altering system prompt."""
        return handler(self._maybe_append_nudge(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        """Async inject a transient learning nudge into outgoing messages."""
        return await handler(self._maybe_append_nudge(request))
