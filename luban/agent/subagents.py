"""Declarative DeepAgents SubAgent builders (`general-purpose`, `researcher`, `reviewer`, optional `worker`)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from deepagents import SubAgent
from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.filesystem import FilesystemMiddleware
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT
from langchain.agents.middleware import AgentMiddleware, ModelFallbackMiddleware
from langchain_core.language_models.chat_models import BaseChatModel

from luban.middleware import CommandDenyMiddleware, LoopGuardMiddleware, LubanSkillsMiddleware
from luban.security import ApprovalPolicy
from luban.tools import ToolContext, build_default_registry
from luban.tools.git_readonly_tool import create_git_inspect_tool

_READ_ONLY_FILESYSTEM_TOOLS = ["ls", "read_file", "glob", "grep"]
_RESEARCHER_DOMAIN_TOOLS = frozenset({"session_search", "web_fetch"})

_REVIEWER_SYSTEM_PROMPT = (
    "# Role\n"
    "You are an independent read-only code reviewer running in a clean, isolated context. "
    "You did not produce this work and MUST NOT defend the main agent's decisions.\n\n"
    "# Review Procedure\n"
    "1. Inspect the actual workspace changes and relevant files directly using `git_inspect` "
    "and read-only file tools (`ls`, `read_file`, `glob`, `grep`).\n"
    "2. Independently evaluate every requirement and acceptance criterion.\n"
    "3. Cite concrete `file:line` evidence for every claim and finding.\n"
    "4. Identify missing requirements, bugs, edge cases, regressions, and unintended side effects.\n"
    "5. Strictly separate **Blocking Issues** from **Non-blocking Suggestions**.\n"
    "6. Strictly read-only: NEVER attempt to modify files or run shell commands.\n\n"
    "# Output Format\n"
    "- **Verdict:** `PASS` | `REVISE` | `UNCERTAIN`\n"
    "- **Blocking Issues:** bullet list with `file:line` evidence (or `None`)\n"
    "- **Non-blocking Suggestions:** bullet list with `file:line` evidence (or `None`)\n"
    "- **Evidence Checked:** concise list of files/diffs inspected"
)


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
    max_consecutive_tool_failures: int = 3,
) -> SubAgent:
    """Build explicit `general-purpose` subagent inheriting Luban security & skill policies."""
    gp_middleware: list[AgentMiddleware] = [
        LubanSkillsMiddleware(
            backend=backend,
            sources=list(skill_sources),
            disabled_skills=list(disabled_skills),
        ),
        LoopGuardMiddleware(
            max_consecutive_failures=max_consecutive_tool_failures,
            raise_on_trip=False,
        ),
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
    workspace_dir: Path | None = None,
    max_consecutive_tool_failures: int = 3,
) -> list[SubAgent]:
    """Construct the default isolated `researcher`, `reviewer`, and optional forked `worker` subagents."""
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
        "middleware": [
            _build_read_only_fs_middleware(backend),
            LoopGuardMiddleware(
                max_consecutive_failures=max_consecutive_tool_failures,
                raise_on_trip=False,
            ),
        ],
        "mode": "isolated",
    }

    reviewer_tools = [create_git_inspect_tool(workspace_dir)] if workspace_dir is not None else []
    reviewer: SubAgent = {
        "name": "reviewer",
        "description": (
            "Independent read-only code reviewer running in an isolated context to inspect "
            "git status/diffs/log and workspace files against acceptance criteria, reporting "
            "blocking issues, non-blocking suggestions, and a PASS/REVISE/UNCERTAIN verdict."
        ),
        "system_prompt": _REVIEWER_SYSTEM_PROMPT,
        "tools": reviewer_tools,
        "model": model,
        "middleware": [
            _build_read_only_fs_middleware(backend),
            LoopGuardMiddleware(
                max_consecutive_failures=max_consecutive_tool_failures,
                raise_on_trip=False,
            ),
        ],
        "mode": "isolated",
    }

    subagents: list[SubAgent] = [researcher, reviewer]
    if enable_fork_worker:
        worker_middleware: list[AgentMiddleware] = [
            LoopGuardMiddleware(
                max_consecutive_failures=max_consecutive_tool_failures,
                raise_on_trip=False,
            )
        ]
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
            "middleware": worker_middleware,
            "mode": "fork",
        }
        if (
            approval_policy is not None
            and (interrupt_on := approval_policy.to_interrupt_on()) is not None
        ):
            worker["interrupt_on"] = interrupt_on
        subagents.append(worker)

    return subagents
