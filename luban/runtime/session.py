"""统一异步会话运行时：负责多轮流式对话编排、HITL 审批恢复、热更新配置、撤销与压缩。

背景与痛点：
    LangGraph 状态图本身只管单次 `astream` 推进，真实产品环境里还会遇到一连串运行时问题：
    - 用户可能刚安装还没配默认 API Key，但在 `providers.json` 或 `.env` 里已有可用 Provider；
    - 运行过程中需要不停机热切换模型、工作区、安全策略或 MCP 工具，同时保留已授权的会话白名单；
    - 单轮对话可能触发人工审批中断（`Interrupt`）、循环熔断、最大迭代上限、超时或用户主动取消，
      如果中途退出留下没有 `ToolMessage` 响应的悬空 `tool_calls`，下一轮调用模型就会因协议非法报错；
    - 每次运行结束无论成功、超时还是失败，都要把耗时、结束原因、Token 与缓存命中记录到 `SessionArchive`。

核心设计：
    `AgentSessionRuntime` 持有 `LubanConfig`、`LubanPaths`、`Checkpointer`、`SessionArchive` 与
    当前 `LubanAgentBundle`：
    - `run_turn` 在单轮内循环驱动 `bundle.graph.astream(..., stream_mode=["messages", "updates"])`，
      实时派发 `TextDelta`/`ToolCallStart`/`ToolCallResult`，遇到 `state.interrupts` 时内联收集审批
      决策并 `Command(resume=...)` 继续流式执行，全程扣减墙钟时间预算（不含等待人工审批的时间）；
    - 熔断、超迭代、超时或取消时调用 `_repair_interrupted_turn` 补齐悬空 `tool_calls` 的错误
      `ToolMessage`、写入说明消息并同步归档进度，确保同一 `thread_id` 下轮还能正常续聊；
    - `finally` 块统一调用 `session_archive.record_run` 记账，确保用量统计与运行指标不漏记。
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Self

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.errors import GraphRecursionError
from langgraph.graph import END
from langgraph.types import Checkpointer

from luban.agent import BUILTIN_SKILLS_DIR, LubanAgentBundle, build_luban_agent
from luban.agent.models import (
    ModelNotConfiguredError,
    is_missing_credentials_error,
    unwrap_chat_model,
)
from luban.config import (
    LubanConfig,
    LubanPaths,
    ModelConfig,
    ProviderStore,
    load_env_secrets,
    redact_secrets,
)
from luban.middleware import (
    LoopCircuitBreakerError,
    LoopIterationLimitError,
    loop_guard_turn_scope,
)
from luban.middleware.session_archive import _IGNORED_LC_SOURCES, _message_uid
from luban.runtime._state_ops import (
    PendingApproval,
    _resolve_terminal_node,
    apply_pending_approvals,
    compress_thread_on_graph,
    emit_event,
    extract_text,
    resolve_hitl_interrupts,
    undo_last_turn_on_graph,
)
from luban.runtime.commands import SlashCommandResult, dispatch_slash_command
from luban.runtime.events import (
    ApprovalHandler,
    EventCallback,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from luban.skills import discover_all_skills
from luban.storage import SessionArchive

logger = logging.getLogger(__name__)


class _TurnBudgetTimeoutError(TimeoutError):
    """内部专用异常，仅在单轮对话的墙钟时间预算耗尽时抛出，用于与工具内部超时区分。"""


def _extract_ai_usage(msg: AIMessage) -> tuple[int, int, int]:
    """从一条 `AIMessage` 的 `usage_metadata` 中提取输入、输出与缓存命中 Token 数。

    功能描述：
        兼容 LangChain 标准的 `input_token_details["cache_read"]` 以及部分模型直接放在顶层的
        `cache_read_input_tokens` 字段；缺少 `usage_metadata` 或字段为空时对应项返回 `0`。

    Args:
        msg: 模型返回的 `AIMessage` 实例。

    Returns:
        tuple[int, int, int]: `(input_tokens, output_tokens, cache_read_tokens)`。
    """
    usage = getattr(msg, "usage_metadata", None)
    if not isinstance(usage, Mapping):
        return 0, 0, 0
    in_tok = int(usage.get("input_tokens") or 0)
    out_tok = int(usage.get("output_tokens") or 0)
    cache_tok = 0
    details = usage.get("input_token_details")
    if isinstance(details, Mapping):
        cache_tok = int(details.get("cache_read") or 0)
    elif "cache_read_input_tokens" in usage:
        cache_tok = int(usage.get("cache_read_input_tokens") or 0)
    return in_tok, out_tok, cache_tok


class AgentSessionRuntime:
    """共享的异步会话运行时，统一编排流式对话、人工审批恢复、热重载、撤销与压缩。

    功能描述：
        将底层 LangGraph 状态图（`LubanAgentBundle`）、检查点存储（`Checkpointer`）和 SQLite
        会话归档（`SessionArchive`）组合成一套可供 CLI、Web/Gateway 与定时任务共用的高层接口：
        支持凭据懒加载与就绪 Provider 自动接管、模型/安全模式/工作区/配置热切换、单轮流式事件
        推送与 HITL 审批续跑、中断后状态修复、检查点 `/undo`/`/retry`、手动 `/compact` 与上下文拆解。

    Attributes:
        config: 当前生效的 `LubanConfig` 配置对象。
        paths: Luban 主目录、归档库、技能目录等路径集合 `LubanPaths`。
        workspace_dir: 当前绑定的工作区根目录 `Path`。
        checkpointer: LangGraph 检查点持久化实例，热重载图时跨 `bundle` 复用以保留历史状态。
        session_archive: SQLite 会话归档与运行指标存储实例。
        bundle: 当前激活的 `LubanAgentBundle`（包含编译后的图、记忆存储与审批策略）。
    """

    def __init__(
        self,
        config: LubanConfig,
        paths: LubanPaths,
        workspace_dir: Path,
        checkpointer: Checkpointer,
        *,
        model_override: BaseChatModel | None = None,
        session_archive: SessionArchive | None = None,
        source: str = "cli",
        approval_mode_override: Literal["prompt", "auto_allow", "deny_dangerous"] | None = None,
        enabled_toolsets: Sequence[str] | None = None,
        read_only_backend: bool = False,
        extra_tools: Sequence[BaseTool] = (),
    ) -> None:
        """初始化会话运行时并构建初始 `LubanAgentBundle`。

        功能描述：
            若未传入外部 `session_archive`，自动按 `paths.archive_db` 创建并由本实例负责关闭；
            构建初始 `bundle` 时允许模型暂未配置（不阻断 REPL/Web 启动），并在未显式提供
            `model_override` 且默认模型缺少密钥时尝试通过 `_try_adopt_ready_provider` 自动选用
            `providers.json` 中首个已就绪的 Provider。

        Args:
            config: 全局配置对象。
            paths: 运行目录与数据文件路径集合。
            workspace_dir: 当前工作区目录。
            checkpointer: LangGraph 检查点对象。
            model_override: 可选的显式聊天模型实例，用于测试或调用方接管模型构建。
            session_archive: 可选的外部 `SessionArchive` 实例；为 `None` 时内部新建并托管生命周期。
            source: 会话来源标签（如 `"cli"`、`"web"`、`"cron"`），写入归档与运行记录。
            approval_mode_override: 可选的安全审批模式覆盖值，优先级高于 `config.security`。
            enabled_toolsets: 可选的启用工具集名称序列覆盖；为 `None` 时按配置默认启用。
            read_only_backend: 为 `True` 时将文件系统后端限制为只读模式。
            extra_tools: 额外挂载的外部工具或 MCP 工具序列。
        """
        self.config = config
        self.paths = paths
        self.workspace_dir = Path(workspace_dir)
        self.checkpointer = checkpointer
        self._owns_archive = session_archive is None
        self.session_archive = (
            session_archive if session_archive is not None else SessionArchive(paths.archive_db)
        )
        self._model_override = model_override
        self._source = source
        self._approval_mode_override = approval_mode_override
        self._enabled_toolsets = tuple(enabled_toolsets) if enabled_toolsets is not None else None
        self._read_only_backend = read_only_backend
        self._extra_tools = tuple(extra_tools)
        self._last_undone_prompts: dict[str, str] = {}
        self._active_tasks: dict[str, asyncio.Task[Any]] = {}
        self.bundle: LubanAgentBundle = self._build_bundle(config, model_override)
        if not self.bundle.model_configured and model_override is None:
            self._try_adopt_ready_provider()

    def _build_bundle(
        self,
        config: LubanConfig,
        model_override: BaseChatModel | None,
        *,
        previous_bundle: LubanAgentBundle | None = None,
        allow_unconfigured: bool = True,
    ) -> LubanAgentBundle:
        """调用 `build_luban_agent` 构造新 `LubanAgentBundle`，并迁移旧实例的运行时审批白名单。

        Args:
            config: 用于构建 Agent 的配置对象。
            model_override: 可选的覆盖模型实例。
            previous_bundle: 热重载前的旧 `bundle`；非 `None` 时会将其会话内已批准命令复制到新策略中。
            allow_unconfigured: 为 `True` 时允许在缺少 API Key 时以未配置占位态构建成功。

        Returns:
            LubanAgentBundle: 新构建并继承审批白名单的 Agent 组装对象。
        """
        bundle = build_luban_agent(
            config,
            self.paths,
            workspace_dir=self.workspace_dir,
            checkpointer=self.checkpointer,
            model=model_override,
            session_archive=self.session_archive,
            enabled_toolsets=self._enabled_toolsets,
            extra_tools=self._extra_tools,
            approval_mode_override=self._approval_mode_override,
            read_only_backend=self._read_only_backend,
            source=self._source,
            allow_unconfigured_model=allow_unconfigured,
        )
        if previous_bundle is not None:
            bundle.approval_policy.copy_runtime_approvals_from(previous_bundle.approval_policy)
        return bundle

    @property
    def is_model_configured(self) -> bool:
        """返回当前 `bundle` 是否已绑定具备有效凭据的真实聊天模型。"""
        return self.bundle.model_configured

    @property
    def unconfigured_reason(self) -> str | None:
        """返回当前模型缺少凭据时的配置指引文本；已就绪时返回 `None`。"""
        return self.bundle.unconfigured_reason

    def _try_adopt_ready_provider(self) -> bool:
        """在默认模型缺少密钥时，尝试自动接管 `providers.json` 中首个已就绪的 Provider。

        功能描述：
            先从 `.env` 将未写入环境变量的密钥注入 `os.environ`（不覆盖已有环境变量），再读取
            `paths.home / "providers.json"`；遍历具备可用模型且无需密钥或密钥已就绪的 Provider，
            尝试以 `allow_unconfigured=False` 构建新 `bundle`，首个构建成功者立即替换当前
            `config` 和 `bundle`。

        Returns:
            bool: 成功接管某个就绪 Provider 返回 `True`，否则返回 `False`。
        """
        for key, value in load_env_secrets(self.paths).items():
            if value:
                os.environ.setdefault(key, value)
        providers_file = self.paths.home / "providers.json"
        if not providers_file.is_file():
            return False
        store = ProviderStore(providers_file)
        for prov in store.list_providers():
            if not prov.models:
                continue
            has_key = (not prov.requires_key) or bool(os.environ.get(prov.api_key_env))
            if not has_key:
                continue
            candidate_model = self.config.model.model_copy(
                update={
                    "primary": f"{prov.protocol}:{prov.models[0]}",
                    "base_url": prov.base_url or None,
                    "api_key_env": prov.api_key_env,
                }
            )
            candidate_cfg = self.config.model_copy(update={"model": candidate_model})
            try:
                adopted_bundle = self._build_bundle(
                    candidate_cfg,
                    None,
                    previous_bundle=self.bundle,
                    allow_unconfigured=False,
                )
            except Exception:
                logger.debug("Skipping provider %s during auto-adopt", prov.id, exc_info=True)
                continue
            self.config = candidate_cfg
            self.bundle = adopted_bundle
            return True
        return False

    def _ensure_model_configured(self) -> None:
        """在执行对话前确认模型已就绪；若尚未配置则尝试懒加载 `.env` 与就绪 Provider。

        功能描述：
            若当前 `bundle.model_configured` 为 `False`，先补读 `.env` 密钥并重试构建严格模式
            `bundle`；若仍因缺少凭据失败且未设置 `model_override`，再尝试 `_try_adopt_ready_provider`。
            仍无法就绪时抛出 `ModelNotConfiguredError` 提示用户完成配置。

        Raises:
            ModelNotConfiguredError: 凭据缺失且无法自动接管任何可用 Provider 时抛出。
        """
        if self.bundle.model_configured:
            return
        for key, value in load_env_secrets(self.paths).items():
            if value:
                os.environ.setdefault(key, value)
        try:
            self.bundle = self._build_bundle(
                self.config,
                self._model_override,
                previous_bundle=self.bundle,
                allow_unconfigured=False,
            )
            return
        except Exception as exc:
            if is_missing_credentials_error(exc):
                if self._model_override is None and self._try_adopt_ready_provider():
                    return
                raise ModelNotConfiguredError(
                    self.bundle.unconfigured_reason or f"尚未配置模型 API Key：{exc}"
                ) from exc
            raise

    @property
    def extra_tools(self) -> tuple[BaseTool, ...]:
        """返回当前已挂载的外部/MCP 工具只读元组。"""
        return self._extra_tools

    def current_model_name(self) -> str:
        """返回当前激活模型的名称标识，供 `/status` 展示及归档打标使用。

        功能描述：
            当存在 `model_override` 时先解包底层模型对象并依次读取 `model_name`、`model` 属性，
            取不到或未设置覆盖模型时返回 `self.config.model.primary`。

        Returns:
            str: 模型名称标识字符串。
        """
        if self._model_override is not None:
            active, _ = unwrap_chat_model(self._model_override)
            return str(
                getattr(active, "model_name", None)
                or getattr(active, "model", None)
                or self.config.model.primary
            )
        return self.config.model.primary

    def close(self) -> None:
        """取消全部运行中的对话协程任务，并关闭由本运行时内部创建的 `SessionArchive`。"""
        for task in list(self._active_tasks.values()):
            if not task.done():
                task.cancel()
        self._active_tasks.clear()
        if self._owns_archive:
            self.session_archive.close()

    def __enter__(self) -> Self:
        """进入同步上下文管理器时返回当前运行时实例。"""
        return self

    def __exit__(self, *args: object) -> None:
        """退出同步上下文管理器时调用 `close` 释放任务与数据库连接。"""
        self.close()

    def cancel_turn(self, thread_id: str) -> bool:
        """请求取消 `thread_id` 上当前正在执行的 `run_turn` 任务。

        Args:
            thread_id: 要取消轮次的会话线程 ID。

        Returns:
            bool: 找到未完成的活动任务并发出取消请求时返回 `True`，否则返回 `False`。
        """
        task = self._active_tasks.get(thread_id)
        if task is None or task.done():
            return False
        task.cancel()
        return True

    def rotate_session_thread(self, thread_id: str) -> str:
        """将当前线程的活跃归档分段标记为 `user_reset` 结束，并生成新的 `thread_id`。

        Args:
            thread_id: 当前会话线程 ID。

        Returns:
            str: 形如 `"thread-<12位十六进制>"` 的新线程 ID。
        """
        active = self.session_archive.get_active_session_for_thread(thread_id)
        if active is not None:
            self.session_archive.end_session(active.session_id, end_reason="user_reset")
        self._last_undone_prompts.pop(thread_id, None)
        return f"thread-{uuid.uuid4().hex[:12]}"

    def discover_skills(self) -> list[dict[str, str]]:
        """扫描内置、额外扩展与用户技能目录，返回未被禁用的全部技能摘要列表。

        Returns:
            list[dict[str, str]]: 技能元数据字典列表（包含 `name`、`description` 等键）。
        """
        return discover_all_skills(
            self.paths.skills_dir,
            builtin_dir=BUILTIN_SKILLS_DIR,
            extra_dirs=self.config.skills.extra_dirs,
            disabled=self.config.skills.disabled,
        )

    def switch_model(self, model_spec: str) -> str:
        """按新的主模型标识 `model_spec` 热重建 Agent 图，同时保留检查点与已审批白名单。

        Args:
            model_spec: 目标模型规格字符串（如 `"openai:gpt-4o"`）。

        Returns:
            str: 切换成功后的中文提示文本。

        Raises:
            ValueError: `model_spec` 去除空白后为空字符串时抛出。
        """
        cleaned = model_spec.strip()
        if not cleaned:
            raise ValueError("Model specification must not be empty.")
        updated_model = self.config.model.model_copy(update={"primary": cleaned})
        self.update_model_config(updated_model)
        return f"已切换当前模型为：{cleaned}。"

    def update_model_config(self, model_config: ModelConfig) -> ModelConfig:
        """用新的 `ModelConfig` 规范化并热重建 Agent 图，并清除旧的 `model_override`。

        功能描述：
            清洗 `primary`、`fallbacks`、`base_url`、`api_key_env` 与 `reasoning_effort` 中的首尾空白，
            以严格模式（`allow_unconfigured=False`）重新构建 `bundle`；构建成功后才原子替换
            `self.config`、清空 `self._model_override` 并切换 `self.bundle`。

        Args:
            model_config: 待生效的新模型配置。

        Returns:
            ModelConfig: 经过空白清洗并已生效的 `ModelConfig`。

        Raises:
            ValueError: `model_config.primary` 去除空白后为空时抛出。
        """
        cleaned_primary = model_config.primary.strip()
        if not cleaned_primary:
            raise ValueError("Model primary identifier must not be empty.")
        normalized = model_config.model_copy(
            update={
                "primary": cleaned_primary,
                "fallbacks": [fb.strip() for fb in model_config.fallbacks if fb.strip()],
                "base_url": model_config.base_url.strip() if model_config.base_url else None,
                "api_key_env": (
                    model_config.api_key_env.strip() if model_config.api_key_env else None
                ),
                "reasoning_effort": (
                    model_config.reasoning_effort.strip() if model_config.reasoning_effort else None
                ),
            }
        )
        new_cfg = self.config.model_copy(update={"model": normalized})
        new_bundle = self._build_bundle(
            new_cfg,
            None,
            previous_bundle=self.bundle,
            allow_unconfigured=False,
        )
        self.config = new_cfg
        self._model_override = None
        self.bundle = new_bundle
        return normalized

    def set_approval_mode(
        self,
        mode: Literal["prompt", "auto_allow", "deny_dangerous"],
    ) -> str:
        """热切换 Shell 命令安全审批模式并重建 Agent 图；构建失败时自动回滚原覆盖值。

        Args:
            mode: 目标审批模式（`"prompt"`、`"auto_allow"` 或 `"deny_dangerous"`）。

        Returns:
            str: 新 `bundle.approval_policy` 上实际生效的审批模式字符串。
        """
        prev_override = self._approval_mode_override
        new_sec = self.config.security.model_copy(update={"approval_mode": mode})
        new_cfg = self.config.model_copy(update={"security": new_sec})
        self._approval_mode_override = mode
        try:
            new_bundle = self._build_bundle(
                new_cfg,
                self._model_override,
                previous_bundle=self.bundle,
            )
        except Exception:
            self._approval_mode_override = prev_override
            raise
        self.config = new_cfg
        self.bundle = new_bundle
        return self.bundle.approval_policy.approval_mode

    def set_workspace(self, workspace_dir: Path | str) -> Path:
        """热切换当前工作区目录并重建 Agent 图；若目标与现目录一致则跳过重建。

        功能描述：
            展开 `~` 并解析绝对路径，校验目录存在；重建 `bundle` 过程中若抛出异常，自动恢复
            原 `self.workspace_dir`，避免运行时处于半切换状态。

        Args:
            workspace_dir: 新的工作区目录路径。

        Returns:
            Path: 解析后的新工作区绝对路径。

        Raises:
            ValueError: 目标路径不存在或不是目录时抛出。
        """
        resolved = Path(workspace_dir).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"工作目录不存在或不是文件夹：{resolved}")
        if resolved == self.workspace_dir.resolve():
            return resolved
        prev_workspace = self.workspace_dir
        self.workspace_dir = resolved
        try:
            self.bundle = self._build_bundle(
                self.config,
                self._model_override,
                previous_bundle=self.bundle,
            )
        except Exception:
            self.workspace_dir = prev_workspace
            raise
        return resolved

    def update_config(
        self,
        new_config: LubanConfig,
        *,
        sync_approval_mode: bool = False,
        extra_tools: Sequence[BaseTool] | None = None,
    ) -> LubanConfig:
        """使用更新后的 `LubanConfig` 热重载 Agent 图，可选同步审批模式与外部工具列表。

        功能描述：
            构建新 `bundle` 期间会备份原有 `_approval_mode_override` 与 `_extra_tools`，若构建
            失败立即回滚两项状态并向外抛出异常，确保运行中的旧 `bundle` 不受影响。

        Args:
            new_config: 待生效的新全局配置。
            sync_approval_mode: 为 `True` 时将 `_approval_mode_override` 同步更新为
                `new_config.security.approval_mode`。
            extra_tools: 若非 `None`，用该序列替换当前已挂载的外部/MCP 工具集合。

        Returns:
            LubanConfig: 已成功生效的 `new_config`。
        """
        prev_override = self._approval_mode_override
        prev_extra_tools = self._extra_tools
        if sync_approval_mode:
            self._approval_mode_override = new_config.security.approval_mode
        if extra_tools is not None:
            self._extra_tools = tuple(extra_tools)
        try:
            new_bundle = self._build_bundle(
                new_config,
                self._model_override,
                previous_bundle=self.bundle,
            )
        except Exception:
            self._approval_mode_override = prev_override
            self._extra_tools = prev_extra_tools
            raise
        self.config = new_config
        self.bundle = new_bundle
        return new_config

    async def handle_slash_command(self, thread_id: str, raw_input: str) -> SlashCommandResult:
        """解析并针对当前运行时执行一条斜杠命令。

        Args:
            thread_id: 当前会话线程 ID。
            raw_input: 用户原始输入文本。

        Returns:
            SlashCommandResult: 斜杠命令分发结果。
        """
        return await dispatch_slash_command(self, thread_id, raw_input)

    async def _repair_interrupted_turn(
        self,
        thread_id: str,
        escalation_text: str,
        stop_reason: str,
        *,
        bundle: LubanAgentBundle | None = None,
    ) -> None:
        """修复异常中止后的图状态：补齐悬空 `tool_calls`、追加说明消息并同步 SQLite 归档。

        功能描述：
            当轮次因循环熔断、超过最大迭代数、超时或主动取消而中断时：
            1. 扫描 `state["messages"]`，为所有尚未收到对应 `ToolMessage` 的 `AIMessage.tool_calls`
               合成带 `status="error"` 的 `ToolMessage`，防止下一轮请求模型时因协议不完整报错；
            2. 追加一条以 `guard-` 为 ID 前缀的说明性 `AIMessage`（内容为 `escalation_text`）；
            3. 将 `archived_message_count` 之后尚未归档的用户/助手消息及本次说明消息增量写入
               `SessionArchive`（必要时新建活跃分段）；
            4. 通过终止节点（或 `as_node=END` 兜底）调用 `aupdate_state` 写回图状态并推进
               `archived_message_count`。

        Args:
            thread_id: 发生中断的会话线程 ID。
            escalation_text: 面向用户展示且写入历史的中止原因文本。
            stop_reason: 机器可读的中止原因标识（如 `"timeout"`、`"cancelled"`、`"circuit_breaker"`）。
            bundle: 本轮实际运行使用的 `LubanAgentBundle`；为 `None` 时使用当前 `self.bundle`。
        """
        active_bundle = bundle or self.bundle
        run_cfg: RunnableConfig = {"configurable": {"thread_id": thread_id}}
        state = await active_bundle.graph.aget_state(run_cfg)
        values = state.values if isinstance(state.values, Mapping) else {}
        messages = list(values.get("messages") or [])

        responded_ids: set[str] = {
            str(m.tool_call_id)
            for m in messages
            if isinstance(m, ToolMessage) and getattr(m, "tool_call_id", None)
        }
        repair_messages: list[AnyMessage] = []
        for msg in messages:
            if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
                for tc in msg.tool_calls:
                    tc_id = str(tc.get("id") or "")
                    if tc_id and tc_id not in responded_ids:
                        responded_ids.add(tc_id)
                        repair_messages.append(
                            ToolMessage(
                                content=(
                                    f"[Turn aborted ({stop_reason}): tool execution interrupted]"
                                ),
                                name=str(tc.get("name") or "tool"),
                                tool_call_id=tc_id,
                                status="error",
                            )
                        )

        escalation_msg = AIMessage(
            content=escalation_text,
            id=f"guard-{uuid.uuid4().hex}",
        )
        repair_messages.append(escalation_msg)

        prior_session_id = values.get("active_archive_session_id")
        session_id = str(prior_session_id) if prior_session_id else None
        if not session_id:
            active = self.session_archive.get_active_session_for_thread(thread_id)
            if active is not None:
                session_id = active.session_id
            else:
                session_id = uuid.uuid4().hex
                self.session_archive.create_session(
                    session_id,
                    thread_id,
                    source=self._source,
                    model=self.current_model_name(),
                    workspace_dir=str(self.workspace_dir.resolve()),
                )

        prior_count = int(values.get("archived_message_count") or 0)
        start_idx = min(max(0, prior_count), len(messages))
        for idx in range(start_idx, len(messages)):
            msg = messages[idx]
            if isinstance(msg, HumanMessage):
                if msg.additional_kwargs.get("lc_source") in _IGNORED_LC_SOURCES:
                    continue
                text = extract_text(msg.content)
                if text.strip():
                    self.session_archive.append_message(
                        session_id,
                        "user",
                        text,
                        message_uid=_message_uid(idx, "user", msg, text),
                    )
            elif isinstance(msg, AIMessage):
                text = extract_text(msg.content)
                if text.strip():
                    self.session_archive.append_message(
                        session_id,
                        "assistant",
                        text,
                        message_uid=_message_uid(idx, "assistant", msg, text),
                    )

        self.session_archive.append_message(
            session_id,
            "assistant",
            escalation_text,
            message_uid=str(escalation_msg.id),
        )

        state_update: dict[str, Any] = {
            "messages": repair_messages,
            "active_archive_session_id": session_id,
            "archived_message_count": len(messages) + len(repair_messages),
        }
        terminal_node = _resolve_terminal_node(active_bundle.graph)
        if terminal_node is not None:
            await active_bundle.graph.aupdate_state(run_cfg, state_update, as_node=terminal_node)
        else:
            await active_bundle.graph.aupdate_state(run_cfg, state_update)
            await active_bundle.graph.aupdate_state(run_cfg, None, as_node=END)

    async def run_turn(
        self,
        thread_id: str,
        user_input: str,
        *,
        on_event: EventCallback | None = None,
        approval_handler: ApprovalHandler | None = None,
        pinned_skills: list[str] | None = None,
    ) -> TurnCompleted:
        """在指定 `thread_id` 上流式执行一轮对话，内联处理人工审批中断、保护机制与运行记账。

        功能描述：
            1. 前置检查模型凭据就绪，登记 `_active_tasks[thread_id]` 以支持 `/stop` 取消，并按
               `config.loop` 计算 LangGraph `recursion_limit` 与墙钟时间预算 `remaining_budget`；
            2. 在 `loop_guard_turn_scope()` 内循环驱动 `bundle.graph.astream(..., stream_mode=["messages", "updates"])`：
               - `messages` 模式实时把 `AIMessageChunk`/`AIMessage` 文本片段派发为 `TextDelta`；
               - `updates` 模式负责按 `msg.id` 去重累加 Token 与缓存命中数、按 `call_id` 去重派发
                 `ToolCallStart`/`ToolCallResult`，并在恢复校验通过后提交 `pending_approvals`；
               - 每次 `astream` 返回后检查 `state.interrupts`：无中断则结束循环，有中断则调用
                 `resolve_hitl_interrupts` 收集审批决定并以 `Command(resume=...)` 续跑（人工等待
                 审批的时间不计入 `remaining_budget`）；
            3. 捕获熔断、最大迭代、图递归超限或轮次超时时，脱敏说明文本、调用 `_repair_interrupted_turn`
               修复悬空状态，发出 `StatusNotice` 与 `TurnCompleted` 后安全返回；
            4. 捕获 `asyncio.CancelledError` 时在无待处理审批的前提下尽力修复状态、发出取消通知并重新抛出；
               捕获其他异常时脱敏错误信息、发出 `TurnError` 并重新抛出；
            5. `finally` 块清理活动任务登记，并尽力调用 `session_archive.record_run` 记录本次运行的
               耗时、结束原因、Token 与工具调用次数。

        Args:
            thread_id: 目标会话线程 ID。
            user_input: 本轮用户输入文本。
            on_event: 可选事件回调，接收流式文本、工具调用、审批提示、状态通知与终结事件。
            approval_handler: 可选的人工审批回调函数；未提供时高危命令中断将被自动拒绝。
            pinned_skills: 可选的本轮固定注入技能名称列表。

        Returns:
            TurnCompleted: 包含最终回复文本、`run_id`、耗时、`stop_reason` 与工具调用次数的终结事件。

        Raises:
            ModelNotConfiguredError: 模型凭据未配置且无法自动接管就绪 Provider 时抛出。
            asyncio.CancelledError: 轮次被外部取消时在清理后继续向上抛出。
            Exception: 图执行发生未预期异常时，发出 `TurnError` 后继续向上抛出。
        """
        self._ensure_model_configured()
        self._last_undone_prompts.pop(thread_id, None)
        bundle = self.bundle
        current_task = asyncio.current_task()
        if current_task is not None:
            self._active_tasks[thread_id] = current_task

        run_id = uuid.uuid4().hex
        started_at = datetime.now(UTC).isoformat()
        turn_start_mono = time.monotonic()
        stop_reason = "completed"
        error_message: str | None = None
        latency_ms: int | None = None
        input_tokens = 0
        output_tokens = 0
        cache_read_tokens = 0
        tool_calls_count = 0
        seen_usage_msg_ids: set[str] = set()

        recursion_limit = max(1, int(self.config.loop.max_iterations)) * 8 + 16
        remaining_budget: float | None = (
            float(self.config.loop.max_turn_seconds)
            if self.config.loop.max_turn_seconds > 0
            else None
        )

        config: RunnableConfig = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": recursion_limit,
        }
        initial_payload: dict[str, Any] = {"messages": [HumanMessage(content=user_input)]}
        if pinned_skills:
            initial_payload["pinned_skills"] = list(pinned_skills)

        stream_input: Any = initial_payload
        pending_approvals: list[PendingApproval] = []
        streamed_parts: list[str] = []
        last_ai_text = ""
        emitted_tool_calls: set[str] = set()
        emitted_tool_results: set[str] = set()

        try:
            with loop_guard_turn_scope():
                while True:
                    if remaining_budget is not None and remaining_budget <= 0:
                        raise _TurnBudgetTimeoutError(
                            f"Turn exceeded {self.config.loop.max_turn_seconds}s time budget."
                        )
                    segment_start = time.monotonic()
                    try:
                        try:
                            async with asyncio.timeout(remaining_budget) as timeout_ctx:
                                async for mode, chunk in bundle.graph.astream(
                                    stream_input,
                                    config=config,
                                    stream_mode=["messages", "updates"],
                                ):
                                    if mode == "messages":
                                        if not isinstance(chunk, tuple) or len(chunk) != 2:
                                            continue
                                        msg, _meta = chunk
                                        if isinstance(msg, (AIMessageChunk, AIMessage)):
                                            text = extract_text(msg.content)
                                            if text:
                                                streamed_parts.append(text)
                                                await emit_event(on_event, TextDelta(text=text))
                                    elif mode == "updates" and isinstance(chunk, Mapping):
                                        if pending_approvals and any(
                                            k == "HumanInTheLoopMiddleware.after_model"
                                            or k.endswith(".after_model")
                                            or k in ("tools", "model")
                                            for k in chunk
                                        ):
                                            await apply_pending_approvals(
                                                bundle.approval_policy,
                                                pending_approvals,
                                                thread_id,
                                                on_event=on_event,
                                            )

                                        model_update = chunk.get("model")
                                        if isinstance(model_update, Mapping):
                                            for msg in model_update.get("messages") or ():
                                                if not isinstance(msg, AIMessage):
                                                    continue
                                                msg_id = str(getattr(msg, "id", None) or "")
                                                if not msg_id or msg_id not in seen_usage_msg_ids:
                                                    if msg_id:
                                                        seen_usage_msg_ids.add(msg_id)
                                                    in_tok, out_tok, cache_tok = _extract_ai_usage(
                                                        msg
                                                    )
                                                    input_tokens += in_tok
                                                    output_tokens += out_tok
                                                    cache_read_tokens += cache_tok
                                                for tc in getattr(msg, "tool_calls", ()) or ():
                                                    call_id = str(tc.get("id") or "")
                                                    if call_id and call_id in emitted_tool_calls:
                                                        continue
                                                    if call_id:
                                                        emitted_tool_calls.add(call_id)
                                                    tool_calls_count += 1
                                                    await emit_event(
                                                        on_event,
                                                        ToolCallStart(
                                                            name=str(tc.get("name") or ""),
                                                            args=dict(tc.get("args") or {}),
                                                            call_id=call_id,
                                                        ),
                                                    )
                                                ai_text = extract_text(msg.content)
                                                if ai_text:
                                                    last_ai_text = ai_text

                                        for node_name, node_update in chunk.items():
                                            if node_name == "model" or not isinstance(
                                                node_update, Mapping
                                            ):
                                                continue
                                            for msg in node_update.get("messages") or ():
                                                if not isinstance(msg, ToolMessage):
                                                    continue
                                                result_key = str(msg.id or msg.tool_call_id or "")
                                                if (
                                                    result_key
                                                    and result_key in emitted_tool_results
                                                ):
                                                    continue
                                                if result_key:
                                                    emitted_tool_results.add(result_key)
                                                await emit_event(
                                                    on_event,
                                                    ToolCallResult(
                                                        name=str(msg.name or ""),
                                                        content=extract_text(msg.content),
                                                        call_id=str(msg.tool_call_id or ""),
                                                    ),
                                                )
                        except TimeoutError as exc:
                            if timeout_ctx.expired():
                                raise _TurnBudgetTimeoutError(
                                    f"Turn exceeded {self.config.loop.max_turn_seconds}s time budget."
                                ) from exc
                            raise
                    finally:
                        if remaining_budget is not None:
                            remaining_budget = max(
                                0.0, remaining_budget - (time.monotonic() - segment_start)
                            )

                    state = await bundle.graph.aget_state(config)
                    if not state.interrupts:
                        if pending_approvals:
                            await apply_pending_approvals(
                                bundle.approval_policy,
                                pending_approvals,
                                thread_id,
                                on_event=on_event,
                            )
                        break
                    stream_input, pending_approvals = await resolve_hitl_interrupts(
                        state.interrupts,
                        on_event=on_event,
                        approval_handler=approval_handler,
                    )

            final_text = last_ai_text or "".join(streamed_parts)
            latency_ms = max(0, int((time.monotonic() - turn_start_mono) * 1000))
            completed = TurnCompleted(
                thread_id=thread_id,
                final_text=final_text,
                run_id=run_id,
                latency_ms=latency_ms,
                stop_reason=stop_reason,
                tool_calls=tool_calls_count,
            )
            await emit_event(on_event, completed)
            return completed
        except (
            LoopCircuitBreakerError,
            LoopIterationLimitError,
            GraphRecursionError,
            _TurnBudgetTimeoutError,
        ) as exc:
            if isinstance(exc, LoopCircuitBreakerError):
                stop_reason = "circuit_breaker"
                error_message = str(exc)
                escalation_text = (
                    f"Stopped: tool '{exc.tool_name}' failed {exc.failure_count} consecutive "
                    f"times ({exc.last_error}). Please review the error or provide guidance "
                    "to continue."
                )
            elif isinstance(exc, (LoopIterationLimitError, GraphRecursionError)):
                stop_reason = "max_iterations"
                error_message = str(exc)
                escalation_text = (
                    f"Stopped: reached the maximum iteration limit "
                    f"({self.config.loop.max_iterations} iterations). "
                    "Send a follow-up message to continue."
                )
            else:
                stop_reason = "timeout"
                error_message = (
                    str(exc) or f"Turn exceeded {self.config.loop.max_turn_seconds}s time budget."
                )
                escalation_text = (
                    f"Stopped: turn exceeded the time budget "
                    f"({self.config.loop.max_turn_seconds}s). "
                    "Send a follow-up message to continue."
                )
            escalation_text = redact_secrets(escalation_text)
            await self._repair_interrupted_turn(
                thread_id, escalation_text, stop_reason, bundle=bundle
            )
            await emit_event(on_event, StatusNotice(message=escalation_text))
            latency_ms = max(0, int((time.monotonic() - turn_start_mono) * 1000))
            completed = TurnCompleted(
                thread_id=thread_id,
                final_text=escalation_text,
                run_id=run_id,
                latency_ms=latency_ms,
                stop_reason=stop_reason,
                tool_calls=tool_calls_count,
            )
            await emit_event(on_event, completed)
            return completed
        except asyncio.CancelledError:
            stop_reason = "cancelled"
            error_message = "Turn cancelled."
            try:
                cur_state = await asyncio.shield(bundle.graph.aget_state(config))
                if not cur_state.interrupts:
                    await asyncio.shield(
                        self._repair_interrupted_turn(
                            thread_id, "Turn cancelled.", "cancelled", bundle=bundle
                        )
                    )
            except Exception as repair_exc:  # noqa: BLE001
                logger.debug("Cancelled-turn repair skipped: %s", repair_exc)
            await emit_event(on_event, StatusNotice(message="Turn cancelled."))
            raise
        except Exception as exc:
            stop_reason = "error"
            safe_error = redact_secrets(str(exc))
            error_message = safe_error
            await emit_event(on_event, TurnError(error=safe_error))
            raise
        finally:
            if self._active_tasks.get(thread_id) is current_task:
                self._active_tasks.pop(thread_id, None)
            ended_at = datetime.now(UTC).isoformat()
            final_latency_ms = (
                latency_ms
                if latency_ms is not None
                else max(0, int((time.monotonic() - turn_start_mono) * 1000))
            )
            try:
                active_session = self.session_archive.get_active_session_for_thread(thread_id)
                self.session_archive.record_run(
                    run_id,
                    thread_id,
                    session_id=active_session.session_id if active_session is not None else None,
                    source=self._source,
                    model=self.current_model_name(),
                    started_at=started_at,
                    ended_at=ended_at,
                    latency_ms=final_latency_ms,
                    stop_reason=stop_reason,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cache_read_tokens=cache_read_tokens,
                    tool_calls=tool_calls_count,
                    error_message=error_message,
                )
            except Exception as rec_exc:  # noqa: BLE001
                logger.warning("Failed to record run telemetry for %s: %s", thread_id, rec_exc)

    async def undo_last_turn(self, thread_id: str) -> str:
        """基于检查点历史回退 `thread_id` 的上一轮对话，并缓存被撤销提问供后续 `/retry` 使用。

        Args:
            thread_id: 目标会话线程 ID。

        Returns:
            str: 面向用户的中文回退结果提示。
        """
        msg, undone_prompt = await undo_last_turn_on_graph(
            self.bundle.graph, self.session_archive, thread_id
        )
        if undone_prompt is not None:
            self._last_undone_prompts[thread_id] = undone_prompt
        return msg

    async def retry_last_turn(self, thread_id: str) -> tuple[str, str | None]:
        """获取待重跑的上一轮提问：若刚执行过 `/undo` 直接取出缓存，否则先回退再返回原提问。

        Args:
            thread_id: 目标会话线程 ID。

        Returns:
            tuple[str, str | None]: `(结果提示文本, 待重新发送的用户原提问)`；无可重试轮次时
                第二项为 `None`。
        """
        pending = self._last_undone_prompts.pop(thread_id, None)
        if pending is not None:
            return f"Retrying last turn: {pending}", pending
        msg, prompt = await undo_last_turn_on_graph(
            self.bundle.graph, self.session_archive, thread_id
        )
        if prompt is None:
            return "Nothing to retry.", None
        return msg, prompt

    async def compress_thread(self, thread_id: str, *, focus: str | None = None) -> str:
        """主动压缩 `thread_id` 的历史对话、更新 `_summarization_event` 并切分归档分段。

        Args:
            thread_id: 目标会话线程 ID。
            focus: 可选的压缩聚焦要求说明。

        Returns:
            str: 描述压缩效果与新归档分段编号的中文结果文本。
        """
        return await compress_thread_on_graph(
            self.bundle.graph,
            self.session_archive,
            self.config,
            self._model_override,
            self.current_model_name(),
            thread_id,
            focus=focus,
        )

    async def inspect_context(self, thread_id: str) -> dict[str, Any]:
        """统计并返回 `thread_id` 当前上下文窗口的消息数、Token 估算、记忆与技能占用拆解。

        功能描述：
            读取当前图状态中的 `messages`、`_summarization_event` 与 `pinned_skills`，结合
            `_effective_messages_for_summary` 区分总消息数与当前有效消息数，并读取 `MEMORY.md`、
            `USER.md` 字符数及可用技能数量，供 `/context` 命令或前端面板展示。

        Args:
            thread_id: 目标会话线程 ID。

        Returns:
            dict[str, Any]: 包含消息计数、`approx_tokens`、`has_summary`、记忆占用与自动压缩阈值等
                字段的结构化字典。
        """
        from langchain_core.messages.utils import count_tokens_approximately

        from luban.runtime._state_ops import _effective_messages_for_summary

        run_cfg: RunnableConfig = {"configurable": {"thread_id": thread_id}}
        state = await self.bundle.graph.aget_state(run_cfg)
        values = state.values if isinstance(state.values, Mapping) else {}
        messages = list(values.get("messages") or [])
        raw_prev = values.get("_summarization_event")
        prev_event = raw_prev if isinstance(raw_prev, Mapping) else None
        effective, _ = (
            _effective_messages_for_summary(messages, prev_event) if messages else ([], False)
        )
        pinned = list(values.get("pinned_skills") or [])

        mem_store = self.bundle.memory_store
        mem_entries = mem_store.read_entries("memory")
        user_entries = mem_store.read_entries("user")
        mem_chars = len("\n".join(mem_entries))
        user_chars = len("\n".join(user_entries))

        return {
            "thread_id": thread_id,
            "total_messages": len(messages),
            "effective_messages": len(effective),
            "approx_tokens": count_tokens_approximately(effective) if effective else 0,
            "has_summary": prev_event is not None,
            "pinned_skills": pinned,
            "skills_count": len(self.discover_skills()),
            "memory_entries": len(mem_entries),
            "memory_chars": mem_chars,
            "memory_limit": self.config.memory.memory_char_limit,
            "user_entries": len(user_entries),
            "user_chars": user_chars,
            "user_limit": self.config.memory.user_char_limit,
            "auto_compact_threshold": self.config.context.auto_compact_threshold,
        }


__all__ = ["AgentSessionRuntime"]
