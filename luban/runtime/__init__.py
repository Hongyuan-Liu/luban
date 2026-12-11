"""会话运行时包的公共导出入口：汇总会话调度、流式事件、人工审批与斜杠命令接口。

背景与痛点：
    Luban 同时服务于命令行终端（CLI）、Web/Gateway 接口和定时任务。如果每个入口各自调用
    LangGraph `astream`、处理人工审批中断、实现 `/undo` 和 `/compact` 或解析斜杠命令，
    运行状态和交互行为很快就会出现分叉。

核心设计：
    本包将上述能力统一收口到 `AgentSessionRuntime`、类型化事件集合（`RuntimeEvent` 及各
    具体事件类）以及 `dispatch_slash_command`，对外只暴露稳定入口，隐藏底层状态操作细节。
"""

from __future__ import annotations

from luban.runtime.commands import SlashCommandResult, dispatch_slash_command
from luban.runtime.events import (
    ApprovalDecision,
    ApprovalHandler,
    ApprovalRequired,
    EventCallback,
    RuntimeEvent,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from luban.runtime.session import AgentSessionRuntime

__all__ = [
    "AgentSessionRuntime",
    "ApprovalDecision",
    "ApprovalHandler",
    "ApprovalRequired",
    "EventCallback",
    "RuntimeEvent",
    "SlashCommandResult",
    "StatusNotice",
    "TextDelta",
    "ToolCallResult",
    "ToolCallStart",
    "TurnCompleted",
    "TurnError",
    "dispatch_slash_command",
]
