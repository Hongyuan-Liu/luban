"""Luban 智能体装配包的公共导出入口。

本模块统一聚合智能体核心装配能力，包括内置技能目录常量、虚拟文件系统后端构造、
聊天模型工厂、默认及通用子代理构造以及顶层 Agent 工厂入口，方便运行时与测试层按包名导入。
"""

from __future__ import annotations

from luban.agent.backend import BUILTIN_SKILLS_DIR, build_luban_backend
from luban.agent.factory import LubanAgentBundle, build_luban_agent
from luban.agent.models import ModelFactory, create_chat_model
from luban.agent.subagents import (
    build_default_subagents,
    build_general_purpose_subagent,
)

__all__ = [
    "BUILTIN_SKILLS_DIR",
    "LubanAgentBundle",
    "ModelFactory",
    "build_default_subagents",
    "build_general_purpose_subagent",
    "build_luban_agent",
    "build_luban_backend",
    "create_chat_model",
]
