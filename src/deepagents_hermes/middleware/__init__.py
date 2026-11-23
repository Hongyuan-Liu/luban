"""Custom DeepAgents middleware stack for DeepAgents-Hermes."""

from __future__ import annotations

from deepagents_hermes.middleware.command_deny import CommandDenyMiddleware
from deepagents_hermes.middleware.context import (
    BUILTIN_PERSONALITIES,
    HermesContextMiddleware,
    HermesContextState,
)
from deepagents_hermes.middleware.learning_nudge import (
    LearningNudgeMiddleware,
    LearningNudgeState,
)
from deepagents_hermes.middleware.memory import (
    HermesMemoryMiddleware,
    HermesMemoryState,
)
from deepagents_hermes.middleware.session_archive import (
    SessionArchiveMiddleware,
    SessionArchiveState,
)
from deepagents_hermes.middleware.skills import HermesSkillsMiddleware

__all__ = [
    "BUILTIN_PERSONALITIES",
    "CommandDenyMiddleware",
    "HermesContextMiddleware",
    "HermesContextState",
    "HermesMemoryMiddleware",
    "HermesMemoryState",
    "HermesSkillsMiddleware",
    "LearningNudgeMiddleware",
    "LearningNudgeState",
    "SessionArchiveMiddleware",
    "SessionArchiveState",
]
