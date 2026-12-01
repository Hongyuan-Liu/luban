"""Zero-extra-LLM-call learning reflection nudge middleware."""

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
    "[Internal Reflection Reminder — do not mention this reminder to the user]\n"
    "Before answering, briefly reflect on recent turns:\n"
    "- If the user revealed durable preferences, communication habits, or workflow rules, "
    "save or update them via `memory(action='add'|'replace', target='user', ...)`.\n"
    "- If you uncovered durable project/environment facts or gotchas, save them via "
    "`memory(action='add'|'replace', target='memory', ...)`.\n"
    "- If you completed a reusable multi-step procedure worth keeping, consider "
    "`skill_manage`.\n"
    "Only persist genuinely durable, non-secret insights; skip if nothing new is worth saving."
)


class LearningNudgeState(AgentState):
    """Private counter state for `LearningNudgeMiddleware`."""

    turns_since_learning: NotRequired[Annotated[int, PrivateStateAttr]]
    tool_calls_in_window: NotRequired[Annotated[int, PrivateStateAttr]]
    pending_learning_nudge: NotRequired[Annotated[bool, PrivateStateAttr]]


class LearningNudgeMiddleware(AgentMiddleware[LearningNudgeState, ContextT, ResponseT]):
    """Piggyback a transient reflection nudge on the next user turn after sustained work.

    - Zero extra LLM calls at turn end (no tail latency added).
    - Never mutates `SystemMessage` (preserves Prompt Cache prefix).
    - Transient `HumanMessage` carries `additional_kwargs={"lc_source": "learning_nudge"}`
      and is never written back to persistent conversation state or session archive.
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = LearningNudgeState

    def __init__(
        self,
        *,
        interval_turns: int = 3,
        min_tool_calls: int = 5,
    ) -> None:
        self._interval_turns = max(1, int(interval_turns))
        self._min_tool_calls = max(0, int(min_tool_calls))

    def _with_transient_nudge(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        if not request.state.get("pending_learning_nudge"):
            return request
        nudge_msg = HumanMessage(
            content=_LEARNING_NUDGE_TEXT,
            additional_kwargs={"lc_source": "learning_nudge"},
        )
        return request.override(messages=[*request.messages, nudge_msg])

    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT]:
        """Inject transient learning nudge when `pending_learning_nudge` is armed."""
        return handler(self._with_transient_nudge(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        """Async variant injecting transient learning nudge when armed."""
        return await handler(self._with_transient_nudge(request))

    def after_model(
        self,
        state: LearningNudgeState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Update turn/tool counters and arm `pending_learning_nudge` at threshold."""
        del runtime
        messages = state.get("messages") or []
        if not messages:
            return None
        last = messages[-1]
        if not isinstance(last, AIMessage):
            return None

        turns = int(state.get("turns_since_learning", 0) or 0)
        tool_calls_count = int(state.get("tool_calls_in_window", 0) or 0)
        was_pending = bool(state.get("pending_learning_nudge", False))

        tool_calls = getattr(last, "tool_calls", None) or []
        if tool_calls:
            called_names = {
                tc.get("name", "") if isinstance(tc, dict) else getattr(tc, "name", "")
                for tc in tool_calls
            }
            if called_names & _LEARNING_TOOLS:
                return {
                    "turns_since_learning": 0,
                    "tool_calls_in_window": 0,
                    "pending_learning_nudge": False,
                }
            return {
                "tool_calls_in_window": tool_calls_count + len(tool_calls),
                "pending_learning_nudge": False,
            }

        # End of an assistant turn (text-only response)
        next_turns = turns + 1
        if next_turns >= self._interval_turns and tool_calls_count >= self._min_tool_calls:
            return {
                "turns_since_learning": 0,
                "tool_calls_in_window": 0,
                "pending_learning_nudge": True,
            }
        if was_pending or next_turns != turns:
            return {
                "turns_since_learning": next_turns,
                "pending_learning_nudge": False,
            }
        return None

    async def aafter_model(
        self,
        state: LearningNudgeState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Async hook updating turn/tool counters and arming `pending_learning_nudge`."""
        return self.after_model(state, runtime)
