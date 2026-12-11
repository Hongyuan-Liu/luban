"""会话归档中间件：把对话新增消息和 Token 用量增量存入 SQLite，并按压缩点分段。

背景与痛点：
    LangGraph 的 `state["messages"]` 混杂了内部合成提醒、大段 `ToolMessage` 输出，且仅靠内存/
    checkpoint 难以支持跨会话全文检索和用量统计；如果只在整轮结束时才写库，长轮次中途超时或取消
    会丢掉前面已生成的对话和 Token 统计；如果把一场几百轮的超长对话全塞进同一条数据库记录，历史
    检索（`session_search`）截取“前 3 条 + 命中窗口 + 后 3 条”时开头和结尾也会偏离当前阶段。

解决思路：
    - `thread_id` 标识一整场完整对话；数据库 `sessions` 表里按上下文压缩节点把它切成一段段
      `session_id`（如 `S1 → S2 → S3`，用 `parent_session_id` 串成链）：底层分段存方便检索取
      合适粒度的上下文并记录每次压缩/每段用量，对外列表和回看历史时再按 `thread_id` 无损合并；
    - 每段只存真实的原始 `HumanMessage` / `AIMessage`（不含压缩总结，也跳过内部合成消息和
      `ToolMessage`），以及该段消耗的 Token 和工具调用次数；
    - 每次模型调用返回（`after_model` / `aafter_model`）和整轮 Agent 结束（`after_agent` /
      `aafter_agent`）都走同一套增量归档逻辑，靠 `archived_message_count` + `message_uid` 防重。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Mapping, Sequence
from typing import Annotated, Any, NotRequired, Optional

from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ContextT,
    PrivateStateAttr,
    ResponseT,
    TracePolicy,
    omit_payload,
)
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_config
from langgraph.runtime import Runtime

from luban.storage import SessionArchive

_IGNORED_LC_SOURCES = frozenset({"learning_nudge", "pinned_skill"})


class SessionArchiveState(AgentState):
    """`SessionArchiveMiddleware` 存在 LangGraph `state` 里的 3 个私有进度字段。

    Attributes:
        last_summarization_cutoff: 上一次已处理的压缩截断下标 `cutoff_index`，用来判断有没有发生新压缩。
        active_archive_session_id: 当前正在写入的数据库 `session_id`（例如 `S1`、`S2`）。
        archived_message_count: 已经存进数据库的消息条数，下次只从该下标往后增量读取。
    """

    last_summarization_cutoff: NotRequired[Annotated[int | None, PrivateStateAttr]]
    active_archive_session_id: NotRequired[Annotated[str | None, PrivateStateAttr]]
    archived_message_count: NotRequired[Annotated[int, PrivateStateAttr]]


def _extract_thread_id(
    runtime: Runtime[Any] | None,
    config: RunnableConfig | None,
) -> str:
    """从配置、运行时对象或当前活动图配置中提取会话线程 ID。

    功能描述：
        正常跑图时第 1 步即可直接命中；后续多级探测是防御性兼容——因为 LangGraph 在不同对象
        和调用方式下存放 `thread_id` 的位置不统一（例如普通 `Runtime` 不含 `config`、`ToolRuntime`
        带有 `config`、未配 checkpointer 时 `execution_info.thread_id` 为 `None`、单测常直接传 mock）：
        1. 显式传入的 `config["configurable"]["thread_id"]`（最常见路径）；
        2. `runtime` 上的 `config`、`execution_info`、`context` 或 `thread_id` 属性；
        3. LangGraph 当前运行上下文的 `get_config()`；
        4. 以上均未找到时兜底返回 `"default"`，避免归档中断。

    Args:
        runtime: LangGraph 运行时上下文对象（可为 `None`）。
        config: LangChain Runnable 运行配置字典（可为 `None`）。

    Returns:
        str: 提取到的线程 ID 字符串，找不到时返回 `"default"`。
    """
    if isinstance(config, Mapping):
        configurable = config.get("configurable")
        if isinstance(configurable, Mapping) and configurable.get("thread_id"):
            return str(configurable["thread_id"])

    if runtime is not None:
        rt_config = getattr(runtime, "config", None)
        if isinstance(rt_config, Mapping):
            configurable = rt_config.get("configurable")
            if isinstance(configurable, Mapping) and configurable.get("thread_id"):
                return str(configurable["thread_id"])

        exec_info = getattr(runtime, "execution_info", None)
        if exec_info is not None and getattr(exec_info, "thread_id", None):
            return str(exec_info.thread_id)

        context = getattr(runtime, "context", None)
        if isinstance(context, Mapping) and context.get("thread_id"):
            return str(context["thread_id"])
        if context is not None and getattr(context, "thread_id", None):
            return str(context.thread_id)

        if getattr(runtime, "thread_id", None):
            return str(runtime.thread_id)

    try:
        active_cfg = get_config()
    except RuntimeError:
        active_cfg = None
    if isinstance(active_cfg, Mapping):
        configurable = active_cfg.get("configurable")
        if isinstance(configurable, Mapping) and configurable.get("thread_id"):
            return str(configurable["thread_id"])

    return "default"


def _extract_text(content: Any) -> str:
    """将消息 `content`（纯文本或多模态分块列表）统一提取为纯文本字符串。

    Args:
        content: 消息内容字段，可能是 `str`、包含文本块/工具块的 `list` 或其他对象。

    Returns:
        str: 提取并拼接后的文本内容；为空或 `None` 时返回空字符串 `""`。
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


def _message_uid(index: int, role: str, message: AnyMessage, content: str) -> str:
    """为单条消息生成稳定的唯一去重 ID，防止同一条消息被重复写进数据库。

    Args:
        index: 该消息在 `state["messages"]` 中的下标位置。
        role: 归档角色名（`"user"` 或 `"assistant"`）。
        message: 原始 LangChain 消息对象。
        content: 已提取的纯文本内容（无 `message.id` 时用于计算内容摘要）。

    Returns:
        str: 优先返回 `message.id`；缺失时生成 `"idx:<下标>:<角色>:<sha256前16位>"`。
    """
    if getattr(message, "id", None):
        return str(message.id)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
    return f"idx:{index}:{role}:{digest}"


def _extract_usage(message: AIMessage) -> tuple[int, int, int, int]:
    """从一条 `AIMessage` 中提取 Token 消耗统计与工具调用次数。

    功能描述：
        前 3 个 Token 数值从 LangChain 统一封装的 `message.usage_metadata` 中读取（兼容标准
        `input_token_details["cache_read"]` 与直接放在顶层的 `cache_read_input_tokens`）；
        第 4 个数值取自 `message.tool_calls` 列表长度。缺失项统一按 `0` 处理。

    Args:
        message: 模型返回的一条 `AIMessage`。

    Returns:
        tuple[int, int, int, int]: `(input_tokens, output_tokens, cache_read_tokens, tool_calls)`。
    """
    usage = getattr(message, "usage_metadata", None)
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    if isinstance(usage, Mapping):
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        details = usage.get("input_token_details")
        if isinstance(details, Mapping):
            cache_read_tokens = int(details.get("cache_read") or 0)
        elif "cache_read_input_tokens" in usage:
            cache_read_tokens = int(usage.get("cache_read_input_tokens") or 0)
    tool_calls = len(getattr(message, "tool_calls", []) or [])
    return input_tokens, output_tokens, cache_read_tokens, tool_calls


class SessionArchiveMiddleware(AgentMiddleware[SessionArchiveState, ContextT, ResponseT]):
    """把每轮新增对话消息和 Token 用量增量写入 SQLite，遇压缩自动切分 `S1 → S2 → S3` 的中间件。

    功能描述：
        - 增量防重：用 `state["archived_message_count"]` 记住上次存到第几条，只处理新增切片，
          再配合 `message_uid` 保证同一条消息不会重复写进数据库；
        - 边聊边存：`after_model`（每次模型回复后）和 `after_agent`（整轮结束后）都走同一套归档逻辑，
          中途超时或取消也不会丢掉前面已产生的消息和 Token 统计；
        - 按压缩切段：平时一直往当前 `session_id`（如 `S1`）写；当上游压缩中间件更新了
          `state["_summarization_event"]["cutoff_index"]` 时，先把截断点前还没存的原始消息补进 `S1`
          并把 `S1` 标记为结束，再新开 `S2`（`parent_session_id = S1`）继续存截断点后的新消息。
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = SessionArchiveState

    def __init__(
        self,
        archive: SessionArchive,
        *,
        source: str = "cli",
        model_name: str = "",
        workspace_dir: str = "",
    ) -> None:
        """初始化会话归档中间件。

        Args:
            archive: SQLite 会话归档存储实例。
            source: 会话来源标识（如 `"cli"`、`"web"`、`"subagent"`）。
            model_name: 当前 Agent 使用的模型标签，写入 `sessions` 表。
            workspace_dir: 当前工作目录路径，写入 `sessions` 表。
        """
        self._archive = archive
        self._source = source
        self._model_name = model_name
        self._workspace_dir = workspace_dir

    def _archive_slice(
        self,
        session_id: str,
        messages: Sequence[AnyMessage],
        start_index: int,
    ) -> None:
        """把一段新增消息切片的正文和汇总用量写进指定 `session_id` 对应的数据库记录。

        功能描述：
            1. 先在内存中累计整段切片的 Token 消耗与工具调用次数，循环完统一更新一次 `sessions` 表；
            2. 只处理 `HumanMessage`（跳过内部合成消息）和 `AIMessage`（正文非空才写 `messages` 表，
               但纯调工具、无文字的 `AIMessage` 其 Token 和工具次数照样累加）；
            3. `ToolMessage`、`SystemMessage` 直接忽略，避免大段工具输出撑爆数据库。

        Args:
            session_id: 要写入的目标 `session_id`（如 `S1`、`S2`）。
            messages: 从 `state["messages"]` 切出来的一段新增消息。
            start_index: 这段切片首条消息在完整 `state["messages"]` 中的起始下标（用来还原全局下标，
                给 `_message_uid()` 生成稳定的去重 ID）。
        """
        total_in = 0
        total_out = 0
        total_cache = 0
        total_tools = 0

        for offset, msg in enumerate(messages):
            idx = start_index + offset

            if isinstance(msg, HumanMessage):
                lc_source = msg.additional_kwargs.get("lc_source")
                if lc_source in _IGNORED_LC_SOURCES:
                    continue
                text = _extract_text(msg.content)
                if text.strip():
                    self._archive.append_message(
                        session_id,
                        "user",
                        text,
                        message_uid=_message_uid(idx, "user", msg, text),
                    )
            elif isinstance(msg, AIMessage):
                in_tok, out_tok, cache_tok, tc_count = _extract_usage(msg)
                total_in += in_tok
                total_out += out_tok
                total_cache += cache_tok
                total_tools += tc_count

                text = _extract_text(msg.content)
                if text.strip():
                    self._archive.append_message(
                        session_id,
                        "assistant",
                        text,
                        message_uid=_message_uid(idx, "assistant", msg, text),
                    )

        if total_in or total_out or total_cache or total_tools:
            self._archive.record_usage(
                session_id,
                input_tokens=total_in,
                output_tokens=total_out,
                cache_read_tokens=total_cache,
                tool_calls=total_tools,
            )

    def after_agent(
        self,
        state: SessionArchiveState,
        runtime: Runtime[ContextT] | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> dict[str, Any] | None:
        """核心归档入口：把 `state["messages"]` 里新增的原始消息和用量存到当前 `thread_id` 下。

        功能描述：
            每次模型回复完（`after_model`）和整轮 Agent 结束（`after_agent`）都会调用本方法：
            1. 找到或新建当前 `thread_id` 下正在写入的 `session_id`（例如首段 `S1`）；
            2. 从上次记下的 `archived_message_count` 往后切出新增原始消息，写入数据库并累加 Token；
            3. 如果上游发生了新的上下文压缩（`cutoff_index` 变化），先把截断点前未存的消息补写进旧段
               `S1` 并标记为压缩结束，再新建下一段 `S2`（`parent_session_id = S1`），把截断点后的
               新消息写入 `S2`（注意：只存原始消息，压缩总结本身不存库）；
            4. 把最新 `session_id`、已存消息总数和压缩截断点写回 `state`；若无任何变化返回 `None`。

        Args:
            state: 当前 Agent 图状态（读取 `messages`、`_summarization_event` 与上次归档进度）。
            runtime: LangGraph 运行时上下文（用于提取 `thread_id`）。
            config: 可选的 Runnable 运行配置（优先用于提取 `thread_id`）。

        Returns:
            dict[str, Any] | None: 归档进度有推进时返回更新字典写回 `state`；无变化时返回 `None`。
        """
        thread_id = _extract_thread_id(runtime, config)
        messages = list(state.get("messages") or [])

        prior_session_id = state.get("active_archive_session_id")
        session_id = prior_session_id
        if not session_id:
            active = self._archive.get_active_session_for_thread(thread_id)
            if active is not None:
                session_id = active.session_id
            else:
                session_id = uuid.uuid4().hex
                self._archive.create_session(
                    session_id,
                    thread_id,
                    source=self._source,
                    model=self._model_name,
                    workspace_dir=self._workspace_dir,
                )

        prior_count = int(state.get("archived_message_count") or 0)
        start_idx = min(max(0, prior_count), len(messages))

        event = state.get("_summarization_event")
        last_cutoff = state.get("last_summarization_cutoff")
        new_cutoff: int | None = None
        if isinstance(event, Mapping) and isinstance(event.get("cutoff_index"), int):
            new_cutoff = int(event["cutoff_index"])

        split_happened = False
        if new_cutoff is not None and new_cutoff != last_cutoff:
            split_idx = min(max(start_idx, new_cutoff), len(messages))
            if split_idx > start_idx:
                self._archive_slice(session_id, messages[start_idx:split_idx], start_idx)
                start_idx = split_idx
            new_session_id = uuid.uuid4().hex
            self._archive.split_session_on_compression(
                thread_id, new_session_id, model=self._model_name
            )
            session_id = new_session_id
            split_happened = True

        if start_idx < len(messages):
            self._archive_slice(session_id, messages[start_idx:], start_idx)

        if (
            not split_happened
            and session_id == prior_session_id
            and len(messages) == prior_count
            and new_cutoff == last_cutoff
        ):
            return None

        update: dict[str, Any] = {
            "active_archive_session_id": session_id,
            "archived_message_count": len(messages),
        }
        if new_cutoff is not None:
            update["last_summarization_cutoff"] = new_cutoff
        return update

    def after_model(
        self,
        state: SessionArchiveState,
        runtime: Runtime[ContextT] | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> dict[str, Any] | None:
        """同步模型后置钩子：每完成一次 LLM 调用即增量归档，防止中途超时丢失消息与用量。"""
        return self.after_agent(state, runtime, config)

    async def aafter_model(
        self,
        state: SessionArchiveState,
        runtime: Runtime[ContextT] | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> dict[str, Any] | None:
        """异步模型后置钩子：每完成一次异步 LLM 调用即增量归档消息与 Token 用量。"""
        return self.after_agent(state, runtime, config)

    async def aafter_agent(
        self,
        state: SessionArchiveState,
        runtime: Runtime[ContextT] | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> dict[str, Any] | None:
        """异步代理后置钩子：整轮结束后收尾归档新增消息与用量，遇压缩则切出新段。"""
        return self.after_agent(state, runtime, config)
