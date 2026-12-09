"""Luban 顶层 Agent 装配工厂模块。

本模块对外暴露核心入口 `build_luban_agent()` 及结果封装 `LubanAgentBundle`，负责将
Luban 的配置、领域服务（记忆、技能、会话归档、安全审批）、虚拟文件系统、聊天模型及
正交中间件管道统一装配到 `deepagents.create_deep_agent()` 中，产出可直接执行的
LangGraph `CompiledStateGraph`。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from deepagents import create_deep_agent
from deepagents.backends.composite import CompositeBackend
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.summarization import (
    SummarizationMiddleware,
    compute_summarization_defaults,
)
from langchain.agents.middleware import AgentMiddleware, ModelFallbackMiddleware
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.tools import BaseTool
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Checkpointer

from luban.agent.backend import build_luban_backend, mount_extra_skill_dirs
from luban.agent.models import (
    UnconfiguredChatModel,
    create_chat_model,
    unwrap_chat_model,
)
from luban.agent.subagents import (
    _build_read_only_fs_middleware,
    build_default_subagents,
    build_general_purpose_subagent,
)
from luban.config import LubanConfig, LubanPaths
from luban.memory import CuratedMemoryStore
from luban.middleware import (
    CommandDenyMiddleware,
    LearningNudgeMiddleware,
    LoopGuardMiddleware,
    LubanContextMiddleware,
    LubanMemoryMiddleware,
    LubanSkillsMiddleware,
    SessionArchiveMiddleware,
)
from luban.security import ApprovalPolicy
from luban.skills import SkillManager
from luban.storage import SessionArchive
from luban.tools import ToolContext, build_default_registry

# 极简基础系统提示词：仅声明角色定位、虚拟路径 `/` 与 Shell `execute` 的语义边界、
# `grep` 正则能力以及子代理委派边界，避免臃肿套话占用窗口；
# 项目规则、长期记忆与技能索引均由后续中间件分层注入并做首轮冻结。
_LUBAN_BASE_SYSTEM_PROMPT = (
    "You are Luban, a helpful, accurate, and security-conscious coding and research assistant.\n\n"
    "Tool & Execution Guidelines:\n"
    "- File tools (`ls`, `read_file`, `edit_file`, `write_file`, `glob`, `grep`) use virtual paths "
    "rooted at `/` (the current workspace root), while `execute` runs shell commands in the workspace directory.\n"
    "- `grep` supports full regular expressions (e.g. `foo|bar`, `def .*\\(`) as well as literal text.\n"
    "- For local coding, debugging, and targeted file edits, inspect and modify files directly rather than "
    "spawning subagents; only delegate to subagents for broad, independent multi-source research."
)


class _DisabledSubAgentMiddleware(AgentMiddleware[Any, Any, Any]):
    """用于关闭子代理能力的空操作（No-op）占位中间件。

    功能描述：
        `deepagents.create_deep_agent()` 会默认内置 `SubAgentMiddleware`（并注册 `task`
        子代理委派工具），同时支持通过同名中间件槽位进行原地替换。
        当配置 `config.toolsets.subagents_enabled=False` 时，将本类注入中间件管道，
        即可凭借 `name == "SubAgentMiddleware"` 顶替默认实现，彻底移除 `task` 工具。
    """

    @property
    def name(self) -> str:
        """返回与 DeepAgents 内置子代理中间件一致的槽位名，用于触发原地替换。"""
        return "SubAgentMiddleware"


@dataclass(slots=True)
class LubanAgentBundle:
    """`build_luban_agent()` 的装配产物包，聚合已编译状态图及其配套领域服务。

    功能描述：
        作为工厂层与运行时层（`AgentSessionRuntime`）之间的交付契约，统一持有图执行器、
        虚拟后端、核心业务服务与模型凭据就绪状态，便于运行时调度、状态查询以及配置变更时
        整体热重建。

    Attributes:
        graph: 已编译的 LangGraph 状态图，负责实际对话推理、工具调用与 HITL 中断恢复。
        backend: 复合虚拟文件系统后端，映射工作区 `/` 以及受保护的记忆/技能路由。
        memory_store: 策展式长期记忆存储，管理 `MEMORY.md` 与 `USER.md` 读写。
        skill_manager: 技能管理器，负责用户自定义技能的创建、校验与生命周期维护。
        approval_policy: 安全审批策略实例，判定命令危险级别并生成 `interrupt_on` 规则。
        session_archive: SQLite FTS5 会话归档库，支撑跨会话全文检索与消息持久化。
        model_configured: 当前主模型是否已完成 API 凭据配置；降级为 `UnconfiguredChatModel`
            时为 `False`。
        unconfigured_reason: 当 `model_configured=False` 时保存面向用户的配置指引文案，
            已配置时为 `None`。
    """

    graph: CompiledStateGraph[Any, Any, Any, Any]
    backend: CompositeBackend
    memory_store: CuratedMemoryStore
    skill_manager: SkillManager
    approval_policy: ApprovalPolicy
    session_archive: SessionArchive
    model_configured: bool = True
    unconfigured_reason: str | None = None


def _resolve_model_label(active_model: BaseChatModel, config: LubanConfig, passed: bool) -> str:
    """解析用于会话归档与展示的模型名称标签。

    功能描述：
        决定写入 `SessionArchiveMiddleware` 元数据的可读模型名称：
        - 当调用方未外部传入 `model`（`passed=False`）时，直接返回 `config.model.primary`，
          保留完整的 `<provider>:<model>` 配置标识；
        - 当调用方外部注入了 `model` 实例（`passed=True`，如测试替身或运行时动态模型）时，
          依次尝试读取实例上的 `model_name` / `model` 属性，读取不到时再兜底回退到
          `config.model.primary`。

    Args:
        active_model: 解包后的裸主聊天模型实例。
        config: 全局 Luban 配置对象。
        passed: 标记 `build_luban_agent()` 是否接收了调用方显式传入的 `model` 参数。

    Returns:
        str: 非空模型名称字符串标签。
    """
    if not passed:
        return config.model.primary
    return str(
        getattr(active_model, "model_name", None)
        or getattr(active_model, "model", None)
        or config.model.primary
    )


def _build_summarization_middleware(
    model: BaseChatModel,  # 裸主聊天模型：既提供 profile 上下文上限，也负责生成压缩摘要
    backend: CompositeBackend,  # 组合虚拟后端：压缩前先把完整旧历史落盘归档到 /conversation_history/
    auto_compact_threshold: float,  # 触发自动压缩的窗口比例阈值（来自 config.context，默认 0.5）
) -> SummarizationMiddleware:
    """根据模型上下文能力与 Luban 配置构造上下文自动摘要压缩中间件。

    功能描述：
        返回实例的槽位名为 `"SummarizationMiddleware"`，在 `create_deep_agent()` 中会原地替换
        DeepAgents 默认的摘要中间件，将触发阈值接入 `config.context.auto_compact_threshold`。
        运行时会在每次调用大模型前通过 `wrap_model_call()` 拦截请求，按两阶段执行非破坏性瘦身：
        - 阶段 1（轻量免费瘦身）：将 `keep` 保护区之外旧消息里的超长工具参数（>2000 字符）
          截断为占位文本，若已降回阈值以下则跳过 LLM 摘要；
        - 阶段 2（无损归档 + LLM 摘要）：仍超标时，先通过 `backend` 将待压缩的完整旧对话
          落盘保存到 `/conversation_history/`，再调用 `model` 生成结构化摘要（附带归档路径），
          并通过 `_summarization_event` 游标替换后续请求视图，不删除底层原始 `state["messages"]`。

        本函数按三步组装该中间件：
        1. 调用 `compute_summarization_defaults()` 获取 SDK 建议的保留窗口（`keep`）和默认
           参数截断策略，并检测 `model.profile` 是否包含整数类型的 `max_input_tokens`；
        2. 已知真实上限时按窗口比例 `("fraction", ...)` 配置触发点；未知上限（如自定义兼容
           网关或本地模型）时按 200k 基准换算为固定 Token 阈值 `("tokens", ...)`；
        3. 实例化 `SummarizationMiddleware`，并显式关闭摘要前截断（`trim_tokens_to_summarize=None`）。

    Args:
        model: 解包后的裸主聊天模型实例（不能是 `RunnableWithFallbacks`，需保留 `profile`
            元数据以便准确读取上下文窗口上限），同时在压缩时被调用以生成摘要文本。
        backend: 复合虚拟文件系统后端，用于在压缩前将旧历史完整落盘归档，供模型后续按路径
            `read_file` 回查细节。
        auto_compact_threshold: 自动触发压缩的上下文占用比例阈值（如 `0.5` 表示达到上下文
            窗口 50% 时触发压缩）。

    Returns:
        SummarizationMiddleware: 已绑定模型、落盘后端、触发阈值、保留策略与参数截断配置的
        摘要压缩中间件实例。
    """
    # 步骤 1：获取 SDK 默认保留/截断策略，并判断模型是否提供真实的上下文窗口上限
    defaults = compute_summarization_defaults(model)
    has_profile = isinstance(model.profile, Mapping) and isinstance(
        model.profile.get("max_input_tokens"), int
    )

    # 步骤 2：根据是否存在窗口上限，确定摘要压缩与旧工具参数截断的触发阈值
    if has_profile:
        # 已知真实上限：按窗口比例触发，并覆写参数截断的触发比例
        trigger: Any = ("fraction", auto_compact_threshold)
        truncate_args: Any = {
            **(defaults["truncate_args_settings"] or {}),
            "trigger": ("fraction", auto_compact_threshold),
        }
    else:
        # 未知上限：按 200k 基准换算为固定 Token 阈值，参数截断沿用 SDK 默认值
        trigger = ("tokens", max(1, int(200_000 * auto_compact_threshold)))
        truncate_args = defaults["truncate_args_settings"]

    # 步骤 3：组装并返回摘要压缩中间件
    return SummarizationMiddleware(
        model=model,                            # 用于读取上下文上限及生成摘要文本
        backend=backend,                        # 压缩前先将旧历史完整归档到 /conversation_history/
        trigger=trigger,                        # 达到此比例或 Token 水位线时触发摘要压缩
        keep=defaults["keep"],                  # 压缩后原封不动保留的最近对话窗口（不压进摘要）
        trim_tokens_to_summarize=None,          # 显式置 None 以覆盖 SDK 默认的 4000 Token 上限，避免更早历史未参与总结即被丢弃
        truncate_args_settings=truncate_args,   # 旧消息超长工具参数（>2000 字符）的截断策略
    )


def build_luban_agent(
    config: LubanConfig,
    paths: LubanPaths,
    *,
    workspace_dir: Path,
    checkpointer: Checkpointer | None = None,
    model: BaseChatModel | None = None,
    session_archive: SessionArchive | None = None,
    enabled_toolsets: Sequence[str] | None = None,
    extra_tools: Sequence[BaseTool] = (),
    approval_mode_override: Literal["prompt", "auto_allow", "deny_dangerous"] | None = None,
    read_only_backend: bool = False,
    source: str = "cli",
    allow_unconfigured_model: bool = False,
) -> LubanAgentBundle:
    """装配并编译完整的 Luban Agent 状态图及其配套领域服务包。

    该函数是 Luban 的核心装配入口，基于 `deepagents.create_deep_agent()` 依次完成：
    1. 初始化记忆、技能、会话归档与安全审批等核心领域服务；
    2. 构建以工作区为根目录 `/` 的虚拟文件系统，并挂载受写保护的记忆/技能路由；
    3. 实例化聊天模型并拆分主模型与备用降级链（可选支持无凭据占位启动）；
    4. 装配领域工具集及隔离型子代理（或显式关闭子代理能力）；
    5. 拼装上下文压缩、文件工具、缓存冻结、归档、循环熔断、安全拦截等中间件管道；
    6. 编译 LangGraph `CompiledStateGraph` 并与领域服务打包为 `LubanAgentBundle` 返回。

    Args:
        config: 全局配置对象，定义模型、记忆预算、技能、上下文阈值、循环上限与安全策略。
        paths: Luban 本地目录路径集合（记忆目录、技能目录、归档数据库等）。
        workspace_dir: 当前任务绑定的工作区根目录，在虚拟文件系统中映射为 `/`。
        checkpointer: 可选的 LangGraph 检查点存储器，用于会话持久化、HITL 恢复与时间旅行
            （如 `/undo`、`/retry`、`/compress`）；为 `None` 时不启用状态持久化。
        model: 可选的外部已构造聊天模型实例（常用于测试注入或运行时覆写）；为 `None` 时按
            `config.model` 自动构造。
        session_archive: 可选的外部会话归档库实例，便于调用方共享并统一管理连接生命周期；
            为 `None` 时按 `paths.archive_db` 新建。
        enabled_toolsets: 可选的工具集白名单，限制仅启用指定分组的工具（同时作用于主代理
            与 `researcher` 子代理）；为 `None` 时启用全部默认工具集。
        extra_tools: 额外注入主代理的扩展工具序列（如动态加载的 MCP 工具）。
        approval_mode_override: 可选的安全审批模式临时覆盖值（`prompt` 交互确认、
            `auto_allow` 自动放行、`deny_dangerous` 拒绝高危命令）；仅作用于本次装配，
            不会原地修改传入的 `config`。
        read_only_backend: 是否启用纯只读工作区后端；为 `True` 时移除 Shell 执行与所有写
            操作能力，仅开放 `ls`/`read_file`/`glob`/`grep` 只读文件工具。
        source: 会话来源标记（如 `"cli"`、`"web"`），写入归档元数据用于区分交互入口。
        allow_unconfigured_model: 缺少 API Key 等模型凭据时是否允许降级为占位模型
            `UnconfiguredChatModel`，以便 CLI/Web 先启动并引导用户完成配置。

    Returns:
        LubanAgentBundle: 包含已编译 `graph`、虚拟 `backend`、核心领域服务以及模型凭据
        就绪状态的装配结果包，供 `AgentSessionRuntime` 统一调度与热重建。
    """
    # 前置准备：确保本地记忆、技能、归档等基础目录已创建
    paths.ensure_dirs()

    # ------------------------------------------------------------------
    # 步骤 1：初始化核心领域服务（长期记忆、技能管理、会话归档、安全策略）
    # ------------------------------------------------------------------
    # 有界长期记忆存储，负责 MEMORY.md / USER.md 的并发安全读写与字符预算控制
    memory_store = CuratedMemoryStore(
        paths.memories_dir,
        memory_char_limit=config.memory.memory_char_limit,
        user_char_limit=config.memory.user_char_limit,
    )
    # 技能生命周期管理器，负责用户技能目录中的 SKILL.md 增删改查与安全检查
    skill_manager = SkillManager(
        paths.skills_dir,
        guard_agent_created=config.skills.guard_agent_created,
    )
    # SQLite FTS5 会话归档库，优先复用外层传入实例以共享连接
    archive = session_archive if session_archive is not None else SessionArchive(paths.archive_db)

    # 构造安全审批策略：需要覆写审批模式时拷贝配置副本，避免污染调用方的 config
    security_cfg = (
        config.security
        if approval_mode_override is None
        else config.security.model_copy(update={"approval_mode": approval_mode_override})
    )
    approval_policy = ApprovalPolicy(security_cfg, paths=paths)

    # ------------------------------------------------------------------
    # 步骤 2：构建虚拟文件系统并挂载只读技能目录
    # ------------------------------------------------------------------
    # 将 workspace_dir 映射为 `/`（读写模式附带正则 grep 与 Shell 执行），同时挂载
    # `/memories/`、`/skills/`、`/builtin-skills/` 并配置写拒绝权限，防止绕过领域工具直写
    backend, permissions = build_luban_backend(
        workspace_dir,
        paths,
        shell_timeout=config.shell_timeout,
        read_only=read_only_backend,
    )
    # 将配置中的额外技能目录挂载为只读虚拟路由，并按优先级汇总所有技能来源路径
    skill_sources = mount_extra_skill_dirs(backend, permissions, config.skills.extra_dirs)

    # ------------------------------------------------------------------
    # 步骤 3：构造模型并拆分主模型与备用降级链
    # ------------------------------------------------------------------
    # 优先使用外部传入模型；否则依据 config.model 实例化（缺凭据时可按需返回占位模型）
    candidate_model = (
        model
        if model is not None
        else create_chat_model(config.model, allow_unconfigured=allow_unconfigured_model)
    )
    # 将 RunnableWithFallbacks 拆解为裸主模型 + 备用模型列表：
    # 裸主模型保留 profile 元数据（供上下文压缩计算阈值），备用链交由 ModelFallbackMiddleware 管理
    active_model, fallback_models = unwrap_chat_model(candidate_model)
    # 记录模型是否已完成凭据配置及未配置提示，供上层 UI 决定引导策略
    model_configured = not isinstance(active_model, UnconfiguredChatModel)
    unconfigured_reason = (
        active_model.reason if isinstance(active_model, UnconfiguredChatModel) else None
    )
    # 解析展示用的模型名称标签，写入会话归档记录
    model_label = _resolve_model_label(active_model, config, passed=model is not None)

    # ------------------------------------------------------------------
    # 步骤 4：装配领域工具与子代理
    # ------------------------------------------------------------------
    # 打包领域服务上下文并按白名单与扩展项构建领域工具（文件与 Shell 工具由下方中间件注入）
    tool_ctx = ToolContext(
        config=config,
        memory_store=memory_store,
        skill_manager=skill_manager,
        session_archive=archive,
    )
    tools = build_default_registry().build_tools(
        tool_ctx,
        enabled_toolsets=enabled_toolsets,
        extra_tools=extra_tools,
    )
    # 按开关决定是否启用子代理体系：启用时组合通用子代理与默认只读子代理（researcher/reviewer）
    if config.toolsets.subagents_enabled:
        subagents = [
            # 显式覆写通用子代理，确保其继承安全审批、技能策略、降级链与循环熔断
            build_general_purpose_subagent(
                model=active_model,
                backend=backend,
                skill_sources=skill_sources,
                approval_policy=approval_policy,
                disabled_skills=config.skills.disabled,
                read_only_backend=read_only_backend,
                fallback_models=fallback_models,
                max_consecutive_tool_failures=config.loop.max_consecutive_tool_failures,
            ),
            # 构建内置隔离型只读子代理（跨源调研 researcher、独立代码评审 reviewer）
            *build_default_subagents(
                tool_ctx,
                model=active_model,
                backend=backend,
                enabled_toolsets=enabled_toolsets,
                approval_policy=approval_policy,
                workspace_dir=workspace_dir,
                max_consecutive_tool_failures=config.loop.max_consecutive_tool_failures,
            ),
        ]
    else:
        subagents = []

    # ------------------------------------------------------------------
    # 步骤 5：按职责拼装正交 Middleware 管道
    # （同名中间件会在 create_deep_agent 中原地替换 DeepAgents 默认槽位）
    # ------------------------------------------------------------------
    # 5.1 上下文自动摘要压缩：在对话接近上下文窗口比例/Token 阈值时触发压缩
    middlewares: list[AgentMiddleware[Any, Any, Any]] = [
        _build_summarization_middleware(
            active_model,
            backend,
            config.context.auto_compact_threshold,
        )
    ]
    # 5.2 文件系统与 Shell 工具中间件：只读模式仅暴露读工具，读写模式绑定权限并说明正则 grep
    if read_only_backend:
        middlewares.append(_build_read_only_fs_middleware(backend))
    else:
        middlewares.append(
            FilesystemMiddleware(
                backend=backend,
                permissions=permissions,
                custom_tool_descriptions={
                    "grep": (
                        "Search workspace files using regular expressions (e.g. `foo|bar`) "
                        "or literal text. Supports optional `path`, `glob`, and `output_mode`."
                    )
                },
            )
        )
    # 5.3 关闭子代理时，用同名占位中间件替换默认 SubAgentMiddleware，彻底移除内置 task 工具
    if not config.toolsets.subagents_enabled:
        middlewares.append(_DisabledSubAgentMiddleware())

    # 5.4 首轮冻结项目规则上下文，稳定系统前缀以守恒 Prompt Cache 命中率
    middlewares.append(
        LubanContextMiddleware(
            paths=paths,
            workspace_dir=workspace_dir,
            max_file_chars=config.context.max_file_chars,
        )
    )
    # 5.5 长期记忆注入与反思提醒：首轮冻结记忆快照；可选按轮次与工具阈值搭便车提醒沉淀经验
    if config.memory.enabled:
        middlewares.append(
            LubanMemoryMiddleware(
                memory_store,
                memory_char_limit=config.memory.memory_char_limit,
                user_char_limit=config.memory.user_char_limit,
            )
        )
        if config.memory.learning_nudge_enabled:
            middlewares.append(
                LearningNudgeMiddleware(
                    interval_turns=config.memory.learning_nudge_interval_turns,
                    min_tool_calls=config.memory.learning_nudge_min_tool_calls,
                )
            )

    # 5.6 会话增量归档：记录对话消息、来源、模型名称与工作区，支撑 FTS5 全文检索与遥测
    middlewares.append(
        SessionArchiveMiddleware(
            archive,
            source=source,
            model_name=model_label,
            workspace_dir=str(workspace_dir.resolve()),
        )
    )
    # 5.7 有界循环与连续失败熔断护栏：超限时抛出异常交由运行时修补状态并终止失控循环
    middlewares.append(
        LoopGuardMiddleware(
            max_consecutive_failures=config.loop.max_consecutive_tool_failures,
            raise_on_trip=True,
            max_iterations=config.loop.max_iterations,
        )
    )
    # 5.8 非交互高危命令拦截：在 deny_dangerous 模式下直接拒绝高危 Shell 调用
    if approval_policy.approval_mode == "deny_dangerous":
        middlewares.append(CommandDenyMiddleware(approval_policy))
    # 5.9 模型异常降级链：主模型失败时按配置顺序自动切换至备用模型
    if fallback_models:
        middlewares.append(ModelFallbackMiddleware(fallback_models[0], *fallback_models[1:]))

    # 5.10 渐进披露技能中间件：保持 name="SkillsMiddleware" 原地替换默认实现，
    # 在单会话内固定技能索引列表以维持前缀缓存稳定
    middlewares.append(
        LubanSkillsMiddleware(
            backend=backend,
            sources=skill_sources,
            disabled_skills=config.skills.disabled,
        )
    )

    # ------------------------------------------------------------------
    # 步骤 6：编译 LangGraph 状态图并打包领域服务返回
    # ------------------------------------------------------------------
    # 汇集模型、工具、基础系统提示词、中间件、子代理、权限、HITL 中断策略与持久化检查点
    graph = create_deep_agent(
        model=active_model,
        tools=tools,
        system_prompt=_LUBAN_BASE_SYSTEM_PROMPT,
        middleware=middlewares,
        subagents=subagents,
        skills=skill_sources,
        permissions=permissions,
        backend=backend,
        interrupt_on=approval_policy.to_interrupt_on(),
        checkpointer=checkpointer,
        name="luban",
    )

    # 封装编译结果与配套领域服务，便于 Runtime 统一管理及在配置变更时热重建
    return LubanAgentBundle(
        graph=graph,
        backend=backend,
        memory_store=memory_store,
        skill_manager=skill_manager,
        approval_policy=approval_policy,
        session_archive=archive,
        model_configured=model_configured,
        unconfigured_reason=unconfigured_reason,
    )
