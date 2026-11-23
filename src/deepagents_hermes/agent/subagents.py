"""Declarative DeepAgents SubAgent builders (`researcher` isolated + optional `worker` fork)."""

from __future__ import annotations

from collections.abc import Sequence

from deepagents import SubAgent
from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain_core.language_models.chat_models import BaseChatModel

from deepagents_hermes.tools import ToolContext, build_default_registry

_READ_ONLY_FILESYSTEM_TOOLS = ["ls", "read_file", "glob", "grep"]
_RESEARCHER_DOMAIN_TOOLS = frozenset({"session_search", "web_fetch"})


def build_default_subagents(
    ctx: ToolContext,
    *,
    model: BaseChatModel,
    backend: BackendProtocol | None = None,
    enabled_toolsets: Sequence[str] | None = None,
    enable_fork_worker: bool = False,
) -> list[SubAgent]:
    """Construct the default isolated `researcher` and optional forked `worker` subagents."""
    registry = build_default_registry()
    available_tools = registry.build_tools(ctx, enabled_toolsets=enabled_toolsets)
    researcher_tools = [tool for tool in available_tools if tool.name in _RESEARCHER_DOMAIN_TOOLS]

    researcher: SubAgent = {
        "name": "researcher",
        "description": (
            "Isolated read-only researcher for inspecting workspace files, "
            "searching archived sessions, and fetching public web pages."
        ),
        "system_prompt": (
            "You are a focused read-only research subagent. Investigate the workspace, "
            "archived sessions, and public documentation as requested, and return concise, "
            "cited findings without modifying files or running shell commands."
        ),
        "tools": researcher_tools,
        "model": model,
        "mode": "isolated",
    }
    if backend is not None:
        researcher["middleware"] = [
            FilesystemMiddleware(backend=backend, tools=list(_READ_ONLY_FILESYSTEM_TOOLS))
        ]

    subagents: list[SubAgent] = [researcher]
    if enable_fork_worker:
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
        subagents.append(worker)

    return subagents
