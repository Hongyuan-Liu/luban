"""非交互式高危命令拦截中间件模块。

在 `policy.approval_mode == "deny_dangerous"` 模式下（常见于无人值守、批处理或不想弹人工审批
的场景），本中间件通过 `wrap_tool_call` / `awrap_tool_call` 拦截大模型对 `execute` 工具的调用，
直接拒绝命中的高危 Shell 命令，并以带 `status="error"` 的 `ToolMessage` 告知模型拒绝原因，
避免中断整轮对话。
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
    """在 `deny_dangerous` 模式下自动拒绝高危 `execute` 命令的中间件。

    功能描述：
        挂接在 Agent 工具调用链路上，遵循“洋葱拦截器”模式：
        - 非 `deny_dangerous` 模式、非 `execute` 工具或已放行的命令：透传给下游 `handler` 执行；
        - 命中危险命令规则的 `execute` 调用：短路拦截，不执行真实 Shell 命令，返回结构化拒绝
          `ToolMessage` 让模型知晓原因并自行调整方案。
    """

    def __init__(self, policy: ApprovalPolicy) -> None:
        """初始化拦截中间件并绑定安全审批策略。

        Args:
            policy: 安全审批策略实例，提供当前审批模式、白名单判定与危险命令规则检测。
        """
        self._policy = policy

    def _maybe_refuse(self, request: ToolCallRequest) -> ToolMessage | None:
        """检查当前工具调用是否应被拒绝；需拦截时构造错误 `ToolMessage`，否则返回 `None`。

        Args:
            request: 待执行的工具调用请求，包含 `tool_call` 载荷与 `runtime` 运行时上下文。

        Returns:
            ToolMessage | None: 命中拒绝条件时返回携带原始 `tool_call_id` 和拒绝详情的错误消息；
            允许放行时返回 `None`。
        """
        # 非 deny_dangerous 模式或非 execute 工具调用，直接返回 None 放行
        if self._policy.approval_mode != "deny_dangerous":
            return None
        if request.tool_call.get("name") != "execute":
            return None

        # 提取待执行命令与会话 ID（用于查本会话命令白名单）；命中命令白名单或非危险命令则放行
        command = _extract_command(request.tool_call)
        session_id = _extract_session_id(request.runtime)
        if self._policy.is_allowed(command, session_id=session_id):
            return None

        # 收集命中的危险规则原因，组装为结构化 JSON 负载便于模型解析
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
        # 返回与原 tool_call_id 配对的错误 ToolMessage（不抛异常，确保对话可继续恢复）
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
        """同步工具调用拦截钩子：高危命令直接短路返回拒绝消息，其余透传 `handler`。

        Args:
            request: 当前工具调用请求。
            handler: 下一层中间件或真实工具的执行回调。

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
