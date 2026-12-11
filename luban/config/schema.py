"""Luban 配置项的 Pydantic v2 数据结构定义模块。

本模块声明保存在 `config.yaml` 中的全部配置模型与默认值，涵盖主备模型参数、上下文压缩
阈值、长期记忆字数预算、技能目录与安全扫描、命令审批策略、工具集开关、Web 工作台监听、
外部 MCP 服务连接以及主循环执行上限，确保配置文件在加载和修改阶段都能完成严格类型校验。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ModelConfig(BaseModel):
    """聊天模型选择、备用降级链与生成参数配置。

    Attributes:
        primary: 主模型规格字符串，格式为 `"协议:模型ID"`（默认 `"openai:gpt-4o"`）。
        fallbacks: 备用模型规格列表，主模型不可用时按顺序降级尝试。
        base_url: 可选的自定义 API 基础地址，覆盖官方默认端点。
        api_key_env: 存放该模型 API Key 的 `.env` 环境变量名，不存明文密钥。
        temperature: 可选的采样温度参数。
        max_tokens: 可选的单次回复最大输出 Token 数。
        reasoning_effort: 可选的推理强度等级参数（供支持推理调节的模型使用）。
    """

    primary: str = "openai:gpt-4o"
    fallbacks: list[str] = Field(default_factory=list)
    base_url: str | None = None
    api_key_env: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    reasoning_effort: str | None = None


class ContextConfig(BaseModel):
    """工作区上下文文件读取与对话自动压缩阈值配置。

    Attributes:
        max_file_chars: 单个上下文文件允许注入的最大字符数，默认 `20000`。
        auto_compact_threshold: 触发自动对话历史压缩的上下文窗口占用比例阈值，默认 `0.5`。
    """

    max_file_chars: int = 20000
    auto_compact_threshold: float = 0.5


class MemoryConfig(BaseModel):
    """长期记忆文件（`MEMORY.md` / `USER.md`）字数上限与自学习提醒配置。

    Attributes:
        memory_char_limit: `MEMORY.md` 允许保存的最大字符预算，默认 `2200`。
        user_char_limit: `USER.md` 允许保存的最大字符预算，默认 `1375`。
        enabled: 是否启用长期记忆注入与工具，默认 `True`。
        learning_nudge_enabled: 是否在满足条件时提醒智能体沉淀复用经验，默认 `True`。
        learning_nudge_interval_turns: 两次自学习提醒之间至少间隔的对话轮次，默认 `3`（最小 `1`）。
        learning_nudge_min_tool_calls: 触发自学习提醒前本轮所需的最少工具调用次数，默认 `5`（最小 `0`）。
    """

    memory_char_limit: int = 2200
    user_char_limit: int = 1375
    enabled: bool = True
    learning_nudge_enabled: bool = True
    learning_nudge_interval_turns: int = Field(default=3, ge=1)
    learning_nudge_min_tool_calls: int = Field(default=5, ge=0)


class SkillsConfig(BaseModel):
    """技能目录发现、禁用名单与自建技能安全检查配置。

    Attributes:
        extra_dirs: 额外挂载的外部技能目录路径列表。
        disabled: 需要屏蔽的技能名称列表，主代理与通用子代理同步生效。
        guard_agent_created: 是否对智能体自动创建或修改的技能启用安全扫描拦截，默认 `True`。
    """

    extra_dirs: list[str] = Field(default_factory=list)
    disabled: list[str] = Field(default_factory=list)
    guard_agent_created: bool = True


class SecurityConfig(BaseModel):
    """危险命令审批模式与放行规则配置。

    Attributes:
        approval_mode: 命令审批模式，支持 `"prompt"`（人工确认）、`"auto_allow"`（自动放行）
            和 `"deny_dangerous"`（非交互拒绝高危命令），默认 `"prompt"`。
        allowed_command_patterns: 额外允许免审批放行的命令匹配规则列表。
        yolo_mode: 是否开启跳过人工确认的高信任模式，默认 `False`。
    """

    approval_mode: Literal["prompt", "auto_allow", "deny_dangerous"] = "prompt"
    allowed_command_patterns: list[str] = Field(default_factory=list)
    yolo_mode: bool = False


class ToolsetsConfig(BaseModel):
    """主代理启用的领域工具集与子代理委派总开关配置。

    Attributes:
        enabled: 启用的领域工具分组名称列表，默认包含 `["learning"]`。
        subagents_enabled: 是否启用子代理委派能力（`task` 工具），默认 `True`。
    """

    enabled: list[str] = Field(default_factory=lambda: ["learning"])
    subagents_enabled: bool = True


class GatewayConfig(BaseModel):
    """本地轻量级 Web 工作台服务监听与鉴权配置。

    Attributes:
        host: Web 服务绑定的监听地址，默认 `"127.0.0.1"`。
        port: Web 服务监听端口号，默认 `8765`。
        bearer_token_env: 保存 Web 工作台 Bearer 访问令牌的环境变量名，默认 `"LUBAN_WEB_TOKEN"`。
    """

    host: str = "127.0.0.1"
    port: int = 8765
    bearer_token_env: str = "LUBAN_WEB_TOKEN"


class MCPServerConfig(BaseModel):
    """单个外部 MCP（Model Context Protocol）服务器的连接配置。

    Attributes:
        transport: 传输协议类型，支持 `"stdio"`、`"streamable_http"` 或 `"sse"`，默认 `"stdio"`。
        command: `stdio` 模式下启动子进程的可执行命令。
        args: `stdio` 模式下传递给子进程的命令行参数列表。
        env: `stdio` 模式下附加给子进程的环境变量字典。
        url: `streamable_http` 或 `sse` 模式下的远程服务地址。
        headers: HTTP 类传输模式下附加的请求头字典。
        enabled: 是否启用该 MCP 服务器，默认 `True`。
    """

    transport: Literal["stdio", "streamable_http", "sse"] = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class LoopConfig(BaseModel):
    """智能体单轮执行边界与连续失败熔断阈值配置。

    Attributes:
        max_iterations: 单轮对话允许的最大图迭代步数，默认 `50`。
        max_turn_seconds: 单轮对话允许的最长执行秒数，默认 `1800`。
        max_consecutive_tool_failures: 触发循环护栏熔断的连续工具失败次数阈值，默认 `3`。
    """

    max_iterations: int = 50
    max_turn_seconds: int = 1800
    max_consecutive_tool_failures: int = 3


class LubanConfig(BaseModel):
    """持久化在 `config.yaml` 中的 Luban 顶层配置模型。

    Attributes:
        model: 模型选择与生成参数配置（`ModelConfig`）。
        context: 上下文长度与自动压缩配置（`ContextConfig`）。
        memory: 长期记忆预算与自学习提醒配置（`MemoryConfig`）。
        skills: 技能扩展目录与安全检查配置（`SkillsConfig`）。
        security: 危险命令审批策略配置（`SecurityConfig`）。
        toolsets: 工具集白名单与子代理开关配置（`ToolsetsConfig`）。
        gateway: 本地 Web 工作台监听配置（`GatewayConfig`）。
        mcp_servers: 按名称索引的外部 MCP 服务器配置映射。
        loop: 迭代步数、超时与工具失败熔断配置（`LoopConfig`）。
        shell_timeout: 单条 Shell 命令执行的默认超时秒数，默认 `120`。
    """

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
