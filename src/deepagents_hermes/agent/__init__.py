"""Agent assembly package for DeepAgents-Hermes."""

from __future__ import annotations

from deepagents_hermes.agent.backend import BUILTIN_SKILLS_DIR, build_hermes_backend
from deepagents_hermes.agent.factory import HermesAgentBundle, build_hermes_agent
from deepagents_hermes.agent.models import ModelFactory, create_chat_model
from deepagents_hermes.agent.subagents import (
    build_default_subagents,
    build_general_purpose_subagent,
)

__all__ = [
    "BUILTIN_SKILLS_DIR",
    "HermesAgentBundle",
    "ModelFactory",
    "build_default_subagents",
    "build_general_purpose_subagent",
    "build_hermes_agent",
    "build_hermes_backend",
    "create_chat_model",
]
