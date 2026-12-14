"""学习沉淀反思提醒中间件：零额外模型调用、零破坏缓存地提醒模型保存记忆或技能。

背景与痛点：
    Agent 虽然配备了 `memory`（长期记忆）和 `skill_manage`（技能管理）工具，但在连续干活时往往
    只顾着完成当前任务，忘记把新发现的项目经验、用户偏好或可复用流程沉淀下来。

    如果要提醒模型“顺便反思要不要存记忆”，常见做法有 3 个坑：
    1. 每轮结束单独再调一次大模型：平白多花 Token，还拉长用户等回复的延迟；
    2. 动态把提醒写进 `SystemMessage`：会破坏整段 Prompt Cache；
    3. 把提醒写进持久化 `state["messages"]`：会污染真实对话历史，也会干扰 `/undo` 和会话归档。

解决思路：
    通过 `after_model` 统计窗口内的“已完成轮次”和“非学习工具调用次数”，达到双阈值（默认至少 3 轮
    且 5 次工具调用，避免纯闲聊乱触发）时，只把 `state["pending_learning_nudge"]` 标为 `True`；
    等**下一次本来就要发给大模型的请求**到来时，由 `wrap_model_call` 临时在请求副本的 `messages`
    末尾追加一条带 `lc_source="learning_nudge"` 标记的 `HumanMessage`，发完后立刻把标记复位为
    `False`——不额外调模型、不动 `SystemMessage`、也不写进真实聊天历史。
"""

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
    """`LearningNudgeMiddleware` 存在 LangGraph `state` 里的 3 个私有计数与提醒字段。

    Attributes:
        turns_since_learning: 自上次学习沉淀或上次触发提醒以来，已完成文本回复的轮次数。
        tool_calls_in_window: 当前统计窗口内累计触发的非学习类工具调用次数。
        pending_learning_nudge: 是否挂起了一次性反思提醒；为 `True` 时会在下一次模型请求的
            临时 `messages` 副本末尾追加提醒，并在该次模型返回后立即复位为 `False`。
    """

    turns_since_learning: NotRequired[Annotated[int, PrivateStateAttr]]
    tool_calls_in_window: NotRequired[Annotated[int, PrivateStateAttr]]
    pending_learning_nudge: NotRequired[Annotated[bool, PrivateStateAttr]]


class LearningNudgeMiddleware(AgentMiddleware[LearningNudgeState, ContextT, ResponseT]):
    """在累计工作达到双阈值后，于下一次正常请求末尾附带一次性反思提醒的中间件。

    功能描述：
        通过两对生命周期钩子完成“计数挂起 → 下次附带发送 → 用完复位”：
        1. `after_model` / `aafter_model`：检查模型刚生成的最新一条 `AIMessage`——
           调了 `memory` / `skill_manage` 就清零计数；调了普通工具就累加 `tool_calls_in_window`；
           纯文本收尾就递增 `turns_since_learning`，同时达到 `interval_turns` 和 `min_tool_calls`
           时置 `pending_learning_nudge = True`；
        2. `wrap_model_call` / `awrap_model_call`：若 `pending_learning_nudge` 为 `True`，在本次
           请求副本的 `messages` 末尾附带瞬时 `HumanMessage`（不改 `SystemMessage`，不写入 `state`）。
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = LearningNudgeState

    def __init__(
        self,
        *,
        interval_turns: int = 3,
        min_tool_calls: int = 5,
    ) -> None:
        """初始化学习反思提醒中间件。

        Args:
            interval_turns: 触发提醒所需的最小完成轮次数（最小为 1，默认 3）。
            min_tool_calls: 统计窗口内所需的最小工具调用次数（最小为 0，默认 5），用来防止纯闲聊
                对话频繁触发无意义的记忆反思。
        """
        self._interval_turns = max(1, int(interval_turns))
        self._min_tool_calls = max(0, int(min_tool_calls))

    def _with_transient_nudge(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        """当 `pending_learning_nudge` 为 `True` 时，在请求副本 `messages` 末尾追加瞬时提醒。

        Args:
            request: 即将发往大模型的原始请求对象。

        Returns:
            ModelRequest[ContextT]: 追加瞬时提醒后的新请求副本；未挂起提醒时原样返回。
        """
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
        """同步模型调用钩子：若已挂起提醒则附加瞬时反思消息，再交给下游 `handler` 发送。

        Args:
            request: 即将发往大模型的请求对象。
            handler: 下一层中间件或实际调用大模型的同步回调。

        Returns:
            ModelResponse[ResponseT]: 下游返回的大模型响应结果。
        """
        return handler(self._with_transient_nudge(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        """异步模型调用钩子：若已挂起提醒则附加瞬时反思消息，再交给下游异步 `handler` 发送。

        Args:
            request: 即将发往大模型的请求对象。
            handler: 下一层中间件或实际调用大模型的异步回调。

        Returns:
            ModelResponse[ResponseT]: 下游返回的大模型响应结果。
        """
        return await handler(self._with_transient_nudge(request))

    def after_model(
        self,
        state: LearningNudgeState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """同步模型后置钩子：根据模型刚输出的消息更新轮次/工具计数，并在达标时挂起提醒。

        Args:
            state: 当前 Agent 图状态（读取最新一条消息和 3 个私有字段）。
            runtime: LangGraph 运行时上下文（本钩子未使用）。

        Returns:
            dict[str, Any] | None: 需要合并回 `state` 的更新字典；无需修改时返回 `None`。
        """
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
        """异步模型后置钩子：直接委托 `after_model` 更新计数与提醒标记。"""
        return self.after_model(state, runtime)
