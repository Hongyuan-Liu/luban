"""Session-frozen curated MEMORY.md and USER.md middleware."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated, Any, NotRequired

from deepagents.middleware._utils import append_to_system_message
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
from langgraph.runtime import Runtime

from deepagents_hermes.memory import (
    ENTRY_DELIMITER,
    CuratedMemoryStore,
    render_memory_system_block,
)


class HermesMemoryState(AgentState):
    """State schema for `HermesMemoryMiddleware`."""

    frozen_memory_block: NotRequired[Annotated[str, PrivateStateAttr]]


class HermesMemoryMiddleware(AgentMiddleware[HermesMemoryState, ContextT, ResponseT]):
    """Load and freeze `MEMORY.md` / `USER.md` on the first turn of each session."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = HermesMemoryState

    def __init__(
        self,
        store: CuratedMemoryStore,
        *,
        memory_char_limit: int | None = None,
        user_char_limit: int | None = None,
    ) -> None:
        self._store = store
        limits = getattr(store, "_limits", {})
        self._memory_char_limit = (
            memory_char_limit if memory_char_limit is not None else int(limits.get("memory", 2200))
        )
        self._user_char_limit = (
            user_char_limit if user_char_limit is not None else int(limits.get("user", 1375))
        )

    def _current_snapshot_from_store(self) -> dict[str, str]:
        entries = getattr(self._store, "_entries", None)
        if isinstance(entries, dict):
            return {
                "memory": ENTRY_DELIMITER.join(entries.get("memory", ())),
                "user": ENTRY_DELIMITER.join(entries.get("user", ())),
            }
        return self._store.get_frozen_snapshot()

    def before_agent(
        self,
        state: HermesMemoryState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Reset turn failure cap and freeze curated memory on turn 1 of a thread."""
        del runtime
        self._store.reset_turn_failures()
        if state.get("frozen_memory_block") is not None:
            return None
        self._store.load_from_disk()
        snapshot = self._current_snapshot_from_store()
        block = render_memory_system_block(
            snapshot,
            memory_char_limit=self._memory_char_limit,
            user_char_limit=self._user_char_limit,
        )
        return {"frozen_memory_block": block}

    async def abefore_agent(
        self,
        state: HermesMemoryState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Async hook resetting turn failure cap and freezing curated memory once per thread."""
        return self.before_agent(state, runtime)

    def _inject_memory(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        block = request.state.get("frozen_memory_block")
        if not block:
            return request
        new_system_message = append_to_system_message(request.system_message, block)
        return request.override(system_message=new_system_message)

    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT]:
        """Append the frozen memory snapshot block to the system message."""
        return handler(self._inject_memory(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        """Async wrap model call appending the frozen memory snapshot block."""
        return await handler(self._inject_memory(request))
