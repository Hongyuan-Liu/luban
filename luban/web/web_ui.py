"""Luban 零构建 Web 工作台前端页面挂载与后端管理接口模块。

背景与核心设计：
    Luban Web 工作台采用纯原生静态资源（`luban/web/static/` 下的 HTML/CSS/JS）配合 FastAPI
    接口运行，无需前端构建工具链即可随 Python 包直接启动。本模块负责向主 FastAPI 应用挂载：
    1. 静态前端入口与资源：`GET /` 与 `GET /static/{asset_name}`（带目录穿越防护与 `no-cache`）；
    2. 拆分出去的子域路由：工作区管理（`build_workspaces_router`）与归档会话检索
       （`build_sessions_router`）；
    3. 运行时状态与行为配置：`/v1/status`、`/v1/security`、`/v1/config`、`/v1/workspace/files`；
    4. 模型与服务商热切换：`/v1/model` 与 `/v1/providers/*`，支持把密钥写入 `.env`、更新
       `config.yaml` 并热重载运行中的 `AgentSessionRuntime`（失败时回滚临时环境变量）；
    5. MCP 服务、长期记忆与技能管理：`/v1/mcp/*`（展示时对敏感 env/headers 脱敏为 `***`，
       更新时自动回填未改动占位符）、`/v1/memory` 与 `/v1/skills/*`。
"""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from luban.config import (
    MCPServerConfig,
    ModelConfig,
    load_config,
    load_env_secrets,
    save_config,
    set_env_secret,
)
from luban.config.providers import (
    ProviderProtocol,
    ProviderStore,
    fetch_remote_models,
    split_model_spec,
)
from luban.memory import ENTRY_DELIMITER
from luban.runtime import AgentSessionRuntime
from luban.runtime.input_expander import list_workspace_paths
from luban.skills import (
    DEFAULT_SKILLS_DIR,
    SkillManager,
    discover_all_skills,
    read_skill_across_dirs,
)
from luban.storage import SessionArchive
from luban.tools.mcp_loader import MCPLoader, build_mcp_connections
from luban.web.routes import build_sessions_router, build_workspaces_router

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_MCP_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
_STATIC_MIME: dict[str, str] = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


class MemoryAddRequest(BaseModel):
    """`POST /v1/memory` 新增记忆条目接口的请求体模型。

    Attributes:
        target: 写入目标记忆文件，取 `"memory"`（通用记忆）或 `"user"`（用户偏好）。
        content: 要追加的记忆条目正文，不能为空。
    """

    target: Literal["memory", "user"]
    content: str = Field(min_length=1)


class SecurityModeUpdateRequest(BaseModel):
    """`PUT /v1/security` 切换命令审批模式接口的请求体模型。

    Attributes:
        approval_mode: 目标审批模式，支持 `"deny_dangerous"`（高危拦截）或 `"auto_allow"`（全部放行）。
    """

    approval_mode: Literal["deny_dangerous", "auto_allow"]


class MemorySettingsUpdate(BaseModel):
    """`config.yaml` 中 `memory` 配置段的局部更新模型。

    Attributes:
        enabled: 是否启用长期记忆注入。
        memory_char_limit: `MEMORY.md` 字符上限，范围 200 到 50,000。
        user_char_limit: `USER.md` 字符上限，范围 200 到 50,000。
        learning_nudge_enabled: 是否启用学习沉淀提醒。
        learning_nudge_interval_turns: 触发学习提醒的间隔轮数，范围 1 到 50。
        learning_nudge_min_tool_calls: 触发学习提醒所需的最小工具调用次数，范围 0 到 100。
    """

    enabled: bool | None = None
    memory_char_limit: int | None = Field(default=None, ge=200, le=50_000)
    user_char_limit: int | None = Field(default=None, ge=200, le=50_000)
    learning_nudge_enabled: bool | None = None
    learning_nudge_interval_turns: int | None = Field(default=None, ge=1, le=50)
    learning_nudge_min_tool_calls: int | None = Field(default=None, ge=0, le=100)


class ContextSettingsUpdate(BaseModel):
    """`config.yaml` 中 `context` 配置段的局部更新模型。

    Attributes:
        max_file_chars: 单次展开或读取文件允许的最大字符数，范围 1,000 到 200,000。
        auto_compact_threshold: 触发自动上下文压缩的窗口占用比例阈值，范围 0.2 到 0.95。
    """

    max_file_chars: int | None = Field(default=None, ge=1000, le=200_000)
    auto_compact_threshold: float | None = Field(default=None, ge=0.2, le=0.95)


class SkillsSettingsUpdate(BaseModel):
    """`config.yaml` 中 `skills` 配置段的局部更新模型。

    Attributes:
        guard_agent_created: 是否对 Agent 自动创建的技能启用安全审查防护。
    """

    guard_agent_created: bool | None = None


class SecuritySettingsUpdate(BaseModel):
    """`config.yaml` 中 `security` 配置段的局部更新模型。

    Attributes:
        approval_mode: 可选的命令审批策略更新值（`"deny_dangerous"` 或 `"auto_allow"`）。
    """

    approval_mode: Literal["deny_dangerous", "auto_allow"] | None = None


class ToolsetsSettingsUpdate(BaseModel):
    """`config.yaml` 中 `toolsets` 配置段的局部更新模型。

    Attributes:
        subagents_enabled: 是否启用子代理委派工具集。
    """

    subagents_enabled: bool | None = None


class LoopSettingsUpdate(BaseModel):
    """`config.yaml` 中 `loop` 循环护栏配置段的局部更新模型。

    Attributes:
        max_iterations: 单轮允许的最大推理迭代步数，范围 1 到 200。
        max_turn_seconds: 单轮最大允许执行秒数（0 表示不限制），范围 0 到 7200。
        max_consecutive_tool_failures: 连续工具调用失败的熔断阈值，范围 1 到 20。
    """

    max_iterations: int | None = Field(default=None, ge=1, le=200)
    max_turn_seconds: int | None = Field(default=None, ge=0, le=7200)
    max_consecutive_tool_failures: int | None = Field(default=None, ge=1, le=20)


class ConfigUpdateRequest(BaseModel):
    """`PUT /v1/config` 接口的请求体模型，用于局部修改非敏感行为配置。

    Attributes:
        memory: 长期记忆配置段更新项。
        context: 上下文管理配置段更新项。
        skills: 技能配置段更新项。
        security: 安全策略配置段更新项。
        toolsets: 工具集配置段更新项。
        loop: 循环护栏配置段更新项。
        shell_timeout: Shell 命令执行超时秒数，范围 5 到 1800。
    """

    memory: MemorySettingsUpdate | None = None
    context: ContextSettingsUpdate | None = None
    skills: SkillsSettingsUpdate | None = None
    security: SecuritySettingsUpdate | None = None
    toolsets: ToolsetsSettingsUpdate | None = None
    loop: LoopSettingsUpdate | None = None
    shell_timeout: int | None = Field(default=None, ge=5, le=1800)


class MCPServerUpsertRequest(BaseModel):
    """`PUT /v1/mcp/{name}` 保存配置及 `POST /v1/mcp/{name}/test` 临时覆盖参数的请求体模型。

    Attributes:
        transport: MCP 传输方式，支持 `"stdio"`、`"streamable_http"` 或 `"sse"`。
        command: `stdio` 模式下的启动可执行命令。
        args: `stdio` 模式下的命令行参数列表。
        env: `stdio` 模式下的环境变量字典（值为 `***` 时自动保留已保存原值）。
        url: `streamable_http` 或 `sse` 模式下的远程服务地址。
        headers: HTTP 传输模式下的请求头字典（值为 `***` 时自动保留已保存原值）。
        enabled: 是否启用该 MCP 服务，默认 `True`。
    """

    transport: Literal["stdio", "streamable_http", "sse"] = "stdio"
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class MemoryReplaceRequest(BaseModel):
    """`PUT /v1/memory` 替换记忆条目接口的请求体模型。

    Attributes:
        target: 目标记忆文件，取 `"memory"` 或 `"user"`。
        old_text: 用于定位原条目的旧文本片段，不能为空。
        content: 替换后的新条目内容，不能为空。
    """

    target: Literal["memory", "user"]
    old_text: str = Field(min_length=1)
    content: str = Field(min_length=1)


class MemoryDeleteRequest(BaseModel):
    """`DELETE /v1/memory` 删除记忆条目接口的请求体模型。

    Attributes:
        target: 目标记忆文件，取 `"memory"` 或 `"user"`。
        old_text: 用于定位待删除条目的文本片段，不能为空。
    """

    target: Literal["memory", "user"]
    old_text: str = Field(min_length=1)


class SkillCreateRequest(BaseModel):
    """`POST /v1/skills` 创建用户技能接口的请求体模型。

    Attributes:
        name: 技能名称，长度 1 到 64 个字符。
        content: `SKILL.md` 的完整 Markdown 内容，不能为空。
    """

    name: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1)


class SkillEditRequest(BaseModel):
    """`PUT /v1/skills/{name}` 编辑或覆写技能接口的请求体模型。

    Attributes:
        content: 更新后的 `SKILL.md` 完整内容，不能为空。
    """

    content: str = Field(min_length=1)


class ModelUpdateRequest(BaseModel):
    """`PUT /v1/model` 直接更新主模型配置接口的请求体模型。

    Attributes:
        primary: 主模型标识（格式如 `openai:gpt-4o`），不能为空。
        fallbacks: 备用降级模型标识列表。
        base_url: 可选的自定义 API 基础地址。
        api_key_env: 存放 API Key 的环境变量名（如 `OPENAI_API_KEY`）。
        api_key_value: 可选的只写明文 API Key；传入时会写入 `.env` 并注入当前进程环境。
        temperature: 可选采样温度，范围 0.0 到 2.0。
        max_tokens: 可选单次响应最大输出 Token 数，至少为 1。
        reasoning_effort: 可选推理强度参数（如 `low`/`medium`/`high`）。
    """

    primary: str = Field(min_length=1)
    fallbacks: list[str] = Field(default_factory=list)
    base_url: str | None = None
    api_key_env: str | None = None
    api_key_value: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    reasoning_effort: str | None = None


class ProviderCreateRequest(BaseModel):
    """`POST /v1/providers` 新建自定义模型服务商接口的请求体模型。

    Attributes:
        name: 服务商显示名称，不能为空。
        protocol: 接口协议类型，默认 `"openai"`。
        base_url: 服务商 API 基础地址。
        api_key: 可选的初始 API Key，传入时会同步写入 `.env` 与当前进程环境变量。
        models: 预置在该服务商下的模型 ID 列表。
    """

    name: str = Field(min_length=1)
    protocol: ProviderProtocol = "openai"
    base_url: str = ""
    api_key: str | None = None
    models: list[str] = Field(default_factory=list)


class ProviderUpdateRequest(BaseModel):
    """`PUT /v1/providers/{provider_id}` 更新服务商配置接口的请求体模型。

    Attributes:
        name: 新的服务商显示名称（省略则保持不变）。
        protocol: 新的接口协议类型（省略则保持不变）。
        base_url: 新的 API 基础地址（省略则保持不变）。
        api_key: 可选的新 API Key（传入非空值时覆盖 `.env` 中对应环境变量）。
        models: 新的模型 ID 列表（省略则保持不变）。
    """

    name: str | None = None
    protocol: ProviderProtocol | None = None
    base_url: str | None = None
    api_key: str | None = None
    models: list[str] | None = None


class ProviderFetchModelsRequest(BaseModel):
    """`POST /v1/providers/{provider_id}/fetch-models` 拉取远程模型列表的可选临时覆盖参数。

    Attributes:
        base_url: 临时测试使用的 API 基础地址，省略时使用已保存地址。
        api_key: 临时测试使用的 API Key，省略时按安全规则决定是否复用已保存密钥。
        protocol: 临时测试使用的接口协议，省略时使用已保存协议。
    """

    base_url: str | None = None
    api_key: str | None = None
    protocol: ProviderProtocol | None = None


class ProviderActivateRequest(BaseModel):
    """`POST /v1/providers/{provider_id}/activate` 激活指定服务商模型的请求体模型。

    Attributes:
        model_id: 要激活的模型 ID（不含协议前缀），不能为空。
        fallbacks: 可选备用模型列表。
        temperature: 可选采样温度，范围 0.0 到 2.0。
        max_tokens: 可选单次最大输出 Token 数，至少为 1。
        reasoning_effort: 可选推理强度参数。
    """

    model_id: str = Field(min_length=1)
    fallbacks: list[str] = Field(default_factory=list)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    reasoning_effort: str | None = None


def _read_memory_file(path: Path) -> list[str]:
    """读取单个记忆文件并按 `ENTRY_DELIMITER` 拆分为非空条目列表。

    Args:
        path: `MEMORY.md` 或 `USER.md` 文件路径。

    Returns:
        list[str]: 去除首尾空白后的记忆条目列表；文件不存在、读取失败或为空时返回空列表。
    """
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    if not raw.strip():
        return []
    return [entry.strip() for entry in raw.split(ENTRY_DELIMITER) if entry.strip()]


def _serialized_len(entries: list[str]) -> int:
    """计算记忆条目列表按 `ENTRY_DELIMITER` 拼接后的序列化字符长度。

    Args:
        entries: 记忆条目字符串列表。

    Returns:
        int: 拼接后的总字符数；列表为空时返回 0。
    """
    if not entries:
        return 0
    return len(ENTRY_DELIMITER.join(entries))


def _apply_and_persist_model(
    runtime: AgentSessionRuntime,
    model_cfg: ModelConfig,
    *,
    env_var: str | None = None,
    raw_secret: str | None = None,
) -> ModelConfig:
    """用 `model_cfg` 热更新 `runtime` 的活动模型，并将密钥与配置持久化到 `.env` 与 `config.yaml`。

    功能描述：
        1. 若同时传入 `raw_secret` 与 `env_var`，先暂存旧值并把新密钥写入 `os.environ`，以便
           模型构造阶段立即读取；
        2. 调用 `runtime.update_model_config(model_cfg)` 执行热切换；若失败，立即把 `os.environ`
           恢复到切换前状态并返回 HTTP 400；
        3. 热切换成功后把密钥写入 `.env` 并保存最新 `model` 段到 `config.yaml`，写入失败时返回
           HTTP 500。

    Args:
        runtime: 需要热更新模型的运行时实例。
        model_cfg: 目标 `ModelConfig` 配置对象。
        env_var: 可选的 API Key 环境变量名。
        raw_secret: 可选的新明文 API Key。

    Returns:
        ModelConfig: 运行时实际生效后的 `ModelConfig` 对象。

    Raises:
        HTTPException: 热切换失败抛出 400；已生效但配置文件持久化失败抛出 500。
    """
    prev_env_val: str | None = None
    env_existed = False
    if raw_secret and env_var:
        env_existed = env_var in os.environ
        prev_env_val = os.environ.get(env_var)
        os.environ[env_var] = raw_secret

    try:
        applied = runtime.update_model_config(model_cfg)
    except Exception as exc:
        if raw_secret and env_var:
            if env_existed and prev_env_val is not None:
                os.environ[env_var] = prev_env_val
            else:
                os.environ.pop(env_var, None)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"模型热切换失败：{exc}",
        ) from exc

    try:
        paths = runtime.paths
        if raw_secret and env_var:
            set_env_secret(paths, env_var, raw_secret)
        persisted = load_config(paths).model_copy(update={"model": applied})
        save_config(paths, persisted)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"模型已热生效，但写入配置文件失败：{exc}",
        ) from exc

    return applied


def _memory_payload(runtime: AgentSessionRuntime) -> dict[str, Any]:
    """汇总当前长期记忆与用户偏好文件的条目、字符统计、上限与文件路径。

    Args:
        runtime: 提供配置与路径信息的运行时实例。

    Returns:
        dict[str, Any]: 包含 `enabled`、`memory` 与 `user` 三个字段的响应字典。
    """
    paths = runtime.paths
    mem_cfg = runtime.config.memory
    memory_entries = _read_memory_file(paths.memory_file)
    user_entries = _read_memory_file(paths.user_file)
    return {
        "enabled": mem_cfg.enabled,
        "memory": {
            "entries": memory_entries,
            "char_count": _serialized_len(memory_entries),
            "char_limit": mem_cfg.memory_char_limit,
            "path": str(paths.memory_file),
        },
        "user": {
            "entries": user_entries,
            "char_count": _serialized_len(user_entries),
            "char_limit": mem_cfg.user_char_limit,
            "path": str(paths.user_file),
        },
    }


_MCP_SECRET_KEY_RE = re.compile(r"(key|token|secret|password|auth|credential)", re.IGNORECASE)
_REDACTED_PLACEHOLDER = "***"


def _redact_mcp_mapping(mapping: dict[str, str]) -> dict[str, str]:
    """对 MCP 环境变量或请求头字典中疑似敏感键的非空值替换为 `***` 占位符。

    Args:
        mapping: 原始键值对字典。

    Returns:
        dict[str, str]: 脱敏后的新字典（键名匹配 `key/token/secret/password/auth/credential`
        且值非空时替换为 `***`）。
    """
    return {
        k: (_REDACTED_PLACEHOLDER if _MCP_SECRET_KEY_RE.search(k) and v else v)
        for k, v in mapping.items()
    }


def _restore_redacted_mapping(
    submitted: dict[str, str], existing: dict[str, str] | None
) -> dict[str, str]:
    """将前端提交字典中未改动的 `***` 脱敏占位符还原为已有配置中的真实值。

    Args:
        submitted: 前端表单提交的键值对字典。
        existing: 当前已保存配置中的对应字典；新增服务时为 `None`。

    Returns:
        dict[str, str]: 已还原既有敏感值的完整键值对字典。
    """
    prev = existing or {}
    out: dict[str, str] = {}
    for k, v in submitted.items():
        if v == _REDACTED_PLACEHOLDER and k in prev:
            out[k] = prev[k]
        else:
            out[k] = v
    return out


def _mcp_payload(runtime: AgentSessionRuntime) -> dict[str, Any]:
    """构建 `/v1/mcp` 系列接口返回的脱敏 MCP 服务列表与已加载工具名称。

    Args:
        runtime: 提供当前 `mcp_servers` 配置与已加载 `extra_tools` 的运行时实例。

    Returns:
        dict[str, Any]: 包含 `mcp_toolset_enabled`、`servers`（按名称排序且敏感字段已脱敏）
        与 `loaded_tools` 的响应字典。
    """
    cfg = runtime.config
    servers = []
    for name, srv in sorted(cfg.mcp_servers.items()):
        dumped = srv.model_dump(mode="json")
        dumped["env"] = _redact_mcp_mapping(dumped.get("env") or {})
        dumped["headers"] = _redact_mcp_mapping(dumped.get("headers") or {})
        servers.append({"name": name, **dumped})
    loaded_tools = [getattr(t, "name", str(t)) for t in runtime.extra_tools]
    enabled_set = set(cfg.toolsets.enabled)
    return {
        "mcp_toolset_enabled": ("mcp" in enabled_set or "full" in enabled_set),
        "servers": servers,
        "loaded_tools": loaded_tools,
    }


def _build_mcp_server_config(
    name: str,
    req: MCPServerUpsertRequest,
    *,
    existing: MCPServerConfig | None = None,
) -> MCPServerConfig:
    """将前端提交的 MCP 参数清洗、还原脱敏值并校验传输层必填项后构造成 `MCPServerConfig`。

    功能描述：
        即使该服务当前处于禁用状态（`req.enabled=False`），也会临时以 `enabled=True` 调用
        `build_mcp_connections` 校验传输协议必填字段（如 `stdio` 必须有 `command`，HTTP/SSE
        必须有 `url`），避免保存无效配置。

    Args:
        name: 已清洗的 MCP 服务名称。
        req: 前端提交的 MCP 配置请求体。
        existing: 同名既有服务配置，用于还原未修改的 `***` 敏感值占位符。

    Returns:
        MCPServerConfig: 通过校验的 MCP 服务配置对象。

    Raises:
        ValueError: 缺少对应传输方式必填字段或格式非法时由 `build_mcp_connections` 抛出。
    """
    cleaned_cmd = req.command.strip() if req.command else None
    cleaned_url = req.url.strip() if req.url else None
    raw_env = {k.strip(): v for k, v in req.env.items() if k.strip()}
    raw_headers = {k.strip(): v for k, v in req.headers.items() if k.strip()}
    srv = MCPServerConfig(
        transport=req.transport,
        command=cleaned_cmd,
        args=[a.strip() for a in req.args if a.strip()],
        env=_restore_redacted_mapping(raw_env, existing.env if existing else None),
        url=cleaned_url,
        headers=_restore_redacted_mapping(raw_headers, existing.headers if existing else None),
        enabled=req.enabled,
    )
    build_mcp_connections({name: srv.model_copy(update={"enabled": True})})
    return srv


def _config_payload(runtime: AgentSessionRuntime) -> dict[str, Any]:
    """序列化运行时当前的非敏感行为配置（记忆、上下文、技能、安全、工具集、循环护栏与超时）。

    Args:
        runtime: 当前活跃的 `AgentSessionRuntime` 实例。

    Returns:
        dict[str, Any]: 供 `/v1/config` 接口返回的只读配置摘要字典。
    """
    cfg = runtime.config
    return {
        "memory": cfg.memory.model_dump(mode="json"),
        "context": cfg.context.model_dump(mode="json"),
        "skills": {
            "guard_agent_created": cfg.skills.guard_agent_created,
            "extra_dirs": list(cfg.skills.extra_dirs),
            "disabled": list(cfg.skills.disabled),
        },
        "security": {
            "approval_mode": runtime.bundle.approval_policy.approval_mode,
        },
        "toolsets": {
            "enabled": list(cfg.toolsets.enabled),
            "subagents_enabled": cfg.toolsets.subagents_enabled,
        },
        "loop": cfg.loop.model_dump(mode="json"),
        "shell_timeout": cfg.shell_timeout,
        "config_path": str(runtime.paths.config_file),
    }


def _model_payload(runtime: AgentSessionRuntime) -> dict[str, Any]:
    """序列化当前模型配置与密钥就绪状态（仅暴露环境变量名，不回传任何明文 API Key）。

    Args:
        runtime: 当前活跃的 `AgentSessionRuntime` 实例。

    Returns:
        dict[str, Any]: 包含模型参数、`api_key_configured` 布尔标志及 `.env` 已有键名列表的字典。
    """
    paths = runtime.paths
    model_cfg = runtime.config.model
    env_secrets = load_env_secrets(paths)
    env_var = model_cfg.api_key_env
    key_configured = bool(env_var and (os.environ.get(env_var) or env_secrets.get(env_var)))
    return {
        "primary": model_cfg.primary,
        "fallbacks": list(model_cfg.fallbacks),
        "base_url": model_cfg.base_url,
        "api_key_env": env_var,
        "temperature": model_cfg.temperature,
        "max_tokens": model_cfg.max_tokens,
        "reasoning_effort": model_cfg.reasoning_effort,
        "api_key_configured": key_configured,
        "env_key_names": sorted(env_secrets.keys()),
    }


def _providers_payload(runtime: AgentSessionRuntime, store: ProviderStore) -> dict[str, Any]:
    """组装全部模型服务商列表（含密钥就绪与激活标记）以及当前激活模型摘要。

    Args:
        runtime: 当前活跃的 `AgentSessionRuntime` 实例。
        store: 读取 `providers.json` 的 `ProviderStore` 实例。

    Returns:
        dict[str, Any]: 包含 `providers` 列表与 `active` 当前激活服务商/模型信息的字典。
    """
    paths = runtime.paths
    active_model = runtime.config.model
    env_secrets = load_env_secrets(paths)
    entries = store.list_providers(active_model)
    matched = store.match_provider(entries, active_model)
    active_provider_id = matched.id if matched is not None else None
    _, active_model_id = split_model_spec(active_model.primary)

    items: list[dict[str, Any]] = []
    for entry in entries:
        key_configured = bool(
            os.environ.get(entry.api_key_env) or env_secrets.get(entry.api_key_env)
        )
        items.append(
            {
                **entry.model_dump(mode="json"),
                "api_key_configured": key_configured,
                "is_active": entry.id == active_provider_id,
            }
        )
    return {
        "providers": items,
        "active": {
            "provider_id": active_provider_id,
            "model_id": active_model_id,
            **_model_payload(runtime),
        },
    }


def mount_web_ui(
    app: FastAPI,
    runtime: AgentSessionRuntime,
    archive: SessionArchive,
    *,
    verify_auth: Callable[..., Any],
) -> None:
    """向 `app` 挂载单页 Web 工作台前端资源及所有后台管理 HTTP 路由。

    功能描述：
        将静态页面（`/`、`/static/{asset_name}`）、工作区与会话子路由，以及安全策略、
        运行时行为配置、MCP 服务、工作区文件索引、状态巡检、模型与服务商管理、长期记忆
        和技能管理的全部 `/v1/*` 接口注册到主 FastAPI 应用中；所有管理 API 均挂载
        `verify_auth` 鉴权依赖。

    Args:
        app: 由 `create_web_app` 创建的 FastAPI 主应用实例。
        runtime: 提供配置读写、热切换、记忆、技能与工作区访问的会话运行时。
        archive: 用于状态用量统计与历史会话检索的归档仓库实例。
        verify_auth: 注入到各管理接口的 FastAPI 鉴权依赖函数。
    """
    index_path = _STATIC_DIR / "index.html"
    auth_dep = [Depends(verify_auth)]

    def _get_provider_store() -> ProviderStore:
        """基于当前 `runtime.paths.home` 构造 `providers.json` 存储实例。"""
        return ProviderStore(runtime.paths.home / "providers.json")

    app.include_router(build_workspaces_router(runtime, auth_dep=auth_dep))
    app.include_router(build_sessions_router(archive, auth_dep=auth_dep))

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def web_index() -> HTMLResponse:
        """返回 Web 工作台单页应用入口 `index.html`（禁用浏览器缓存）。

        Returns:
            HTMLResponse: 带 `Cache-Control: no-cache` 响应头的首页 HTML。

        Raises:
            HTTPException: 静态目录下缺少 `index.html` 时返回 404。
        """
        if not index_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Web UI asset not found.",
            )
        return HTMLResponse(
            content=index_path.read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/static/{asset_name}", include_in_schema=False)
    async def web_static_asset(asset_name: str) -> FileResponse:
        """安全返回 `luban/web/static/` 目录下的单个静态资源文件。

        功能描述：
            拒绝包含路径分隔符（`/`、`\\`）或 `.` / `..` 的文件名，并在解析绝对路径后
            校验目标文件仍位于 `_STATIC_DIR` 之内，防止路径穿越读取任意本机文件。

        Args:
            asset_name: 请求的静态资源文件名。

        Returns:
            FileResponse: 按扩展名匹配 MIME 类型并附带 `Cache-Control: no-cache` 的文件响应。

        Raises:
            HTTPException: 文件名非法、越出静态目录或文件不存在时返回 404。
        """
        if "/" in asset_name or "\\" in asset_name or asset_name in (".", ".."):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found.")
        asset_path = (_STATIC_DIR / asset_name).resolve()
        if not asset_path.is_relative_to(_STATIC_DIR.resolve()) or not asset_path.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found.")
        media_type = _STATIC_MIME.get(asset_path.suffix.lower(), "application/octet-stream")
        return FileResponse(
            asset_path,
            media_type=media_type,
            headers={"Cache-Control": "no-cache"},
        )

    @app.put("/v1/security", dependencies=auth_dep)
    async def update_security_mode(req: SecurityModeUpdateRequest) -> dict[str, Any]:
        """即时切换当前运行时的 Shell 命令安全审批模式。

        Args:
            req: 指定目标 `approval_mode`（`deny_dangerous` 或 `auto_allow`）的请求体。

        Returns:
            dict[str, Any]: 包含生效后的 `approval_mode` 与中文提示 `message`。
        """
        active_mode = runtime.set_approval_mode(req.approval_mode)
        label = "高危拦截" if active_mode == "deny_dangerous" else "全部放行"
        return {
            "approval_mode": active_mode,
            "message": f"安全策略已切换为：{label}",
        }

    @app.get("/v1/config", dependencies=auth_dep)
    async def get_runtime_config() -> dict[str, Any]:
        """读取当前运行时的全部非敏感行为配置（记忆、上下文、技能、安全、工具集与循环参数）。

        Returns:
            dict[str, Any]: 由 `_config_payload` 生成的配置摘要字典。
        """
        return _config_payload(runtime)

    @app.put("/v1/config", dependencies=auth_dep)
    async def update_runtime_config(req: ConfigUpdateRequest) -> dict[str, Any]:
        """局部更新运行时行为配置，先热生效到 `runtime`，再持久化写回 `config.yaml`。

        功能描述：
            仅对请求体中显式传入的非 `None` 字段生成补丁；若所有分段均无变更则直接返回
            当前配置；当包含 `security.approval_mode` 时会同步更新运行中的审批策略实例。

        Args:
            req: 包含各配置段局部更新字段的 `ConfigUpdateRequest`。

        Returns:
            dict[str, Any]: 包含提示 `message` 与最新完整配置字段的字典。

        Raises:
            HTTPException: 配置热生效失败返回 400；已生效但保存 `config.yaml` 失败返回 500。
        """
        cfg = runtime.config
        updates: dict[str, Any] = {}
        sync_approval = False

        if req.memory is not None:
            mem_patch = req.memory.model_dump(exclude_none=True)
            if mem_patch:
                updates["memory"] = cfg.memory.model_copy(update=mem_patch)
        if req.context is not None:
            ctx_patch = req.context.model_dump(exclude_none=True)
            if ctx_patch:
                updates["context"] = cfg.context.model_copy(update=ctx_patch)
        if req.skills is not None:
            skills_patch = req.skills.model_dump(exclude_none=True)
            if skills_patch:
                updates["skills"] = cfg.skills.model_copy(update=skills_patch)
        if req.security is not None:
            sec_patch = req.security.model_dump(exclude_none=True)
            if sec_patch:
                updates["security"] = cfg.security.model_copy(update=sec_patch)
                sync_approval = "approval_mode" in sec_patch
        if req.toolsets is not None:
            ts_patch = req.toolsets.model_dump(exclude_none=True)
            if ts_patch:
                updates["toolsets"] = cfg.toolsets.model_copy(update=ts_patch)
        if req.loop is not None:
            loop_patch = req.loop.model_dump(exclude_none=True)
            if loop_patch:
                updates["loop"] = cfg.loop.model_copy(update=loop_patch)
        if req.shell_timeout is not None:
            updates["shell_timeout"] = req.shell_timeout

        if not updates:
            return {"message": "配置未变更", **_config_payload(runtime)}

        new_cfg = cfg.model_copy(update=updates)
        try:
            runtime.update_config(new_cfg, sync_approval_mode=sync_approval)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"配置热生效失败：{exc}",
            ) from exc

        try:
            persisted = load_config(runtime.paths).model_copy(update=updates)
            save_config(runtime.paths, persisted)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"配置已热生效，但写入配置文件失败：{exc}",
            ) from exc

        return {"message": "设置已保存并生效", **_config_payload(runtime)}

    async def _apply_mcp_servers(
        new_servers: dict[str, MCPServerConfig],
    ) -> str | None:
        """持久化 `new_servers` 到 `config.yaml`，并尝试热加载 MCP 工具注入 `runtime`。

        功能描述：
            若存在至少一个启用状态的 MCP 服务且 `toolsets.enabled` 中尚未包含 `"mcp"` 或
            `"full"`，自动补入 `"mcp"`；先保存配置到 `config.yaml`，再以 15 秒超时连接
            MCP 服务拉取工具列表。即便远程服务暂时离线导致加载失败，也会保留已保存配置并
            返回告警文本，不影响配置更新流程。

        Args:
            new_servers: 更新后的全部 MCP 服务配置字典（按服务名索引）。

        Returns:
            str | None: 热加载工具失败时返回中文告警信息；全部成功或无启用服务时返回 `None`。
        """
        cfg = runtime.config
        enabled_toolsets = list(cfg.toolsets.enabled)
        has_enabled = any(s.enabled for s in new_servers.values())
        if has_enabled and "mcp" not in enabled_toolsets and "full" not in enabled_toolsets:
            enabled_toolsets.append("mcp")
        new_toolsets = cfg.toolsets.model_copy(update={"enabled": enabled_toolsets})
        new_cfg = cfg.model_copy(update={"mcp_servers": new_servers, "toolsets": new_toolsets})

        persisted = load_config(runtime.paths).model_copy(
            update={"mcp_servers": new_servers, "toolsets": new_toolsets}
        )
        save_config(runtime.paths, persisted)

        warning: str | None = None
        loaded_tools: list[Any] = []
        if has_enabled:
            try:
                async with MCPLoader(new_servers) as loader:
                    loaded_tools = list(await asyncio.wait_for(loader.load_tools(), timeout=15.0))
            except Exception as exc:  # noqa: BLE001
                warning = f"配置已保存，但热加载 MCP 工具失败：{exc}"
        runtime.update_config(new_cfg, extra_tools=loaded_tools)
        return warning

    @app.get("/v1/mcp", dependencies=auth_dep)
    async def list_mcp_servers() -> dict[str, Any]:
        """获取当前所有已配置 MCP 服务（敏感字段已脱敏）及已加载工具列表。

        Returns:
            dict[str, Any]: 由 `_mcp_payload` 构建的 MCP 状态响应字典。
        """
        return _mcp_payload(runtime)

    @app.put("/v1/mcp/{name}", dependencies=auth_dep)
    async def upsert_mcp_server(name: str, req: MCPServerUpsertRequest) -> dict[str, Any]:
        """新增或覆盖指定名称的 MCP 服务配置，并立即持久化且尝试热重载工具。

        Args:
            name: MCP 服务名称（仅允许 1-48 位字母、数字、下划线和短横线，且以字母或数字开头）。
            req: MCP 服务连接参数请求体。

        Returns:
            dict[str, Any]: 包含 `message`、`warning` 及最新 MCP 状态字典。

        Raises:
            HTTPException: 服务名称格式不合法或传输层必填字段校验失败时返回 400。
        """
        cleaned = name.strip()
        if not _MCP_NAME_RE.match(cleaned):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="MCP 服务名称仅支持字母、数字、下划线和短横线（1-48 字符，以字母或数字开头）。",
            )
        existing_srv = runtime.config.mcp_servers.get(cleaned)
        try:
            srv_cfg = _build_mcp_server_config(cleaned, req, existing=existing_srv)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        new_servers = {**runtime.config.mcp_servers, cleaned: srv_cfg}
        warning = await _apply_mcp_servers(new_servers)
        return {
            "message": f"已保存 MCP 服务 {cleaned}",
            "warning": warning,
            **_mcp_payload(runtime),
        }

    @app.delete("/v1/mcp/{name}", dependencies=auth_dep)
    async def delete_mcp_server(name: str) -> dict[str, Any]:
        """删除指定名称的 MCP 服务配置并同步刷新运行时已加载的 MCP 工具。

        Args:
            name: 待删除的 MCP 服务名称。

        Returns:
            dict[str, Any]: 包含 `message`、`warning` 与删除后的最新 MCP 状态字典。

        Raises:
            HTTPException: 指定名称的 MCP 服务不存在时返回 404。
        """
        cleaned = name.strip()
        if cleaned not in runtime.config.mcp_servers:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"MCP server '{cleaned}' not found.",
            )
        new_servers = {k: v for k, v in runtime.config.mcp_servers.items() if k != cleaned}
        warning = await _apply_mcp_servers(new_servers)
        return {
            "message": f"已删除 MCP 服务 {cleaned}",
            "warning": warning,
            **_mcp_payload(runtime),
        }

    @app.post("/v1/mcp/{name}/test", dependencies=auth_dep)
    async def test_mcp_server(
        name: str,
        req: MCPServerUpsertRequest | None = None,
    ) -> dict[str, Any]:
        """在不修改配置的前提下探测单个 MCP 服务连通性并列出其提供的工具。

        功能描述：
            若请求体携带 `req`，使用表单里的临时参数（同时自动还原 `***` 脱敏占位符）进行
            测试；否则直接读取已保存的同名服务配置。始终强制以 `enabled=True` 发起 15 秒
            超时连接，返回工具数量、耗时毫秒数与每个工具的名称和截断描述（最多 160 字符）。

        Args:
            name: 目标 MCP 服务名称。
            req: 可选的临时覆盖连接参数，供保存前试连使用。

        Returns:
            dict[str, Any]: 包含 `name`、`count`、`latency_ms` 与 `tools` 列表的探测结果。

        Raises:
            HTTPException: 未传 `req` 且服务不存在时返回 404；参数非法或连接超时失败返回 400。
        """
        cleaned = name.strip()
        if req is not None:
            existing_srv = runtime.config.mcp_servers.get(cleaned)
            try:
                srv_cfg = _build_mcp_server_config(cleaned, req, existing=existing_srv).model_copy(
                    update={"enabled": True}
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
        else:
            existing = runtime.config.mcp_servers.get(cleaned)
            if existing is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"MCP server '{cleaned}' not found.",
                )
            srv_cfg = existing.model_copy(update={"enabled": True})

        t0 = time.monotonic()
        try:
            async with MCPLoader({cleaned: srv_cfg}) as loader:
                tools = await asyncio.wait_for(loader.load_tools(), timeout=15.0)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"连接 MCP 服务失败：{exc}",
            ) from exc
        latency_ms = int((time.monotonic() - t0) * 1000)
        return {
            "name": cleaned,
            "count": len(tools),
            "latency_ms": latency_ms,
            "tools": [
                {
                    "name": getattr(t, "name", str(t)),
                    "description": (getattr(t, "description", "") or "")[:160],
                }
                for t in tools
            ],
        }

    @app.get("/v1/workspace/files", dependencies=auth_dep)
    async def workspace_files(
        q: str = Query(default="", max_length=200),
        limit: int = Query(default=60, ge=1, le=200),
    ) -> dict[str, Any]:
        """按子串模糊过滤当前工作区内的文件与目录路径，供聊天输入框 `@` 自动补全使用。

        Args:
            q: 可选的不区分大小写过滤子串，最大长度 200。
            limit: 最多返回的匹配项条数，范围 1 到 200，默认 60。

        Returns:
            dict[str, Any]: 包含 `workspace` 根目录路径与 `entries`（`{"path", "is_dir"}` 列表）。
        """
        needle = q.strip().lower()
        entries = list_workspace_paths(runtime.workspace_dir, max_entries=600)
        matched = [
            {"path": rel, "is_dir": is_dir}
            for rel, is_dir in entries
            if not needle or needle in rel.lower()
        ][:limit]
        return {
            "workspace": str(runtime.workspace_dir),
            "entries": matched,
        }

    @app.get("/v1/status", dependencies=auth_dep)
    async def inspector_status() -> dict[str, Any]:
        """汇总运行状态概览，包括活动模型、安全策略、工作区、技能总数与累计 Token 用量。

        Returns:
            dict[str, Any]: 供顶部状态栏与检视面板展示的运行状态字典。
        """
        cfg = runtime.config
        usage = archive.get_usage_totals()
        skills = discover_all_skills(
            runtime.paths.skills_dir,
            extra_dirs=cfg.skills.extra_dirs,
            disabled=cfg.skills.disabled,
        )
        return {
            "model": cfg.model.primary,
            "fallbacks": list(cfg.model.fallbacks),
            "base_url": cfg.model.base_url,
            "approval_mode": runtime.bundle.approval_policy.approval_mode,
            "enabled_toolsets": list(cfg.toolsets.enabled),
            "workspace": str(runtime.workspace_dir),
            "memory_enabled": cfg.memory.enabled,
            "skills_count": len(skills),
            "usage": asdict(usage),
        }

    @app.get("/v1/model", dependencies=auth_dep)
    async def get_model_config() -> dict[str, Any]:
        """读取当前激活模型配置及 API Key 就绪状态（不返回任何明文密钥）。

        Returns:
            dict[str, Any]: 由 `_model_payload` 生成的模型配置摘要。
        """
        return _model_payload(runtime)

    @app.put("/v1/model", dependencies=auth_dep)
    async def update_model_config(req: ModelUpdateRequest) -> dict[str, Any]:
        """校验模型参数与可选密钥后热切换活动模型，并持久化写入 `.env` 与 `config.yaml`。

        Args:
            req: 包含 `primary`、`fallbacks`、`base_url`、`api_key_env` 及可选 `api_key_value` 的请求体。

        Returns:
            dict[str, Any]: 包含切换结果 `message` 与最新模型摘要字段的字典。

        Raises:
            HTTPException: 环境变量名不合法、提供了密钥但未填变量名、密钥含换行符或热切换
                失败时返回 400；写入配置文件失败时返回 500。
        """
        env_var = req.api_key_env.strip() if req.api_key_env else None
        raw_secret = req.api_key_value.strip() if req.api_key_value else None
        if env_var and not _ENV_KEY_RE.match(env_var):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="API Key 环境变量名格式无效（仅支持大写字母、数字和下划线，且以字母开头）。",
            )
        if raw_secret and not env_var:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="请先填写 API Key 环境变量名（例如 MIMO_API_KEY 或 OPENAI_API_KEY）。",
            )
        if raw_secret and ("\n" in raw_secret or "\r" in raw_secret):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="API Key 不能包含换行符。",
            )

        new_model_cfg = ModelConfig(
            primary=req.primary.strip(),
            fallbacks=[fb.strip() for fb in req.fallbacks if fb.strip()],
            base_url=req.base_url.strip() if req.base_url else None,
            api_key_env=env_var,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            reasoning_effort=req.reasoning_effort.strip() if req.reasoning_effort else None,
        )
        applied = _apply_and_persist_model(
            runtime,
            new_model_cfg,
            env_var=env_var,
            raw_secret=raw_secret,
        )
        return {"message": f"模型配置已保存并热切换为 {applied.primary}", **_model_payload(runtime)}

    @app.get("/v1/providers", dependencies=auth_dep)
    async def list_providers_api() -> dict[str, Any]:
        """获取全部内置与自定义模型服务商列表及当前激活模型状态。

        Returns:
            dict[str, Any]: 由 `_providers_payload` 生成的服务商与当前模型响应字典。
        """
        return _providers_payload(runtime, _get_provider_store())

    def _auto_activate_if_unconfigured(entry: Any) -> None:
        """在系统尚未配置可用模型时，尽力自动激活刚保存服务商的首个模型。

        功能描述：
            仅当 `runtime.is_model_configured` 为 `False`、服务商存在候选模型且所需密钥已
            就绪（或无需密钥）时触发；尝试将其首个模型热生效并持久化，若中途失败则静默忽略，
            不影响本次保存服务商接口的成功返回。

        Args:
            entry: 刚刚创建或更新的 `ProviderEntry` 对象。
        """
        if runtime.is_model_configured or not entry.models:
            return
        env_secrets = load_env_secrets(runtime.paths)
        has_key = (not entry.requires_key) or bool(
            os.environ.get(entry.api_key_env) or env_secrets.get(entry.api_key_env)
        )
        if not has_key:
            return
        secret_val = os.environ.get(entry.api_key_env) or env_secrets.get(entry.api_key_env)
        if secret_val:
            os.environ[entry.api_key_env] = secret_val
        candidate_cfg = runtime.config.model.model_copy(
            update={
                "primary": f"{entry.protocol}:{entry.models[0]}",
                "base_url": entry.base_url or None,
                "api_key_env": entry.api_key_env,
            }
        )
        try:
            _apply_and_persist_model(runtime, candidate_cfg)
        except Exception:  # noqa: BLE001
            return

    @app.post("/v1/providers", dependencies=auth_dep)
    async def create_provider_api(req: ProviderCreateRequest) -> dict[str, Any]:
        """新建一个自定义模型服务商，按需写入 API Key 并在未配置模型时尝试自动激活。

        Args:
            req: 新建服务商请求体（名称、协议、地址、可选密钥与模型列表）。

        Returns:
            dict[str, Any]: 包含新生成的 `provider_id` 及最新服务商列表的响应字典。

        Raises:
            HTTPException: 名称重复、协议/地址非法或密钥写入失败时返回 400。
        """
        store = _get_provider_store()
        try:
            entry = store.create_provider(
                name=req.name,
                protocol=req.protocol,
                base_url=req.base_url,
                models=req.models,
            )
            if req.api_key and req.api_key.strip():
                key_val = req.api_key.strip()
                set_env_secret(runtime.paths, entry.api_key_env, key_val)
                os.environ[entry.api_key_env] = key_val
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        _auto_activate_if_unconfigured(entry)
        return {"provider_id": entry.id, **_providers_payload(runtime, store)}

    @app.put("/v1/providers/{provider_id}", dependencies=auth_dep)
    async def update_provider_api(provider_id: str, req: ProviderUpdateRequest) -> dict[str, Any]:
        """更新指定服务商的配置与可选 API Key，并在尚无可用模型时尝试自动激活。

        Args:
            provider_id: 目标服务商 ID。
            req: 需要更新的服务商字段请求体。

        Returns:
            dict[str, Any]: 包含中文提示 `message` 与最新服务商列表的字典。

        Raises:
            HTTPException: 参数非法或密钥含非法字符时返回 400；服务商不存在时返回 404。
        """
        store = _get_provider_store()
        try:
            updated = store.update_provider(
                provider_id,
                name=req.name,
                protocol=req.protocol,
                base_url=req.base_url,
                models=req.models,
                active_model=runtime.config.model,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        if req.api_key and req.api_key.strip():
            key_val = req.api_key.strip()
            try:
                set_env_secret(runtime.paths, updated.api_key_env, key_val)
                os.environ[updated.api_key_env] = key_val
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
        _auto_activate_if_unconfigured(updated)
        return {"message": f"已保存服务商 {updated.name}", **_providers_payload(runtime, store)}

    @app.delete("/v1/providers/{provider_id}", dependencies=auth_dep)
    async def delete_provider_api(provider_id: str) -> dict[str, Any]:
        """删除指定的自定义模型服务商（内置服务商不允许删除）。

        Args:
            provider_id: 待删除的自定义服务商 ID。

        Returns:
            dict[str, Any]: 包含 `deleted=True` 与更新后的服务商列表字典。

        Raises:
            HTTPException: 尝试删除受保护的内置服务商返回 400；未找到服务商返回 404。
        """
        store = _get_provider_store()
        try:
            removed = store.delete_provider(provider_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        return {"deleted": True, **_providers_payload(runtime, store)}

    @app.post("/v1/providers/{provider_id}/fetch-models", dependencies=auth_dep)
    async def fetch_provider_models_api(
        provider_id: str,
        req: ProviderFetchModelsRequest | None = None,
    ) -> dict[str, Any]:
        """向目标服务商远程拉取可用模型列表并返回响应耗时。

        功能描述：
            允许通过可选 `req` 覆盖协议、`base_url` 与 `api_key` 以便保存前测试；为了防止
            已保存密钥泄露到未知地址，仅当请求未显式提供 `api_key` 且目标 `base_url` 与已
            保存地址一致（忽略末尾 `/`）时，才会自动附加环境变量或 `.env` 中的持久化密钥。

        Args:
            provider_id: 目标服务商 ID。
            req: 可选的临时覆盖连接参数。

        Returns:
            dict[str, Any]: 包含模型 ID 列表 `models`、延迟 `latency_ms` 与总数 `count`。

        Raises:
            HTTPException: 服务商不存在返回 404；远程拉取失败或鉴权出错返回 400。
        """
        store = _get_provider_store()
        entry = store.get_provider(provider_id, runtime.config.model)
        if entry is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        base_url = req.base_url.strip() if req and req.base_url is not None else entry.base_url
        protocol = req.protocol if req and req.protocol is not None else entry.protocol
        explicit_key = req.api_key.strip() if req and req.api_key else None
        if explicit_key:
            api_key: str | None = explicit_key
        elif base_url.rstrip("/") == entry.base_url.strip().rstrip("/"):
            env_secrets = load_env_secrets(runtime.paths)
            api_key = os.environ.get(entry.api_key_env) or env_secrets.get(entry.api_key_env)
        else:
            api_key = None
        try:
            models, latency_ms = await fetch_remote_models(
                protocol=protocol,
                base_url=base_url,
                api_key=api_key,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"拉取模型列表失败：{exc}",
            ) from exc
        return {"models": models, "latency_ms": latency_ms, "count": len(models)}

    @app.post("/v1/providers/{provider_id}/activate", dependencies=auth_dep)
    async def activate_provider_model_api(
        provider_id: str,
        req: ProviderActivateRequest,
    ) -> dict[str, Any]:
        """激活指定服务商下的某个模型，热切换 `runtime` 并将新模型补录进该服务商清单。

        Args:
            provider_id: 目标服务商 ID。
            req: 指定 `model_id` 与可选推理参数的激活请求体。

        Returns:
            dict[str, Any]: 包含切换提示 `message` 与最新服务商/激活模型状态字典。

        Raises:
            HTTPException: 服务商不存在返回 404；`model_id` 为空白或热切换失败返回 400；
                持久化配置文件失败返回 500。
        """
        store = _get_provider_store()
        entry = store.get_provider(provider_id, runtime.config.model)
        if entry is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        model_id = req.model_id.strip()
        if not model_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="模型 ID 不能为空。"
            )
        primary = f"{entry.protocol}:{model_id}"
        new_model_cfg = ModelConfig(
            primary=primary,
            fallbacks=[fb.strip() for fb in req.fallbacks if fb.strip()],
            base_url=entry.base_url.strip() or None,
            api_key_env=entry.api_key_env,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            reasoning_effort=req.reasoning_effort.strip() if req.reasoning_effort else None,
        )
        _apply_and_persist_model(runtime, new_model_cfg)
        if model_id not in entry.models:
            store.update_provider(
                provider_id,
                models=[*entry.models, model_id],
                active_model=runtime.config.model,
            )
        return {
            "message": f"已切换到 {entry.name} / {model_id}",
            **_providers_payload(runtime, store),
        }

    @app.get("/v1/memory", dependencies=auth_dep)
    async def inspector_memory() -> dict[str, Any]:
        """读取 `MEMORY.md` 与 `USER.md` 的全部记忆条目及容量占用情况。

        Returns:
            dict[str, Any]: 由 `_memory_payload` 生成的记忆数据字典。
        """
        return _memory_payload(runtime)

    @app.post("/v1/memory", dependencies=auth_dep)
    async def add_memory_entry(req: MemoryAddRequest) -> dict[str, Any]:
        """向指定的长期记忆文件（`memory` 或 `user`）新增一条记忆条目。

        Args:
            req: 指定 `target` 与待写入 `content` 的请求体。

        Returns:
            dict[str, Any]: 包含操作结果 `message` 与最新记忆数据的字典。

        Raises:
            HTTPException: 写入校验失败（如重复、超容量上限或触发安全检查）时返回 400。
        """
        store = runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.add(req.target, req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to add memory entry.",
            )
        return {"message": res.message, **_memory_payload(runtime)}

    @app.put("/v1/memory", dependencies=auth_dep)
    async def replace_memory_entry(req: MemoryReplaceRequest) -> dict[str, Any]:
        """按旧文本匹配并替换指定长期记忆文件中的对应条目。

        Args:
            req: 包含 `target`、`old_text` 与新内容 `content` 的请求体。

        Returns:
            dict[str, Any]: 包含操作结果 `message` 与最新记忆数据的字典。

        Raises:
            HTTPException: 未匹配到唯一条目或替换后超出限制时返回 400。
        """
        store = runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.replace(req.target, req.old_text, req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to replace memory entry.",
            )
        return {"message": res.message, **_memory_payload(runtime)}

    @app.delete("/v1/memory", dependencies=auth_dep)
    async def delete_memory_entry(req: MemoryDeleteRequest) -> dict[str, Any]:
        """按旧文本匹配并删除指定长期记忆文件中的对应条目。

        Args:
            req: 包含 `target` 与定位文本 `old_text` 的请求体。

        Returns:
            dict[str, Any]: 包含操作结果 `message` 与最新记忆数据的字典。

        Raises:
            HTTPException: 未匹配到条目或删除操作失败时返回 400。
        """
        store = runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.remove(req.target, req.old_text)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to remove memory entry.",
            )
        return {"message": res.message, **_memory_payload(runtime)}

    @app.get("/v1/skills", dependencies=auth_dep)
    async def inspector_skills() -> dict[str, Any]:
        """发现并列出当前所有可用技能（合并用户目录、扩展目录与内置默认技能）。

        Returns:
            dict[str, Any]: 包含技能元数据列表的 `{"skills": [...]}`。
        """
        skills = discover_all_skills(
            runtime.paths.skills_dir,
            extra_dirs=runtime.config.skills.extra_dirs,
            disabled=runtime.config.skills.disabled,
        )
        return {"skills": skills}

    @app.get("/v1/skills/{name}", dependencies=auth_dep)
    async def inspector_skill_detail(name: str) -> dict[str, Any]:
        """跨用户、扩展与内置目录读取单个技能的来源标识和完整 `SKILL.md` 正文。

        Args:
            name: 目标技能名称。

        Returns:
            dict[str, Any]: 包含 `name`、`source` 与 `content` 的技能详情字典。

        Raises:
            HTTPException: 所有技能目录中均未找到该技能时返回 404。
        """
        found = read_skill_across_dirs(
            name,
            runtime.paths.skills_dir,
            extra_dirs=runtime.config.skills.extra_dirs,
        )
        if found is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Skill '{name}' not found.",
            )
        source, content = found
        return {"name": name, "source": source, "content": content}

    @app.post("/v1/skills", dependencies=auth_dep)
    async def create_skill(req: SkillCreateRequest) -> dict[str, Any]:
        """在用户技能目录下创建新技能。

        Args:
            req: 包含技能名称 `name` 与完整文档 `content` 的请求体。

        Returns:
            dict[str, Any]: 包含 `name`、`message` 与 `source="user"` 的创建结果字典。

        Raises:
            HTTPException: 技能名非法、重名或内容校验失败时返回 400。
        """
        manager = runtime.bundle.skill_manager
        res = manager.create(req.name.strip(), req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to create skill.",
            )
        return {"name": res.name, "message": res.message, "source": "user"}

    @app.put("/v1/skills/{name}", dependencies=auth_dep)
    async def update_skill(name: str, req: SkillEditRequest) -> dict[str, Any]:
        """更新指定技能内容；若该技能此前仅存在于内置目录，则在用户目录创建覆写副本。

        Args:
            name: 目标技能名称。
            req: 包含最新 `SKILL.md` 正文的请求体。

        Returns:
            dict[str, Any]: 包含 `name`、`message` 与 `source="user"` 的更新结果字典。

        Raises:
            HTTPException: 编辑或创建覆写副本校验失败时返回 400。
        """
        manager = runtime.bundle.skill_manager
        user_exists = manager.read_skill(name) is not None
        res = manager.edit(name, req.content) if user_exists else manager.create(name, req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to update skill.",
            )
        return {"name": res.name, "message": res.message, "source": "user"}

    @app.delete("/v1/skills/{name}", dependencies=auth_dep)
    async def delete_skill(name: str) -> dict[str, Any]:
        """删除用户技能目录下的指定技能，拒绝删除只读的内置默认技能。

        Args:
            name: 待删除的技能名称。

        Returns:
            dict[str, Any]: 包含 `name` 与操作提示 `message` 的字典。

        Raises:
            HTTPException: 目标仅存在于内置默认技能目录时返回 400；所有目录均不存在时
                返回 404；删除执行失败时返回 400。
        """
        manager = runtime.bundle.skill_manager
        if manager.read_skill(name) is None:
            if DEFAULT_SKILLS_DIR.is_dir() and SkillManager(DEFAULT_SKILLS_DIR).read_skill(name):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Built-in skill '{name}' cannot be deleted.",
                )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Skill '{name}' not found.",
            )
        res = manager.delete(name)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to delete skill.",
            )
        return {"name": res.name, "message": res.message}


__all__ = ["mount_web_ui"]
