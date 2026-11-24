"""Command-deny middleware enforcing non-interactive `deny_dangerous` shell policy."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ContextT, ResponseT, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from deepagents_hermes.security import ApprovalPolicy
from deepagents_hermes.security.approval import _extract_command, _extract_session_id


class CommandDenyMiddleware(AgentMiddleware[Any, ContextT, ResponseT]):
    """Block dangerous `execute` tool calls when `policy.approval_mode == "deny_dangerous"`."""

    def __init__(self, policy: ApprovalPolicy) -> None:
        self._policy = policy

    def _maybe_refuse(self, request: ToolCallRequest) -> ToolMessage | None:
        if self._policy.approval_mode != "deny_dangerous":
            return None
        if request.tool_call.get("name") != "execute":
            return None

        command = _extract_command(request.tool_call)
        session_id = _extract_session_id(request.runtime)
        if self._policy.is_allowed(command, session_id=session_id):
            return None

        matches = self._policy.is_dangerous(command)
        reasons = "; ".join(f"[{m.category}:{m.pattern_key}] {m.reason}" for m in matches)
        payload = json.dumps(
            {
                "status": "denied",
                "tool": "execute",
                "command": command,
                "reason": reasons or "Dangerous command denied by policy.",
            },
            ensure_ascii=False,
        )
        return ToolMessage(
            content=f"Command execution denied by policy (deny_dangerous): {payload}",
            name="execute",
            tool_call_id=str(request.tool_call.get("id") or ""),
            status="error",
        )

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """Refuse dangerous `execute` commands in `deny_dangerous` mode."""
        refusal = self._maybe_refuse(request)
        if refusal is not None:
            return refusal
        return handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Async refuse dangerous `execute` commands in `deny_dangerous` mode."""
        refusal = self._maybe_refuse(request)
        if refusal is not None:
            return refusal
        return await handler(request)
