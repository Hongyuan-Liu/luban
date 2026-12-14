"""运行时事件、人工审批数据结构与回调函数类型定义。

背景与痛点：
    `AgentSessionRuntime.run_turn` 运行在底层异步协程中，但消费端可能是终端 REPL、FastAPI
    SSE 流或单元测试。如果直接把 LangGraph 原始流式块暴露给上层，每个调用方都得重复解析
    `AIMessageChunk`、`ToolMessage` 和 `Interrupt` 结构。

核心设计：
    将单轮对话生命周期中的关键节点抽象为不可变 dataclass 事件（联合类型 `RuntimeEvent`），
    并把人工审批交互规范为 `ApprovalRequired` → `ApprovalDecision` 协议，上层只需实现
    `EventCallback` 和 `ApprovalHandler` 即可接入全部运行时反馈。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class TextDelta:
    """单轮对话中模型流式输出的增量文本片段。

    Attributes:
        text: 本次新生成的回复文本片段。
    """

    text: str


@dataclass(frozen=True, slots=True)
class ToolCallStart:
    """模型发起一次工具调用时发出的开始通知事件。

    Attributes:
        name: 被调用的工具名称。
        args: 传给工具的参数字典。
        call_id: 模型为该次工具调用分配的唯一标识（可能为空字符串）。
    """

    name: str
    args: dict[str, Any]
    call_id: str


@dataclass(frozen=True, slots=True)
class ToolCallResult:
    """一次工具调用执行完毕并返回结果时发出的通知事件。

    Attributes:
        name: 已完成执行的工具名称。
        content: 工具返回的文本输出内容。
        call_id: 对应 `ToolCallStart.call_id` 的调用标识。
    """

    name: str
    content: str
    call_id: str


@dataclass(frozen=True, slots=True)
class ApprovalRequired:
    """高危操作触发人工审批（HITL）暂停时发出的审批请求事件。

    Attributes:
        command: 待审批的命令文本；非 Shell 工具时为参数 JSON 或工具名。
        description: 中间件附带的风险说明或操作描述。
        action_index: 本次中断中包含多个待审批动作时的顺序下标（从 0 开始）。
    """

    command: str
    description: str
    action_index: int


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    """调用方针对 `ApprovalRequired` 返回的审批决定。

    Attributes:
        decision: 审批动作，取值为 `approve`（仅放行本次）、`approve_session`（当前会话内放行）、
            `approve_permanent`（永久加入白名单）、`reject`（拒绝执行）或 `edit`（修改命令后执行）。
        edited_command: 当 `decision == "edit"` 时替换执行的新命令文本；其他情况为 `None`。
        reason: 拒绝执行或编辑失败时附带的原因说明；未提供时为 `None`。
    """

    decision: Literal["approve", "approve_session", "approve_permanent", "reject", "edit"]
    edited_command: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class StatusNotice:
    """运行时状态提示事件（如白名单更新、轮次取消、保护机制触发中止等）。

    Attributes:
        message: 面向调用方展示的状态提示文本。
    """

    message: str


@dataclass(frozen=True, slots=True)
class TurnCompleted:
    """单轮对话正常结束或因保护机制安全中止时发出的终结事件。

    Attributes:
        thread_id: 本轮所属会话线程 ID。
        final_text: 本轮最终回复文本（被保护机制中止时为提示说明文本）。
        run_id: 本轮运行的唯一 ID，对应归档数据库 `runs` 表记录。
        latency_ms: 本轮总耗时（毫秒）。
        stop_reason: 结束原因，如 `completed`、`circuit_breaker`、`max_iterations`、`timeout`。
        tool_calls: 本轮累计发起的工具调用次数。
    """

    thread_id: str
    final_text: str
    run_id: str = ""
    latency_ms: int = 0
    stop_reason: str = "completed"
    tool_calls: int = 0


@dataclass(frozen=True, slots=True)
class TurnError:
    """单轮对话抛出未预期异常时发出的终结错误事件。

    Attributes:
        error: 经过脱敏处理后的错误描述文本。
    """

    error: str


RuntimeEvent = (
    TextDelta
    | ToolCallStart
    | ToolCallResult
    | ApprovalRequired
    | StatusNotice
    | TurnCompleted
    | TurnError
)

ApprovalHandler = Callable[[ApprovalRequired], Awaitable[ApprovalDecision]]
EventCallback = Callable[[RuntimeEvent], Awaitable[None] | None]

__all__ = [
    "ApprovalDecision",
    "ApprovalHandler",
    "ApprovalRequired",
    "EventCallback",
    "RuntimeEvent",
    "StatusNotice",
    "TextDelta",
    "ToolCallResult",
    "ToolCallStart",
    "TurnCompleted",
    "TurnError",
]
