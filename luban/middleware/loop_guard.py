"""循环护栏中间件：限制单轮大模型调用次数，并熔断同一工具的连续失败死循环。

背景与痛点：
    Agent 自主跑循环时经常出现两种失控，且 LangGraph 原生能力覆盖不到：
    1. 同一个工具反复报错（比如命令参数错、权限不够）：很多工具失败时**不会抛 Python 异常**，
       而是正常返回一条写着 `Error:` 或 `Exit code: 1` 的 `ToolMessage`，框架看不出它失败了，
       模型可能死磕重试十几次白烧 Token；
    2. 单轮死循环兜圈子：LangGraph 原生 `recursion_limit` 统计的是整张图所有节点步数（模型、
       工具、中间件全算），没法精确限制“这一轮最多允许调用几次大模型”；
    3. 并发与嵌套代理的计数隔离：Web/多会话可能并发执行，主代理内部又会调用子代理，计数器如果用
       普通全局变量会互相串台，所以必须用 `ContextVar` 按轮次隔离，再按 `id(中间件)` 区分主/子代理。

解决思路：
    - `before_agent` / `abefore_agent`：每轮提问开始重置本轮计数器；
    - `before_model` / `abefore_model`：每次调大模型前检查 `model_calls`，达到 `max_iterations`
      就抛 `LoopIterationLimitError` 强停；
    - `wrap_tool_call` / `awrap_tool_call`：同时拦截工具异常和 4 类“软失败”返回值；连续失败达到
      `max_consecutive_failures` 时触发熔断（主代理默认抛 `LoopCircuitBreakerError` 停止本轮，
      子代理常配 `raise_on_trip=False` 返回错误 `ToolMessage` 逼模型换方案）；
    - `loop_guard_turn_scope()`：每轮开始通过 `with loop_guard_turn_scope():` 绑定本轮专属字典
      `{id(中间件): _TurnGuardState}`，保证同一轮内跨节点共享计数、不同并发轮次互不干扰。
"""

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
    """单个代理在一轮对话内的可变计数器，配合 `ContextVar` 实现并发轮次隔离。

    Attributes:
        failures: 同一工具连续失败的次数（执行成功或换成别的工具后会重置）。
        last_tool: 最近一次失败的工具名；当前无连续失败记录时为 `None`。
        model_calls: 本轮已触发的大模型调用次数，用于检查 `max_iterations` 上限。
    """

    failures: int = 0
    last_tool: str | None = None
    model_calls: int = 0


_TURN_GUARD_REGISTRY: ContextVar[dict[int, _TurnGuardState] | None] = ContextVar(
    "luban_loop_guard_registry", default=None
)


@contextmanager
def loop_guard_turn_scope() -> Iterator[None]:
    """为当前同步/异步执行上下文绑定一份全新的本轮护栏计数器字典。

    功能描述：
        配合 `with loop_guard_turn_scope():` 使用（由 `AgentSessionRuntime.run_turn` 在每轮开始时
        进入）：进入时往 `_TURN_GUARD_REGISTRY` 写入本轮专属空字典 `{}` 并拿到旧值还原凭证 `token`；
        无论本轮正常结束还是抛异常退出，`finally` 都会调用 `reset(token)` 精确恢复外层旧值
        （安全支持嵌套，不泄漏到下一次调用）。
    """
    token = _TURN_GUARD_REGISTRY.set({})
    try:
        yield
    finally:
        _TURN_GUARD_REGISTRY.reset(token)


class LoopCircuitBreakerError(RuntimeError):
    """同一工具连续失败达到熔断阈值时抛出的异常。

    上层 `AgentSessionRuntime` 会捕获此异常，补齐悬挂的 `tool_call` 状态并友好告知用户停止原因。

    Attributes:
        tool_name: 触发熔断的工具名称。
        failure_count: 连续失败的次数。
        last_error: 最近一次失败的错误描述。
    """

    def __init__(self, tool_name: str, failure_count: int, last_error: str) -> None:
        """初始化熔断异常并保存触发信息。

        Args:
            tool_name: 连续失败的工具名。
            failure_count: 累计连续失败次数。
            last_error: 最后一次失败的错误原因。
        """
        self.tool_name = tool_name
        self.failure_count = failure_count
        self.last_error = last_error
        super().__init__(
            f"Circuit breaker tripped for tool '{tool_name}' after "
            f"{failure_count} consecutive failures: {last_error}"
        )


class LoopIterationLimitError(RuntimeError):
    """单轮对话的大模型调用次数达到 `max_iterations` 上限时抛出的异常。

    Attributes:
        max_iterations: 配置允许的单轮最大大模型调用次数。
    """

    def __init__(self, max_iterations: int) -> None:
        """初始化迭代超限异常。

        Args:
            max_iterations: 触发限制的单轮最大模型调用次数。
        """
        self.max_iterations = max_iterations
        super().__init__(f"Turn exceeded maximum iteration limit ({max_iterations} iterations).")


class LoopGuardState(AgentState):
    """`LoopGuardMiddleware` 注册在 LangGraph `state` 中的私有失败记录字段。

    Attributes:
        loop_consecutive_failures: 记录在图状态中的连续失败次数（每轮开始由 `before_agent` 清零）。
        loop_last_failed_tool: 记录在图状态中的最近一次失败工具名（每轮开始清零为 `None`）。
    """

    loop_consecutive_failures: NotRequired[Annotated[int, PrivateStateAttr]]
    loop_last_failed_tool: NotRequired[Annotated[str | None, PrivateStateAttr]]


def _extract_text(content: Any) -> str:
    """将 `ToolMessage.content`（纯字符串、多模态分块列表或其他对象）统一提取为纯文本。

    Args:
        content: 工具消息的 `content` 字段。

    Returns:
        str: 提取并拼接后的纯文本字符串；为 `None` 时返回空串 `""`。
    """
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
    """判断文本是否以非零退出码（`Exit code: N` 且 `N != 0`）开头。

    Args:
        text: 已去除左侧空白的工具输出文本。

    Returns:
        bool: 以 `Exit code` 开头且退出码非 0（或无法解析数字）时返回 `True`，否则返回 `False`。
    """
    if not text.startswith("Exit code"):
        return False
    match = _EXIT_CODE_RE.match(text)
    if match is None:
        return True
    return int(match.group(1)) != 0


def _failure_reason_from_message(message: ToolMessage) -> str | None:
    """检查单条 `ToolMessage` 是否属于“软失败”（未抛异常但内容表示失败），并返回错误原因。

    功能描述：
        按 4 类信号依次检查（命中任意一类就返回错误文本，全部未命中返回 `None` 表示成功）：
        1. `message.status == "error"`；
        2. `message.artifact` 字典中的 `exit_code` 非空且不为 `0`；
        3. 正文以 `"Error:"` / `"Command blocked"` 或非零 `Exit code` 开头；
        4. 正文包含非零 `[Command failed with exit code N]` 标记。

    Args:
        message: 工具执行返回的 `ToolMessage`。

    Returns:
        str | None: 判定失败时返回可读错误原因；执行成功返回 `None`。
    """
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
    """从工具返回值（`ToolMessage` 或包含 `update["messages"]` 的 `Command`）中提取首个失败原因。

    Args:
        result: 下游工具返回的 `ToolMessage` 或 LangGraph `Command` 对象。

    Returns:
        str | None: 检测到软失败时返回错误文本；执行成功返回 `None`。
    """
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
    """检测同工具连续失败循环并强制限制单轮模型调用次数的护栏中间件。

    功能描述：
        通过三对生命周期钩子配合保护单轮执行不失控：
        1. `before_agent` / `abefore_agent`：每轮用户提问开始时重置本轮迭代与失败计数器；
        2. `before_model` / `abefore_model`：每次调大模型前校验是否超出 `max_iterations`，
           超限时抛 `LoopIterationLimitError`，未超限则递增 `model_calls`；
        3. `wrap_tool_call` / `awrap_tool_call`：包裹每次工具执行——原样放行 `GraphBubbleUp`
           （如人工审批中断），把普通异常和软失败返回值都计入连续失败次数；一旦有工具成功即清零，
           连续失败达 `max_consecutive_failures` 时按 `raise_on_trip` 决定抛异常还是返回警告消息。
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = LoopGuardState

    def __init__(
        self,
        max_consecutive_failures: int = 3,
        raise_on_trip: bool = True,
        max_iterations: int | None = None,
    ) -> None:
        """初始化循环护栏中间件。

        Args:
            max_consecutive_failures: 同一工具触发熔断的连续失败次数阈值（最小为 1，默认 3）。
            raise_on_trip: 触发熔断时的动作——`True` 抛 `LoopCircuitBreakerError` 立刻中止本轮；
                `False` 返回错误 `ToolMessage` 警告模型停止重试并换方案（子代理常用此模式）。
            max_iterations: 单轮允许的最大大模型调用次数；为 `None` 时不限制。
        """
        self._max_consecutive_failures = max(1, int(max_consecutive_failures))
        self._raise_on_trip = bool(raise_on_trip)
        self._max_iterations = max(1, int(max_iterations)) if max_iterations is not None else None
        self._turn_state: ContextVar[_TurnGuardState | None] = ContextVar(
            f"luban_loop_guard_state_{id(self)}", default=None
        )

    def _reset_state(self) -> _TurnGuardState:
        """为本轮创建全新的 `_TurnGuardState` 并写入当前活跃的 `ContextVar` 容器。

        Returns:
            _TurnGuardState: 重置后的新计数器实例。
        """
        fresh = _TurnGuardState()
        registry = _TURN_GUARD_REGISTRY.get()
        if registry is not None:
            registry[id(self)] = fresh
        else:
            self._turn_state.set(fresh)
        return fresh

    def _get_state(self) -> _TurnGuardState:
        """获取当前轮次的 `_TurnGuardState`；若尚未初始化则按需新建。

        Returns:
            _TurnGuardState: 当前轮次绑定的可变计数器对象。
        """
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
        """同步前置钩子：每轮对话开始时重置本轮内存计数器与图状态中的失败记录。

        Args:
            state: 当前 Agent 图状态（本钩子无需读取旧值）。
            runtime: LangGraph 运行时上下文（本钩子未使用）。

        Returns:
            dict[str, Any] | None: 将图状态中的连续失败计数清零的更新字典。
        """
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
        """异步前置钩子：直接委托 `before_agent` 重置本轮计数与私有状态。"""
        return self.before_agent(state, runtime)

    def before_model(
        self,
        state: LoopGuardState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """同步模型前置钩子：每次调大模型前检查并递增本轮模型调用次数。

        Args:
            state: 当前 Agent 图状态（未使用）。
            runtime: LangGraph 运行时上下文（未使用）。

        Returns:
            dict[str, Any] | None: 始终返回 `None`（计数保存在轮次 `ContextVar` 中）。

        Raises:
            LoopIterationLimitError: 当本轮模型调用次数已达到 `max_iterations` 上限时抛出。
        """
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
        """异步模型前置钩子：直接委托 `before_model` 校验单轮模型调用上限。"""
        return self.before_model(state, runtime)

    def _record_success(self) -> None:
        """记录一次工具执行成功，立即清零连续失败计数与最近失败工具名。"""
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
        """记录一次工具失败，并在同一工具连续失败达到阈值时执行熔断动作。

        Args:
            tool_name: 失败的工具名。
            tool_call_id: 对应的原始 `tool_call_id`，用于构造配对的警告 `ToolMessage`。
            reason: 本次失败的错误描述。
            cause: 若失败源自异常，传入原始异常以保留 `raise ... from cause` 异常链。

        Returns:
            ToolMessage | None: 未达阈值返回 `None`；达阈值且 `raise_on_trip=False` 时返回警告
            `ToolMessage`。

        Raises:
            LoopCircuitBreakerError: 达阈值且 `raise_on_trip=True` 时抛出。
        """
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
        """处理工具执行抛出的普通异常，计入连续失败并按需触发熔断。

        Args:
            request: 当前工具调用请求。
            exc: 工具执行抛出的异常对象。

        Returns:
            ToolMessage | None: `raise_on_trip=False` 且触发熔断时返回警告消息；否则返回 `None`
            让外层继续向外抛出原异常。

        Raises:
            LoopCircuitBreakerError: 已是熔断异常时原样透传，或本次触发熔断时抛出。
        """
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
        """检查工具返回值是否属于软失败，据此清零或累加连续失败计数。

        Args:
            request: 当前工具调用请求。
            result: 下游工具返回的 `ToolMessage` 或 `Command`。

        Returns:
            ToolMessage | Command[Any]: 正常或未熔断时返回原 `result`；触发警告熔断时返回警告消息。
        """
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
        """同步工具调用钩子：执行工具并监控异常与软失败，连续失败达阈值时触发熔断。

        Args:
            request: 当前工具调用请求。
            handler: 下一层中间件或真实工具的同步执行回调。

        Returns:
            ToolMessage | Command[Any]: 正常工具结果或熔断警告消息。
        """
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
        """异步工具调用钩子：异步执行工具并监控异常与软失败，连续失败达阈值时触发熔断。

        Args:
            request: 当前工具调用请求。
            handler: 下一层中间件或真实工具的异步执行回调。

        Returns:
            ToolMessage | Command[Any]: 正常工具结果或熔断警告消息。
        """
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
