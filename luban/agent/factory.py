"""Top-level `build_luban_agent` factory assembling the DeepAgents stack."""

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

_LUBAN_BASE_SYSTEM_PROMPT = (
    "You are Luban (鲁班), a helpful, accurate, and security-conscious coding and research assistant.\n\n"
    "Tool & Execution Guidelines:\n"
    "- File tools (`ls`, `read_file`, `edit_file`, `write_file`, `glob`, `grep`) use virtual paths "
    "rooted at `/` (the current workspace root), while `execute` runs shell commands in the workspace directory.\n"
    "- `grep` supports full regular expressions (e.g. `foo|bar`, `def .*\\(`) as well as literal text.\n"
    "- For local coding, debugging, and targeted file edits, inspect and modify files directly rather than "
    "spawning subagents; only delegate to subagents for broad, independent multi-source research."
)


class _DisabledSubAgentMiddleware(AgentMiddleware[Any, Any, Any]):
    """No-op replacement for stock `SubAgentMiddleware` when `subagents_enabled=False`."""

    @property
    def name(self) -> str:
        return "SubAgentMiddleware"


@dataclass(slots=True)
class LubanAgentBundle:
    """Compiled agent graph paired with its domain services and composite backend."""

    graph: CompiledStateGraph[Any, Any, Any, Any]
    backend: CompositeBackend
    memory_store: CuratedMemoryStore
    skill_manager: SkillManager
    approval_policy: ApprovalPolicy
    session_archive: SessionArchive
    model_configured: bool = True
    unconfigured_reason: str | None = None


def _resolve_model_label(active_model: BaseChatModel, config: LubanConfig, passed: bool) -> str:
    if not passed:
        return config.model.primary
    return str(
        getattr(active_model, "model_name", None)
        or getattr(active_model, "model", None)
        or config.model.primary
    )


def _build_summarization_middleware(
    model: BaseChatModel,
    backend: CompositeBackend,
    auto_compact_threshold: float,
) -> SummarizationMiddleware:
    """Create `SummarizationMiddleware` (slot `'SummarizationMiddleware'`) wired to config."""
    defaults = compute_summarization_defaults(model)
    has_profile = isinstance(model.profile, Mapping) and isinstance(
        model.profile.get("max_input_tokens"), int
    )
    if has_profile:
        trigger: Any = ("fraction", auto_compact_threshold)
        truncate_args: Any = {
            **(defaults["truncate_args_settings"] or {}),
            "trigger": ("fraction", auto_compact_threshold),
        }
    else:
        trigger = ("tokens", max(1, int(200_000 * auto_compact_threshold)))
        truncate_args = defaults["truncate_args_settings"]
    return SummarizationMiddleware(
        model=model,
        backend=backend,
        trigger=trigger,
        keep=defaults["keep"],
        trim_tokens_to_summarize=None,
        truncate_args_settings=truncate_args,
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
    """Assemble a complete Luban `CompiledStateGraph` via `deepagents.create_deep_agent()`."""
    paths.ensure_dirs()

    memory_store = CuratedMemoryStore(
        paths.memories_dir,
        memory_char_limit=config.memory.memory_char_limit,
        user_char_limit=config.memory.user_char_limit,
    )
    skill_manager = SkillManager(
        paths.skills_dir,
        guard_agent_created=config.skills.guard_agent_created,
    )
    archive = session_archive if session_archive is not None else SessionArchive(paths.archive_db)

    security_cfg = (
        config.security
        if approval_mode_override is None
        else config.security.model_copy(update={"approval_mode": approval_mode_override})
    )
    approval_policy = ApprovalPolicy(security_cfg, paths=paths)

    backend, permissions = build_luban_backend(
        workspace_dir,
        paths,
        shell_timeout=config.shell_timeout,
        read_only=read_only_backend,
    )
    skill_sources = mount_extra_skill_dirs(backend, permissions, config.skills.extra_dirs)

    candidate_model = (
        model
        if model is not None
        else create_chat_model(config.model, allow_unconfigured=allow_unconfigured_model)
    )
    active_model, fallback_models = unwrap_chat_model(candidate_model)
    model_configured = not isinstance(active_model, UnconfiguredChatModel)
    unconfigured_reason = (
        active_model.reason if isinstance(active_model, UnconfiguredChatModel) else None
    )
    model_label = _resolve_model_label(active_model, config, passed=model is not None)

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
    if config.toolsets.subagents_enabled:
        subagents = [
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

    middlewares: list[AgentMiddleware[Any, Any, Any]] = [
        _build_summarization_middleware(
            active_model,
            backend,
            config.context.auto_compact_threshold,
        )
    ]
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
    if not config.toolsets.subagents_enabled:
        middlewares.append(_DisabledSubAgentMiddleware())
    middlewares.append(
        LubanContextMiddleware(
            paths=paths,
            workspace_dir=workspace_dir,
            max_file_chars=config.context.max_file_chars,
        )
    )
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
    middlewares.append(
        SessionArchiveMiddleware(
            archive,
            source=source,
            model_name=model_label,
            workspace_dir=str(workspace_dir.resolve()),
        )
    )
    middlewares.append(
        LoopGuardMiddleware(
            max_consecutive_failures=config.loop.max_consecutive_tool_failures,
            raise_on_trip=True,
            max_iterations=config.loop.max_iterations,
        )
    )
    if approval_policy.approval_mode == "deny_dangerous":
        middlewares.append(CommandDenyMiddleware(approval_policy))
    if fallback_models:
        middlewares.append(ModelFallbackMiddleware(fallback_models[0], *fallback_models[1:]))

    # Keep `name="SkillsMiddleware"` so create_deep_agent replaces the stock slot in-place.
    middlewares.append(
        LubanSkillsMiddleware(
            backend=backend,
            sources=skill_sources,
            disabled_skills=config.skills.disabled,
        )
    )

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
