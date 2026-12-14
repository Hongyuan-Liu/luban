"""非交互式高危命令拦截中间件（用于 `approval_mode == "deny_dangerous"` 模式）。

背景与痛点：
    Luban 的安全审批支持 3 种模式：`"prompt"`（弹窗/终端等人工确认）、`"auto_allow"`（全部放行）
    和 `"deny_dangerous"`（不弹窗、自动拦掉高危命令）。
    在批处理、定时任务或不想每次手动点确认的 `"deny_dangerous"` 场景下，不能像 `"prompt"` 模式那样
    用 LangGraph 的 HITL 中断等待人工审批，也不能直接放行 `rm -rf`、`curl | sh` 等高危 Shell 命令；
    同时还不能直接抛异常把整轮对话炸掉，否则模型没机会改用更安全的做法继续完成任务。

解决思路：
    在工具真正执行前（`wrap_tool_call` / `awrap_tool_call`）插一道检查：
    - 非 `"deny_dangerous"` 模式、非 `execute` 工具，或已通过白名单/安全检查的命令：直接交给 `handler` 正常执行；
    - 命中危险命令规则的 `execute` 调用：不调用 `handler`（不执行真实 Shell 命令），而是直接返回一条带
      `status="error"` 和具体拒绝原因的 `ToolMessage`，让模型知道为什么被拒并自行换方案继续对话。
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ContextT, ResponseT, ToolCallRequest
from langchain_core.messages import ToolMessage
from langgraph.types import Command

from luban.security import ApprovalPolicy
from luban.security.approval import _extract_command, _extract_session_id


class CommandDenyMiddleware(AgentMiddleware[Any, ContextT, ResponseT]):
    """在 `deny_dangerous` 模式下拦截高危 `execute` 命令并返回错误消息的中间件。

    功能描述：
        挂接在 Agent 工具调用链路上，每次工具执行前都会先进入 `wrap_tool_call` / `awrap_tool_call`：
        - 允许放行时：原样调用下游 `handler(request)` 执行真实工具；
        - 命中危险命令规则时：直接返回结构化错误 `ToolMessage`（跳过 `handler`，不抛异常），
          把命中的规则原因反馈给模型，让模型调整方案继续运行。
    """

    def __init__(self, policy: ApprovalPolicy) -> None:
        """初始化拦截中间件并绑定安全审批策略。

        Args:
            policy: 安全审批策略实例，提供当前 `approval_mode`、命令白名单校验与危险规则匹配。
        """
        self._policy = policy

    def _maybe_refuse(self, request: ToolCallRequest) -> ToolMessage | None:
        """检查本次工具调用是否应被拒绝；需要拦截时构造错误 `ToolMessage`，放行则返回 `None`。

        Args:
            request: 待执行的工具调用请求，包含 `tool_call`（工具名、参数、调用 ID）和 `runtime`。

        Returns:
            ToolMessage | None: 需要拦截时返回带原始 `tool_call_id` 和拒绝原因的错误 `ToolMessage`；
            允许放行时返回 `None`。
        """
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
        """同步工具调用拦截钩子：高危命令直接返回拒绝消息，其余透传 `handler` 执行。

        Args:
            request: 当前工具调用请求。
            handler: 下一层中间件或真实工具的同步执行回调。

        Returns:
            ToolMessage | Command[Any]: 被拦截时返回拒绝 `ToolMessage`，否则返回下游执行结果。
        """
        refusal = self._maybe_refuse(request)
        if refusal is not None:
            return refusal
        return handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """异步工具调用拦截钩子：逻辑与 `wrap_tool_call` 一致，供异步图执行链路调用。

        Args:
            request: 当前工具调用请求。
            handler: 下一层中间件或真实工具的异步执行回调。

        Returns:
            ToolMessage | Command[Any]: 被拦截时返回拒绝 `ToolMessage`，否则返回下游执行结果。
        """
        refusal = self._maybe_refuse(request)
        if refusal is not None:
            return refusal
        return await handler(request)
