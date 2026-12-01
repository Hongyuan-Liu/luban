"""Pydantic v2 configuration schema for DeepAgents-Hermes."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ModelConfig(BaseModel):
    """LLM selection, fallback chain, and generation parameters."""

    primary: str = "openai:gpt-4o"
    fallbacks: list[str] = Field(default_factory=list)
    base_url: str | None = None
    api_key_env: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    reasoning_effort: str | None = None


class ContextConfig(BaseModel):
    """Context discovery and compaction thresholds."""

    max_file_chars: int = 20000
    auto_compact_threshold: float = 0.5


class MemoryConfig(BaseModel):
    """Curated MEMORY.md / USER.md character budgets and learning nudge settings."""

    memory_char_limit: int = 2200
    user_char_limit: int = 1375
    enabled: bool = True
    learning_nudge_enabled: bool = True
    learning_nudge_interval_turns: int = Field(default=3, ge=1)
    learning_nudge_min_tool_calls: int = Field(default=5, ge=0)


class SkillsConfig(BaseModel):
    """Skill discovery and security scanning configuration."""

    extra_dirs: list[str] = Field(default_factory=list)
    disabled: list[str] = Field(default_factory=list)
    guard_agent_created: bool = True


class SecurityConfig(BaseModel):
    """Dangerous command approval policy configuration."""

    approval_mode: Literal["prompt", "auto_allow", "deny_dangerous"] = "prompt"
    allowed_command_patterns: list[str] = Field(default_factory=list)
    yolo_mode: bool = False


class ToolsetsConfig(BaseModel):
    """Enabled toolsets and subagent delegation toggle for the main agent."""

    enabled: list[str] = Field(default_factory=lambda: ["learning"])
    subagents_enabled: bool = True


class GatewayConfig(BaseModel):
    """Lightweight local Web Workbench server configuration."""

    host: str = "127.0.0.1"
    port: int = 8765
    bearer_token_env: str = "LUBAN_WEB_TOKEN"


class MCPServerConfig(BaseModel):
    """External MCP server connection definition."""

    transport: Literal["stdio", "streamable_http", "sse"] = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class LoopConfig(BaseModel):
    """Execution bounds and tool failure circuit-breaker thresholds."""

    max_iterations: int = 30
    max_turn_seconds: int = 300
    max_consecutive_tool_failures: int = 3


class HermesConfig(BaseModel):
    """Top-level behavioral configuration persisted in `config.yaml`."""

    model: ModelConfig = Field(default_factory=ModelConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    toolsets: ToolsetsConfig = Field(default_factory=ToolsetsConfig)
    gateway: GatewayConfig = Field(default_factory=GatewayConfig)
    mcp_servers: dict[str, MCPServerConfig] = Field(default_factory=dict)
    loop: LoopConfig = Field(default_factory=LoopConfig)
    shell_timeout: int = 120
