"""Consecutive tool failure circuit-breaker and iteration-limit middleware."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Annotated, Any, NotRequired

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ContextT,
    PrivateStateAttr,
    ResponseT,
    ToolCallRequest,
    TracePolicy,
    omit_payload,
)
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.runtime import Runtime
from langgraph.types import Command

_ERROR_PREFIXES: tuple[str, ...] = ("Error:", "Command blocked")
_EXIT_CODE_RE = re.compile(r"^Exit code:?\s*(-?\d+)")
_COMMAND_FAILED_EXIT_CODE_RE = re.compile(r"\[Command failed with exit code (-?\d+)\]")


@dataclass
class _TurnGuardState:
    """Mutable per-turn counters stored in a `ContextVar` for concurrency isolation."""

    failures: int = 0
    last_tool: str | None = None
    model_calls: int = 0


# Per-turn registry mapping `id(middleware)` -> `_TurnGuardState`.
# Entered by `AgentSessionRuntime.run_turn` so LangGraph's per-node asyncio tasks
# share a single mutable counter object for the turn while concurrent turns stay isolated.
_TURN_GUARD_REGISTRY: ContextVar[dict[int, _TurnGuardState] | None] = ContextVar(
    "luban_loop_guard_registry", default=None
)


@contextmanager
def loop_guard_turn_scope() -> Iterator[None]:
    """Bind a fresh per-turn loop-guard counter registry for the active async context."""
    token = _TURN_GUARD_REGISTRY.set({})
    try:
        yield
    finally:
        _TURN_GUARD_REGISTRY.reset(token)


class LoopCircuitBreakerError(RuntimeError):
    """Raised when consecutive failures on the same tool trip the circuit breaker."""

    def __init__(self, tool_name: str, failure_count: int, last_error: str) -> None:
        self.tool_name = tool_name
        self.failure_count = failure_count
        self.last_error = last_error
        super().__init__(
            f"Circuit breaker tripped for tool '{tool_name}' after "
            f"{failure_count} consecutive failures: {last_error}"
        )


class LoopIterationLimitError(RuntimeError):
    """Raised when a turn exceeds its configured model-call iteration budget."""

    def __init__(self, max_iterations: int) -> None:
        self.max_iterations = max_iterations
        super().__init__(f"Turn exceeded maximum iteration limit ({max_iterations} iterations).")


class LoopGuardState(AgentState):
    """Private per-turn failure counter state for `LoopGuardMiddleware`."""

    loop_consecutive_failures: NotRequired[Annotated[int, PrivateStateAttr]]
    loop_last_failed_tool: NotRequired[Annotated[str | None, PrivateStateAttr]]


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


def _is_nonzero_exit_code_prefix(text: str) -> bool:
    if not text.startswith("Exit code"):
        return False
    match = _EXIT_CODE_RE.match(text)
    if match is None:
        return True
    return int(match.group(1)) != 0


def _failure_reason_from_message(message: ToolMessage) -> str | None:
    text = _extract_text(message.content).lstrip()
    if getattr(message, "status", None) == "error":
        return text or "Tool returned error status"
    artifact = getattr(message, "artifact", None)
    if isinstance(artifact, Mapping):
        exit_code = artifact.get("exit_code")
        if exit_code not in (None, 0):
            return text or f"Tool exited with code {exit_code}"
    if text.startswith(_ERROR_PREFIXES) or _is_nonzero_exit_code_prefix(text):
        return text
    cmd_fail = _COMMAND_FAILED_EXIT_CODE_RE.search(text)
    if cmd_fail is not None and int(cmd_fail.group(1)) != 0:
        return text
    return None


def _failure_reason_from_result(result: ToolMessage | Command[Any]) -> str | None:
    if isinstance(result, ToolMessage):
        return _failure_reason_from_message(result)
    if isinstance(result, Command) and isinstance(result.update, Mapping):
        for msg in result.update.get("messages") or ():
            if isinstance(msg, ToolMessage):
                reason = _failure_reason_from_message(msg)
                if reason is not None:
                    return reason
    return None


class LoopGuardMiddleware(AgentMiddleware[LoopGuardState, ContextT, ResponseT]):
    """Detect consecutive tool failure loops and enforce exact per-turn iteration limits."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = LoopGuardState

    def __init__(
        self,
        max_consecutive_failures: int = 3,
        raise_on_trip: bool = True,
        max_iterations: int | None = None,
    ) -> None:
        self._max_consecutive_failures = max(1, int(max_consecutive_failures))
        self._raise_on_trip = bool(raise_on_trip)
        self._max_iterations = max(1, int(max_iterations)) if max_iterations is not None else None
        self._turn_state: ContextVar[_TurnGuardState | None] = ContextVar(
            f"luban_loop_guard_state_{id(self)}", default=None
        )

    def _reset_state(self) -> _TurnGuardState:
        fresh = _TurnGuardState()
        registry = _TURN_GUARD_REGISTRY.get()
        if registry is not None:
            registry[id(self)] = fresh
        else:
            self._turn_state.set(fresh)
        return fresh

    def _get_state(self) -> _TurnGuardState:
        registry = _TURN_GUARD_REGISTRY.get()
        if registry is not None:
            st = registry.get(id(self))
            if st is None:
                st = _TurnGuardState()
                registry[id(self)] = st
            return st
        st = self._turn_state.get()
        if st is None:
            st = _TurnGuardState()
            self._turn_state.set(st)
        return st

    def before_agent(
        self,
        state: LoopGuardState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Reset per-turn failure/iteration counters and private loop-guard state."""
        del state, runtime
        self._reset_state()
        return {
            "loop_consecutive_failures": 0,
            "loop_last_failed_tool": None,
        }

    async def abefore_agent(
        self,
        state: LoopGuardState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Async hook resetting per-turn failure/iteration counters and private state."""
        return self.before_agent(state, runtime)

    def before_model(
        self,
        state: LoopGuardState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Enforce exact per-turn model-call limit before invoking the model."""
        del state, runtime
        counters = self._get_state()
        if self._max_iterations is not None and counters.model_calls >= self._max_iterations:
            raise LoopIterationLimitError(self._max_iterations)
        counters.model_calls += 1
        return None

    async def abefore_model(
        self,
        state: LoopGuardState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Async hook enforcing exact per-turn model-call limit."""
        return self.before_model(state, runtime)

    def _record_success(self) -> None:
        counters = self._get_state()
        counters.failures = 0
        counters.last_tool = None

    def _record_failure(
        self,
        tool_name: str,
        tool_call_id: str,
        reason: str,
        *,
        cause: BaseException | None = None,
    ) -> ToolMessage | None:
        counters = self._get_state()
        if tool_name == counters.last_tool:
            counters.failures += 1
        else:
            counters.last_tool = tool_name
            counters.failures = 1

        if counters.failures < self._max_consecutive_failures:
            return None

        if self._raise_on_trip:
            raise LoopCircuitBreakerError(tool_name, counters.failures, reason) from cause

        return ToolMessage(
            content=(
                f"Circuit breaker tripped: tool '{tool_name}' failed "
                f"{counters.failures} consecutive times. Last error: {reason}. "
                "Stop repeating this failing call and try a different approach "
                "or report the blocker."
            ),
            name=tool_name,
            tool_call_id=tool_call_id,
            status="error",
        )

    def _handle_exception(
        self,
        request: ToolCallRequest,
        exc: Exception,
    ) -> ToolMessage | None:
        if isinstance(exc, LoopCircuitBreakerError):
            raise exc
        tool_name = str(request.tool_call.get("name") or "unknown")
        tool_call_id = str(request.tool_call.get("id") or "")
        reason = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        return self._record_failure(tool_name, tool_call_id, reason, cause=exc)

    def _handle_result(
        self,
        request: ToolCallRequest,
        result: ToolMessage | Command[Any],
    ) -> ToolMessage | Command[Any]:
        reason = _failure_reason_from_result(result)
        if reason is None:
            self._record_success()
            return result
        tool_name = str(request.tool_call.get("name") or "unknown")
        tool_call_id = str(request.tool_call.get("id") or "")
        tripped = self._record_failure(tool_name, tool_call_id, reason)
        return tripped if tripped is not None else result

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """Track consecutive tool failures and trip the circuit breaker at threshold."""
        try:
            result = handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            tripped = self._handle_exception(request, exc)
            if tripped is not None:
                return tripped
            raise
        return self._handle_result(request, result)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Async variant tracking consecutive tool failures and tripping at threshold."""
        try:
            result = await handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            tripped = self._handle_exception(request, exc)
            if tripped is not None:
                return tripped
            raise
        return self._handle_result(request, result)
