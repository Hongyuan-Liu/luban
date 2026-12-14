"""长期记忆（`MEMORY.md` / `USER.md`）首轮冻结注入中间件。

背景与痛点：
    Luban 的长期记忆采用“策展式（Curated）”方案——不是把所有历史对话塞进向量库，而是由 Agent
    通过 `memory` 工具主动筛选提炼真正长期有用的条目，维护成两个精简 Markdown 文件：
    - `MEMORY.md`：项目事实、环境经验、踩坑记录（默认上限 2200 字）；
    - `USER.md`：用户偏好、沟通习惯、工作流约定（默认上限 1375 字）。

    如果每次调大模型都现读磁盘并在当前会话中途修改 `SystemMessage`，会引发两个问题：
    1. 破坏 Prompt Cache：模型刚调 `memory` 工具写了 1 条新记忆，下一轮 `SystemMessage` 变了，
       整段系统提示词和前面对话的前缀缓存全部失效；
    2. 没必要立刻写进系统提示词：当前对话中途刚记住的事本来就在 `state["messages"]` 上下文里，
       模型已经看得到，新记忆只需写进磁盘，等下次开启新会话（`/new`）时再加载到系统提示词即可。

解决思路：
    - `before_agent` / `abefore_agent`：每轮开始先重置单轮写记忆失败计数；仅在每个会话第 1 轮
      （`state["frozen_memory_block"] is None`）从磁盘加载最新 `MEMORY.md` / `USER.md`，渲染并
      冻结进 `state["frozen_memory_block"]`，后续轮次跳过读盘；
    - `wrap_model_call` / `awrap_model_call`：每次调大模型前，通过 `append_to_system_message()`
      把冻结好的记忆块追加到 `system_message` 末尾（与上游 `LubanContextMiddleware` 顺序拼接，
      不会互相覆盖）。
"""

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

from luban.memory import (
    ENTRY_DELIMITER,
    CuratedMemoryStore,
    render_memory_system_block,
)


class LubanMemoryState(AgentState):
    """`LubanMemoryMiddleware` 存在 LangGraph `state` 里的私有状态字段。

    Attributes:
        frozen_memory_block: 首轮冻结后的长期记忆系统提示文本块。用 `PrivateStateAttr` 标为
            内部私有字段（不暴露给外部输入输出），用 `NotRequired` 允许第 1 轮前尚未赋值。
    """

    frozen_memory_block: NotRequired[Annotated[str, PrivateStateAttr]]


class LubanMemoryMiddleware(AgentMiddleware[LubanMemoryState, ContextT, ResponseT]):
    """在每个会话第 1 轮加载并冻结 `MEMORY.md` / `USER.md`，后续直接复用的长期记忆中间件。

    功能描述：
        通过两对生命周期钩子配合工作：
        1. `before_agent` / `abefore_agent`：每轮开始先重置 `store` 的单轮写记忆失败次数上限；
           仅在会话第 1 轮（`frozen_memory_block is None`）从磁盘刷新最新记忆并冻结进 `state`，
           同一会话后续轮次不再读盘，保证系统提示词稳定、命中 Prompt Cache；
        2. `wrap_model_call` / `awrap_model_call`：每次调大模型前，把冻结的记忆块追加到
           `request.system_message` 末尾（不覆盖上游中间件已写入的内容）。
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = LubanMemoryState

    def __init__(
        self,
        store: CuratedMemoryStore,
        *,
        memory_char_limit: int | None = None,
        user_char_limit: int | None = None,
    ) -> None:
        """初始化长期记忆中间件。

        Args:
            store: 长期记忆存储实例，负责 `MEMORY.md` / `USER.md` 的磁盘读写、字符预算与文件锁。
            memory_char_limit: `MEMORY.md` 字符上限；未传时沿用 `store` 内部配置（默认 2200）。
            user_char_limit: `USER.md` 字符上限；未传时沿用 `store` 内部配置（默认 1375）。
        """
        self._store = store
        limits = getattr(store, "_limits", {})
        self._memory_char_limit = (
            memory_char_limit if memory_char_limit is not None else int(limits.get("memory", 2200))
        )
        self._user_char_limit = (
            user_char_limit if user_char_limit is not None else int(limits.get("user", 1375))
        )

    def _current_snapshot_from_store(self) -> dict[str, str]:
        """从 `store` 读取刚刚由磁盘刷新好的 `memory` / `user` 文本快照。

        功能描述：
            同一个进程里开启新会话（`/new`）时，多个会话共用同一个 `store` 实例；`store` 自己
            缓存的旧 `frozen_snapshot` 可能还停留在上一场会话。因此这里优先直接拼接刚由
            `load_from_disk()` 刷新出来的 `store._entries`，确保新会话读到最新写入磁盘的记忆；
            若传入的是没有 `_entries` 属性的测试 mock 对象，再回退调用 `get_frozen_snapshot()`。

        Returns:
            dict[str, str]: 包含 `"memory"` 和 `"user"` 两个键的拼接文本字典。
        """
        entries = getattr(self._store, "_entries", None)
        if isinstance(entries, dict):
            return {
                "memory": ENTRY_DELIMITER.join(entries.get("memory", ())),
                "user": ENTRY_DELIMITER.join(entries.get("user", ())),
            }
        return self._store.get_frozen_snapshot()

    def before_agent(
        self,
        state: LubanMemoryState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """同步前置钩子：每轮重置写记忆失败计数，并仅在第 1 轮读盘冻结长期记忆。

        Args:
            state: 当前 Agent 图状态。
            runtime: LangGraph 运行时上下文（本钩子未使用）。

        Returns:
            dict[str, Any] | None: 第 1 轮返回 `{"frozen_memory_block": ...}` 合并进 `state`；
            第 2 轮起因 `frozen_memory_block` 已非 `None`，直接返回 `None` 保持不变。
        """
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
        state: LubanMemoryState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """异步前置钩子：直接委托 `before_agent` 重置失败计数并执行首轮记忆冻结。"""
        return self.before_agent(state, runtime)

    def _inject_memory(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        """把冻结在 `state["frozen_memory_block"]` 里的长期记忆块追加到 `system_message` 末尾。

        Args:
            request: 原始模型请求对象（已包含基础提示词与上游中间件追加的内容）。

        Returns:
            ModelRequest[ContextT]: 追加记忆块后的新请求副本；无记忆块时原样返回。
        """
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
        """同步模型调用钩子：追加冻结长期记忆块后交给下游 `handler` 发起请求。

        Args:
            request: 即将发往大模型的请求对象。
            handler: 下一层中间件或实际调用大模型的同步回调。

        Returns:
            ModelResponse[ResponseT]: 下游返回的大模型响应结果。
        """
        return handler(self._inject_memory(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        """异步模型调用钩子：追加冻结长期记忆块后交给下游异步 `handler` 发起请求。

        Args:
            request: 即将发往大模型的请求对象。
            handler: 下一层中间件或实际调用大模型的异步回调。

        Returns:
            ModelResponse[ResponseT]: 下游返回的大模型响应结果。
        """
        return await handler(self._inject_memory(request))
