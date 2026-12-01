"""Custom DeepAgents middleware stack for DeepAgents-Hermes."""

from __future__ import annotations

from luban.middleware.command_deny import CommandDenyMiddleware
from luban.middleware.context import (
    HermesContextMiddleware,
    HermesContextState,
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
    HermesMemoryMiddleware,
    HermesMemoryState,
)
from luban.middleware.session_archive import (
    SessionArchiveMiddleware,
    SessionArchiveState,
)
from luban.middleware.skills import HermesSkillsMiddleware

__all__ = [
    "CommandDenyMiddleware",
    "HermesContextMiddleware",
    "HermesContextState",
    "HermesMemoryMiddleware",
    "HermesMemoryState",
    "HermesSkillsMiddleware",
    "LearningNudgeMiddleware",
    "LearningNudgeState",
    "LoopCircuitBreakerError",
    "LoopGuardMiddleware",
    "LoopGuardState",
    "LoopIterationLimitError",
    "SessionArchiveMiddleware",
    "SessionArchiveState",
    "loop_guard_turn_scope",
]
