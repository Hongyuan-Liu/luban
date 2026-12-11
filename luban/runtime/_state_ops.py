"""LangGraph 状态底层操作辅助模块：负责事件派发、HITL 审批恢复、检查点撤销与手动上下文压缩。

背景与痛点：
    `AgentSessionRuntime` 除了管理对话主循环外，还要处理三类贴近 LangGraph 图状态细节的操作：
    1. 人工审批中断恢复：需要把 `Interrupt` 转成 `ApprovalRequired` 收集决策，并且不能在恢复
       被校验通过前就提前把命令写入白名单，以免审批中途失败时污染 `ApprovalPolicy`；
    2. 按检查点撤销（`/undo`）：既要跳过内部合成的 `HumanMessage` 找到上一条真实用户输入，
       又要同步恢复 `_RESTORABLE_CHANNELS` 中各中间件私有状态，并保持 `active_archive_session_id`
       与数据库当前活跃分段一致；
    3. 手动压缩上下文（`/compact`）：需要只针对上次压缩点之后的新增有效消息生成摘要，写回
       `_summarization_event`，并在 `SessionArchive` 中把归档分段切分到新段（如 `S1 → S2`）。

核心设计：
    将这些直接读写 LangGraph checkpoint 状态与 `SessionArchive` 的纯函数逻辑拆出到本模块，
    让 `session.py` 聚焦于会话生命周期、流式事件编排与异常恢复。
"""

from __future__ import annotations

import inspect
import json
import logging
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from deepagents.middleware.summarization import SummarizationEvent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, Interrupt, Overwrite

from luban.agent.models import create_chat_model
from luban.config import LubanConfig
from luban.runtime.events import (
    ApprovalDecision,
    ApprovalHandler,
    ApprovalRequired,
    EventCallback,
    RuntimeEvent,
    StatusNotice,
)
from luban.security import ApprovalPolicy
from luban.storage import SessionArchive

logger = logging.getLogger(__name__)

_RESTORABLE_CHANNELS: tuple[tuple[str, Any], ...] = (
    ("_summarization_event", None),
    ("_summarization_session_id", None),
    ("last_summarization_cutoff", None),
    ("archived_message_count", 0),
    ("turns_since_learning", 0),
    ("tool_calls_in_window", 0),
    ("pending_learning_nudge", False),
    ("frozen_context", None),
    ("frozen_memory_block", None),
    ("skills_metadata", None),
    ("skills_load_errors", []),
    ("_skill_tools_disclosed", {}),
    ("hitl_edited_tool_calls", {}),
)


from luban.utils import extract_text


async def emit_event(on_event: EventCallback | None, event: RuntimeEvent) -> None:
    """若已配置回调函数 `on_event`，同步或异步派发一条运行时事件。

    Args:
        on_event: 调用方传入的事件回调（支持普通函数或协程函数），为 `None` 时直接跳过。
        event: 待发送的 `RuntimeEvent` 实例。
    """
    if on_event is None:
        return
    maybe = on_event(event)
    if inspect.isawaitable(maybe):
        await maybe


def _is_user_human_message(msg: AnyMessage) -> bool:
    """判断消息是否为用户真实输入的 `HumanMessage`（排除中间件内部合成消息）。

    功能描述：
        压缩摘要、学习提醒、Pin 技能等内部注入消息同样使用 `HumanMessage`，但会在
        `additional_kwargs["lc_source"]` 标记来源；此处仅把未设置 `lc_source` 的 `HumanMessage`
        视为真实用户提问，供 `/undo` 定位上一轮起点。

    Args:
        msg: 待判断的 LangChain 消息对象。

    Returns:
        bool: 是真实用户输入消息时返回 `True`，否则返回 `False`。
    """
    return isinstance(msg, HumanMessage) and not msg.additional_kwargs.get("lc_source")


def _resolve_event_cutoff(messages: list[AnyMessage], event: Mapping[str, Any]) -> int:
    """解析 `_summarization_event` 在当前 `messages` 列表中对应的截断下标。

    功能描述：
        优先按 `event["cutoff_message_id"]` 在 `messages` 中精确定位对应消息的下标；若缺失或
        未找到匹配 ID，则退回使用 `event["cutoff_index"]`（非整型时兜底为 `0`）。

    Args:
        messages: 当前 LangGraph 状态中的完整消息列表。
        event: 上一次压缩写入的 `_summarization_event` 映射。

    Returns:
        int: 截断点下标（表示该下标之前的原始消息已被压缩摘要替代）。
    """
    cutoff_id = event.get("cutoff_message_id")
    if isinstance(cutoff_id, str) and cutoff_id:
        for idx, msg in enumerate(messages):
            if msg.id == cutoff_id:
                return idx
    raw_cutoff = event.get("cutoff_index", 0)
    return int(raw_cutoff) if isinstance(raw_cutoff, int) else 0


def _effective_messages_for_summary(
    messages: list[AnyMessage],
    event: Mapping[str, Any] | None,
) -> tuple[list[AnyMessage], bool]:
    """计算当前模型实际可见的有效消息列表，并判断是否已处于最新压缩点。

    功能描述：
        若尚未发生过压缩（`event` 为 `None` 或不含合法 `summary_message`），返回全量 `messages`；
        若存在上次压缩摘要，则按截断下标拼接 `[summary_message, *messages[cutoff:]]`。当
        `cutoff >= len(messages)` 时，说明上次压缩之后没有新消息产生，第二个返回值标记为 `True`。

    Args:
        messages: LangGraph 状态里的完整 `messages` 列表。
        event: 状态里的 `_summarization_event` 字典，未压缩过时为 `None`。

    Returns:
        tuple[list[AnyMessage], bool]: `(有效消息列表, 是否已在末尾且无新增消息)`。
    """
    if not messages:
        return [], False
    if event is None or not isinstance(event.get("summary_message"), HumanMessage):
        return list(messages), False
    cutoff = _resolve_event_cutoff(messages, event)
    if cutoff >= len(messages):
        return [event["summary_message"]], True
    return [event["summary_message"], *messages[cutoff:]], False


def _format_transcript_for_summary(messages: Sequence[AnyMessage]) -> str:
    """将有效消息序列格式化为供摘要模型阅读的纯文本对话稿。

    功能描述：
        逐条提取非空文本并按 `"<TYPE>: <前1500字符>"` 拼接；若全部消息都没有可读文本，返回
        `"(empty conversation)"`。

    Args:
        messages: 待参与压缩总结的有效消息序列。

    Returns:
        str: 拼接后的多行对话稿文本。
    """
    lines: list[str] = []
    for msg in messages:
        text = extract_text(msg.content).strip()
        if not text:
            continue
        lines.append(f"{msg.type.upper()}: {text[:1500]}")
    return "\n".join(lines) or "(empty conversation)"


def _fallback_summary(messages: Sequence[AnyMessage]) -> str:
    """在摘要模型调用失败或返回空内容时，生成确定性的兜底简明摘要。

    功能描述：
        从 `messages` 中筛选 `HumanMessage` 和 `AIMessage`，截取每条前 120 字符，最多保留
        最近 6 条并用 `" | "` 连接；若无可提取文本则返回固定英文兜底说明。

    Args:
        messages: 待汇总的有效消息序列。

    Returns:
        str: 兜底摘要字符串。
    """
    snippets: list[str] = []
    for msg in messages:
        if isinstance(msg, (HumanMessage, AIMessage)):
            text = extract_text(msg.content).strip()
            if text:
                snippets.append(f"{msg.type}: {text[:120]}")
    return " | ".join(snippets[-6:]) if snippets else "Previous conversation condensed."


@dataclass(frozen=True, slots=True)
class PendingApproval:
    """暂存的白名单授权记录，待 `HumanInTheLoopMiddleware` 恢复校验通过后再写入策略。

    Attributes:
        kind: 授权范围，`"session"` 表示仅在当前 `thread_id` 内生效，`"permanent"` 表示永久生效。
        command: 用户批准放行的原始 Shell 命令字符串。
    """

    kind: Literal["session", "permanent"]
    command: str


async def apply_pending_approvals(
    approval_policy: ApprovalPolicy,
    pending_approvals: list[PendingApproval],
    thread_id: str,
    *,
    on_event: EventCallback | None,
) -> None:
    """在 HITL 恢复流程通过校验后，批量提交暂存的会话级或永久白名单授权。

    功能描述：
        先复制并清空 `pending_approvals` 避免重复写入，再逐条调用 `approval_policy` 的
        `approve_for_session` 或 `approve_permanently`，并通过 `on_event` 发出 `StatusNotice`。

    Args:
        approval_policy: 当前 Agent 实例使用的安全审批策略对象。
        pending_approvals: 待生效的 `PendingApproval` 列表（调用后会被原地清空）。
        thread_id: 当前会话线程 ID，供会话级白名单绑定作用域。
        on_event: 可选事件回调，用于推送授权成功通知。
    """
    if not pending_approvals:
        return
    batch = list(pending_approvals)
    pending_approvals.clear()
    for item in batch:
        if item.kind == "session":
            approval_policy.approve_for_session(item.command, session_id=thread_id)
            await emit_event(
                on_event, StatusNotice(message=f"Approved for session: {item.command}")
            )
        else:
            approval_policy.approve_permanently(item.command)
            await emit_event(
                on_event, StatusNotice(message=f"Approved permanently: {item.command}")
            )


async def _decide_hitl_payload(
    hitl_payload: Mapping[str, Any],
    pending_approvals: list[PendingApproval],
    *,
    on_event: EventCallback | None,
    approval_handler: ApprovalHandler | None,
) -> dict[str, Any]:
    """处理单个 HITL 中断内的全部 `action_requests`，返回供 LangGraph 恢复的决策字典。

    功能描述：
        依次遍历 `hitl_payload["action_requests"]`：先构造并派发 `ApprovalRequired` 事件；若未配置
        `approval_handler` 则自动拒绝，否则调用审批回调（兼容同步和异步）获取 `ApprovalDecision`。
        最后把 `approve` / `approve_session` / `approve_permanent` / `edit` / `reject` 映射成
        `HumanInTheLoopMiddleware` 期望的决策格式，并将需要写入白名单的命令追加到
        `pending_approvals` 延迟生效。

    Args:
        hitl_payload: 单个 `Interrupt.value` 字典，包含 `action_requests` 列表。
        pending_approvals: 用于收集会话级/永久白名单授权的可变列表。
        on_event: 可选事件回调，用于推送 `ApprovalRequired`。
        approval_handler: 调用方提供的审批处理函数；为 `None` 时一律拒绝。

    Returns:
        dict[str, Any]: 形如 `{"decisions": [...]}` 的恢复决策字典。
    """
    action_requests = list(hitl_payload.get("action_requests") or ())
    decisions: list[dict[str, Any]] = []
    for idx, action_req in enumerate(action_requests):
        action_name = str(action_req.get("name") or "")
        action_args = dict(action_req.get("args") or {})
        raw_cmd = action_args.get("command")
        command = (
            str(raw_cmd)
            if isinstance(raw_cmd, str) and raw_cmd
            else (json.dumps(action_args) if action_args else action_name)
        )
        req = ApprovalRequired(
            command=command,
            description=str(action_req.get("description") or ""),
            action_index=idx,
        )
        await emit_event(on_event, req)

        if approval_handler is None:
            decision = ApprovalDecision(
                decision="reject",
                reason="Command execution denied: no approval handler configured.",
            )
        else:
            maybe = approval_handler(req)
            decision = await maybe if inspect.isawaitable(maybe) else maybe

        if decision.decision == "approve":
            decisions.append({"type": "approve"})
        elif decision.decision == "approve_session":
            if isinstance(raw_cmd, str) and raw_cmd.strip():
                pending_approvals.append(PendingApproval(kind="session", command=raw_cmd))
            decisions.append({"type": "approve"})
        elif decision.decision == "approve_permanent":
            if isinstance(raw_cmd, str) and raw_cmd.strip():
                pending_approvals.append(PendingApproval(kind="permanent", command=raw_cmd))
            decisions.append({"type": "approve"})
        elif decision.decision == "edit":
            if decision.edited_command is None:
                decisions.append(
                    {
                        "type": "reject",
                        "message": decision.reason or "Edit decision missing command.",
                    }
                )
            else:
                edited_args = {**action_args, "command": decision.edited_command}
                decisions.append(
                    {
                        "type": "edit",
                        "edited_action": {"name": action_name, "args": edited_args},
                    }
                )
        else:
            decisions.append({"type": "reject", "message": decision.reason or "Rejected by user."})
    return {"decisions": decisions}


async def resolve_hitl_interrupts(
    interrupts: tuple[Interrupt, ...],
    *,
    on_event: EventCallback | None,
    approval_handler: ApprovalHandler | None,
) -> tuple[Command[Any], list[PendingApproval]]:
    """将 LangGraph 待处理的一组 `Interrupt` 转为 `Command(resume=...)` 与暂存白名单列表。

    功能描述：
        当仅有一个中断时直接将决策字典传入 `Command(resume=decision_payload)`；存在多个并行中断时，
        按 `interrupt.id` 组装映射传入 `Command(resume=resume_map)`，同时汇总所有待延后提交的
        `PendingApproval`。

    Args:
        interrupts: 来自 `graph.aget_state(...).interrupts` 的中断元组。
        on_event: 可选事件回调，用于推送每个动作的 `ApprovalRequired`。
        approval_handler: 调用方提供的审批处理回调。

    Returns:
        tuple[Command[Any], list[PendingApproval]]: `(恢复命令对象, 暂存白名单列表)`。
    """
    pending_approvals: list[PendingApproval] = []
    if len(interrupts) == 1:
        payload = interrupts[0].value if isinstance(interrupts[0].value, Mapping) else {}
        decision_payload = await _decide_hitl_payload(
            payload,
            pending_approvals,
            on_event=on_event,
            approval_handler=approval_handler,
        )
        return Command(resume=decision_payload), pending_approvals

    resume_map: dict[str, Any] = {}
    for intr in interrupts:
        payload = intr.value if isinstance(intr.value, Mapping) else {}
        resume_map[intr.id] = await _decide_hitl_payload(
            payload,
            pending_approvals,
            on_event=on_event,
            approval_handler=approval_handler,
        )
    return Command(resume=resume_map), pending_approvals


def _resolve_terminal_node(graph: CompiledStateGraph[Any, Any, Any, Any]) -> str | None:
    """查找编译后状态图中直连 `END` 的终止节点名称。

    功能描述：
        通过 `aupdate_state(..., as_node=terminal_node)` 写回撤销或修复状态时，需要指定一个
        出边直达 `END` 的节点，确保更新后的图状态不会残留待执行后继节点。若存在多个候选节点，
        按名称字典序取最后一个；找不到时返回 `None`。

    Args:
        graph: 已编译的 LangGraph `CompiledStateGraph` 实例。

    Returns:
        str | None: 终止节点名，无法确定时返回 `None`。
    """
    builder = getattr(graph, "builder", None)
    edges = getattr(builder, "edges", None)
    if not edges:
        return None
    candidates = sorted(
        str(src) for src, dst in edges if dst == END and src != END and str(src) in graph.nodes
    )
    return candidates[-1] if candidates else None


async def undo_last_turn_on_graph(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    session_archive: SessionArchive,
    thread_id: str,
) -> tuple[str, str | None]:
    """沿检查点历史回退到最近一条真实用户提问之前的状态，并返回提示与被撤销的原提问。

    功能描述：
        1. 从当前 `state["messages"]` 倒序定位最近一条真实用户 `HumanMessage`；
        2. 逆序遍历 `graph.aget_state_history`，找到刚不包含该消息的前驱快照 `prior_snapshot`；
        3. 用 `RemoveMessage(id=REMOVE_ALL_MESSAGES)` + `prior_messages` 重置消息列表，用
           `Overwrite` 恢复 `pinned_skills`，并逐个回滚 `_RESTORABLE_CHANNELS` 中已注册的中间件状态；
        4. 对 `active_archive_session_id`，优先与 `session_archive.get_active_session_for_thread`
           对齐，避免回退后把新消息写进已关闭的旧分段；
        5. 通过终止节点（或 `as_node=END` 兜底）提交 `aupdate_state`，让图停留在完整结束态。

    Args:
        graph: 已编译的 LangGraph 状态图。
        session_archive: SQLite 会话归档实例，用于校准当前活跃归档分段 ID。
        thread_id: 目标会话线程 ID。

    Returns:
        tuple[str, str | None]: `(面向用户的中文提示, 被撤销的用户原提问文本)`；无可回退轮次时
            第二项为 `None`。
    """
    config: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    state = await graph.aget_state(config)
    current_values = state.values if isinstance(state.values, Mapping) else {}
    messages = list(current_values.get("messages") or [])

    target_index = -1
    target_msg: HumanMessage | None = None
    for idx in range(len(messages) - 1, -1, -1):
        candidate = messages[idx]
        if _is_user_human_message(candidate):
            assert isinstance(candidate, HumanMessage)
            target_index = idx
            target_msg = candidate
            break

    if target_msg is None:
        return "没有可回退的历史轮次。", None

    prior_snapshot = None
    async for snapshot in graph.aget_state_history(config):
        snap_values = snapshot.values if isinstance(snapshot.values, Mapping) else {}
        snap_msgs = list(snap_values.get("messages") or [])
        if target_msg.id is not None:
            if all(m.id != target_msg.id for m in snap_msgs):
                prior_snapshot = snapshot
                break
        elif len(snap_msgs) <= target_index:
            prior_snapshot = snapshot
            break

    if prior_snapshot is None:
        return "没有可回退的历史轮次。", None

    prior_values = prior_snapshot.values if isinstance(prior_snapshot.values, Mapping) else {}
    prior_messages = list(prior_values.get("messages") or [])
    restore_update: dict[str, Any] = {
        "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *prior_messages],
        "pinned_skills": Overwrite(list(prior_values.get("pinned_skills") or [])),
    }

    channels = graph.channels
    for key, default in _RESTORABLE_CHANNELS:
        if key in channels and (key in current_values or key in prior_values):
            restore_update[key] = prior_values.get(key, default)

    active_segment = session_archive.get_active_session_for_thread(thread_id)
    if "active_archive_session_id" in channels:
        if active_segment is not None:
            restore_update["active_archive_session_id"] = active_segment.session_id
        elif "active_archive_session_id" in current_values:
            restore_update["active_archive_session_id"] = prior_values.get(
                "active_archive_session_id"
            )

    terminal_node = _resolve_terminal_node(graph)
    if terminal_node is not None:
        await graph.aupdate_state(config, restore_update, as_node=terminal_node)
    else:
        await graph.aupdate_state(config, restore_update)
        await graph.aupdate_state(config, None, as_node=END)
    undone_prompt = extract_text(target_msg.content)
    preview = undone_prompt if len(undone_prompt) <= 60 else f"{undone_prompt[:57]}..."
    return f"已回退上一轮对话：{preview}", undone_prompt


async def compress_thread_on_graph(
    graph: CompiledStateGraph[Any, Any, Any, Any],
    session_archive: SessionArchive,
    config: LubanConfig,
    model_override: BaseChatModel | None,
    model_name: str,
    thread_id: str,
    *,
    focus: str | None = None,
) -> str:
    """主动压缩指定线程的上下文历史、写入 `_summarization_event` 并切分归档分段。

    功能描述：
        1. 若当前存在未处理的审批中断、无消息或上次压缩后没有新增消息，直接返回中文提示不执行压缩；
        2. 通过 `_effective_messages_for_summary` 取出当前有效消息并估算压缩前 Token 数，调用
           `model_override` 或按 `config.model` 创建的模型生成摘要（支持 `focus` 聚焦要求）；若模型
           调用异常或返回空文本，自动退回 `_fallback_summary`；
        3. 构造带 `lc_source="summarization"` 标记的摘要 `HumanMessage` 和 `SummarizationEvent`；
        4. 调用 `session_archive.split_session_on_compression` 将当前归档分段切分到新分段
           （`S1 → S2`），再同步更新图状态里的 `_summarization_event`、`last_summarization_cutoff`、
           `active_archive_session_id` 和 `archived_message_count`。

    Args:
        graph: 已编译的 LangGraph 状态图。
        session_archive: SQLite 会话归档实例。
        config: 当前全局配置（在未传 `model_override` 时用于实例化摘要模型）。
        model_override: 可选的显式覆盖聊天模型（常用于测试或自定义注入）。
        model_name: 记录到新归档分段上的模型标识名。
        thread_id: 目标会话线程 ID。
        focus: 可选的摘要重点提示（对应 `/compact <聚焦说明>`）。

    Returns:
        str: 描述压缩条数、Token 变化与新分段 ID 的中文结果文本，或跳过压缩的原因说明。
    """
    run_cfg: RunnableConfig = {"configurable": {"thread_id": thread_id}}
    state = await graph.aget_state(run_cfg)
    if state.interrupts:
        return "当前有待处理的工具审批中断，暂无法压缩上下文。请先完成审批或执行 /undo 回退。"
    values = state.values if isinstance(state.values, Mapping) else {}
    messages = list(values.get("messages") or [])
    if not messages:
        return "当前没有可压缩的对话内容。"

    raw_prev = values.get("_summarization_event")
    prev_event = raw_prev if isinstance(raw_prev, Mapping) else None
    effective, already_at_end = _effective_messages_for_summary(messages, prev_event)
    if already_at_end:
        return "当前会话已是最新压缩状态（上次压缩后暂无新消息）。"

    before_tokens = count_tokens_approximately(effective)
    summary_text = ""
    try:
        model = model_override if model_override is not None else create_chat_model(config.model)
        transcript = _format_transcript_for_summary(effective)
        sys_prompt = (
            "Summarize the conversation concisely, preserving key user goals, "
            "decisions, file paths, commands, and pending tasks."
        )
        if focus and focus.strip():
            sys_prompt += f" Focus especially on preserving: {focus.strip()}."
        response = await model.ainvoke(
            [
                SystemMessage(content=sys_prompt),
                HumanMessage(content=f"Conversation to compress:\n\n{transcript}"),
            ]
        )
        summary_text = extract_text(getattr(response, "content", "")).strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Compression model call failed for thread %s; using fallback summary: %s",
            thread_id,
            exc,
        )
    if not summary_text:
        summary_text = _fallback_summary(effective)

    cutoff_index = len(messages)
    summary_message = HumanMessage(
        content=f"[CONTEXT SUMMARY]: {summary_text}",
        additional_kwargs={"lc_source": "summarization"},
    )
    event: SummarizationEvent = {
        "cutoff_index": cutoff_index,
        "cutoff_message_id": None,
        "summary_message": summary_message,
        "file_path": None,
        "created_at_index": cutoff_index,
    }
    after_tokens = count_tokens_approximately([summary_message])

    created = session_archive.split_session_on_compression(
        thread_id,
        uuid.uuid4().hex,
        model=model_name,
    )
    await graph.aupdate_state(
        run_cfg,
        {
            "_summarization_event": event,
            "last_summarization_cutoff": cutoff_index,
            "active_archive_session_id": created.session_id,
            "archived_message_count": cutoff_index,
        },
    )
    return (
        f"已压缩 {len(effective)} 条消息（约 {before_tokens} -> {after_tokens} tokens）；"
        f"归档已切分至新分段 {created.session_id[:8]}。"
    )
