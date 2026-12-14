"""Luban 自定义中间件包：挂接在 DeepAgents / LangGraph 执行链路上的 7 个核心中间件。

各模块职责一览：
- `command_deny.py`: 在 `deny_dangerous` 模式下自动拒绝高危 `execute` 命令（不弹窗也不中断对话）；
- `context.py`: 首轮冻结加载 `SOUL.md`、`LUBAN.md`、`AGENTS.md`，过注入扫描与截断后追加进系统提示词；
- `memory.py`: 首轮冻结加载长期记忆 `MEMORY.md` / `USER.md`，新写入的记忆下个新会话生效以保住缓存；
- `skills.py`: 原地替换 DeepAgents 内置 `SkillsMiddleware`，补上禁用技能过滤与同会话新建技能即时置顶；
- `learning_nudge.py`: 达到轮次和工具调用阈值后，在下一次请求末尾附带一次性反思提示引导沉淀记忆/技能；
- `loop_guard.py`: 监控单轮模型调用上限与同工具连续失败（含软失败返回值），达阈值触发熔断；
- `session_archive.py`: 每次模型返回与整轮结束时增量归档原始对话与 Token 用量，遇压缩按 `S1 → S2` 切段。
"""

from __future__ import annotations

from luban.middleware.command_deny import CommandDenyMiddleware
from luban.middleware.context import (
    LubanContextMiddleware,
    LubanContextState,
)
from luban.middleware.learning_nudge import (
    LearningNudgeMiddleware,
    LearningNudgeState,
)
from luban.middleware.loop_guard import (
    LoopCircuitBreakerError,
    LoopGuardMiddleware,
    LoopGuardState,
    LoopIterationLimitError,
    loop_guard_turn_scope,
)
from luban.middleware.memory import (
    LubanMemoryMiddleware,
    LubanMemoryState,
)
from luban.middleware.session_archive import (
    SessionArchiveMiddleware,
    SessionArchiveState,
)
from luban.middleware.skills import LubanSkillsMiddleware

__all__ = [
    "CommandDenyMiddleware",
    "LearningNudgeMiddleware",
    "LearningNudgeState",
    "LoopCircuitBreakerError",
    "LoopGuardMiddleware",
    "LoopGuardState",
    "LoopIterationLimitError",
    "LubanContextMiddleware",
    "LubanContextState",
    "LubanMemoryMiddleware",
    "LubanMemoryState",
    "LubanSkillsMiddleware",
    "SessionArchiveMiddleware",
    "SessionArchiveState",
    "loop_guard_turn_scope",
]
