"""Declarative DeepAgents SubAgent builders (`general-purpose`, `researcher`, optional `worker`)."""

from __future__ import annotations

from collections.abc import Sequence

from deepagents import SubAgent
from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from langchain.agents.middleware import AgentMiddleware, ModelFallbackMiddleware
from langchain_core.language_models.chat_models import BaseChatModel

from deepagents_hermes.middleware import CommandDenyMiddleware, HermesSkillsMiddleware
from deepagents_hermes.security import ApprovalPolicy
from deepagents_hermes.tools import ToolContext, build_default_registry

_READ_ONLY_FILESYSTEM_TOOLS = ["ls", "read_file", "glob", "grep"]
_RESEARCHER_DOMAIN_TOOLS = frozenset({"session_search", "web_fetch"})


class _BackendAwareFilesystemMiddleware(FilesystemMiddleware):
    """`FilesystemMiddleware` supporting late `BackendConsumer.bind_backend` injection."""

    @property
    def name(self) -> str:
        """Preserve the stock `FilesystemMiddleware` slot name for in-place replacement."""
        return "FilesystemMiddleware"

    def bind_backend(self, backend: BackendProtocol) -> None:
        """Reinitialize against the parent agent's backend before subagent compilation."""
        self._glob_executor.shutdown(wait=False)
        tools = list(self._enabled_tools) if self._enabled_tools is not None else None
        perms = list(self._permissions) if self._permissions else None
        super().__init__(backend=backend, tools=tools, permissions=perms)


def _build_read_only_fs_middleware(backend: BackendProtocol | None) -> FilesystemMiddleware:
    if backend is not None:
        return FilesystemMiddleware(
            backend=backend,
            tools=list(_READ_ONLY_FILESYSTEM_TOOLS),
        )
    return _BackendAwareFilesystemMiddleware(tools=list(_READ_ONLY_FILESYSTEM_TOOLS))


def build_general_purpose_subagent(
    *,
    model: BaseChatModel,
    backend: BackendProtocol,
    skill_sources: Sequence[str],
    approval_policy: ApprovalPolicy,
    disabled_skills: Sequence[str] = (),
    read_only_backend: bool = False,
    fallback_models: Sequence[BaseChatModel] = (),
) -> SubAgent:
    """Build explicit `general-purpose` subagent inheriting Hermes security & skill policies."""
    gp_middleware: list[AgentMiddleware] = [
        HermesSkillsMiddleware(
            backend=backend,
            sources=list(skill_sources),
            disabled_skills=list(disabled_skills),
        )
    ]
    if read_only_backend:
        gp_middleware.append(_build_read_only_fs_middleware(backend))
    if approval_policy.approval_mode == "deny_dangerous":
        gp_middleware.append(CommandDenyMiddleware(approval_policy))
    if fallback_models:
        gp_middleware.append(ModelFallbackMiddleware(fallback_models[0], *fallback_models[1:]))

    spec: SubAgent = {
        "name": GENERAL_PURPOSE_SUBAGENT["name"],
        "description": GENERAL_PURPOSE_SUBAGENT["description"],
        "system_prompt": GENERAL_PURPOSE_SUBAGENT["system_prompt"],
        "model": model,
        "skills": list(skill_sources),
        "middleware": gp_middleware,
        "mode": "isolated",
    }
    if (interrupt_on := approval_policy.to_interrupt_on()) is not None:
        spec["interrupt_on"] = interrupt_on
    return spec


def build_default_subagents(
    ctx: ToolContext,
    *,
    model: BaseChatModel,
    backend: BackendProtocol | None = None,
    enabled_toolsets: Sequence[str] | None = None,
    approval_policy: ApprovalPolicy | None = None,
    enable_fork_worker: bool = False,
) -> list[SubAgent]:
    """Construct the default isolated `researcher` and optional forked `worker` subagents."""
    registry = build_default_registry()
    available_tools = registry.build_tools(ctx, enabled_toolsets=enabled_toolsets)
    researcher_tools = [tool for tool in available_tools if tool.name in _RESEARCHER_DOMAIN_TOOLS]

    researcher: SubAgent = {
        "name": "researcher",
        "description": (
            "Isolated read-only researcher for broad, independent multi-source research "
            "(archived session history or public web docs). Do NOT use for routine local "
            "code reading, single-repo debugging, or looking up upstream PRs when working "
            "directly in a local repository."
        ),
        "system_prompt": (
            "You are a focused read-only research subagent. Investigate the workspace, "
            "archived sessions, and public documentation as requested, and return concise, "
            "cited findings without modifying files or running shell commands."
        ),
        "tools": researcher_tools,
        "model": model,
        "middleware": [_build_read_only_fs_middleware(backend)],
        "mode": "isolated",
    }

    subagents: list[SubAgent] = [researcher]
    if enable_fork_worker:
        worker_middleware: list[AgentMiddleware] = []
        if approval_policy is not None and approval_policy.approval_mode == "deny_dangerous":
            worker_middleware.append(CommandDenyMiddleware(approval_policy))
        worker: SubAgent = {
            "name": "worker",
            "description": (
                "Forked subagent inheriting the parent's conversation context to execute "
                "focused subtasks while reusing the parent's cached prompt prefix."
            ),
            "system_prompt": (
                "Execute the delegated subtask using the inherited conversation context "
                "and report concise results and verification evidence."
            ),
            "model": model,
            "mode": "fork",
        }
        if worker_middleware:
            worker["middleware"] = worker_middleware
        if (
            approval_policy is not None
            and (interrupt_on := approval_policy.to_interrupt_on()) is not None
        ):
            worker["interrupt_on"] = interrupt_on
        subagents.append(worker)

    return subagents
