"""Tools extension layer: registry, built-in domain tools, and MCP loader."""

from deepagents_hermes.tools.cron_tool import CronStoreProtocol, create_cron_tool
from deepagents_hermes.tools.mcp_loader import MCPLoader, build_mcp_connections
from deepagents_hermes.tools.memory_tool import create_memory_tool
from deepagents_hermes.tools.registry import (
    TOOLSETS,
    ToolContext,
    ToolsetRegistry,
    ToolSpec,
    build_default_registry,
)
from deepagents_hermes.tools.session_search_tool import create_session_search_tool
from deepagents_hermes.tools.skill_manage_tool import create_skill_manage_tool
from deepagents_hermes.tools.todo_tool import create_todo_tool
from deepagents_hermes.tools.web_tools import create_web_fetch_tool, validate_public_http_url

__all__ = [
    "TOOLSETS",
    "CronStoreProtocol",
    "MCPLoader",
    "ToolContext",
    "ToolSpec",
    "ToolsetRegistry",
    "build_default_registry",
    "build_mcp_connections",
    "create_cron_tool",
    "create_memory_tool",
    "create_session_search_tool",
    "create_skill_manage_tool",
    "create_todo_tool",
    "create_web_fetch_tool",
    "validate_public_http_url",
]
