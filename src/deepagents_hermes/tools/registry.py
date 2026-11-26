"""Narrow-waist `ToolsetRegistry` with `check_fn` gating and built-in catalog."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import BaseTool

from deepagents_hermes.config import HermesConfig
from deepagents_hermes.memory import CuratedMemoryStore
from deepagents_hermes.skills import SkillManager
from deepagents_hermes.storage import SessionArchive
from deepagents_hermes.tools.memory_tool import create_memory_tool
from deepagents_hermes.tools.session_search_tool import create_session_search_tool
from deepagents_hermes.tools.skill_manage_tool import create_skill_manage_tool
from deepagents_hermes.tools.web_tools import create_web_fetch_tool

TOOLSETS: dict[str, str] = {
    "learning": "Persistent self-evolution tools (memory, skill_manage, session_search).",
    "web": "SSRF-guarded public web retrieval tools (web_fetch).",
    "mcp": "External MCP server tools.",
    "full": "All built-in and MCP toolsets.",
}

_CONCRETE_TOOLSETS = frozenset({"learning", "web", "mcp"})
_LEGACY_IGNORED_TOOLSETS = frozenset({"core", "automation"})


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """Declarative registration entry for a built-in or extension tool."""

    name: str
    toolset: str
    description: str
    factory: Callable[[ToolContext], BaseTool]
    check_fn: Callable[[HermesConfig], bool] | None = None


@dataclass(slots=True)
class ToolContext:
    """Dependency bundle passed to tool factories during registry construction."""

    config: HermesConfig
    memory_store: CuratedMemoryStore
    skill_manager: SkillManager
    session_archive: SessionArchive
    current_thread_id: str | None = None


class ToolsetRegistry:
    """Registry managing toolsets and `check_fn` availability gates."""

    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        """Register or replace a `ToolSpec` by name."""
        if spec.toolset not in TOOLSETS:
            raise ValueError(f"Unknown toolset {spec.toolset!r} for tool {spec.name!r}.")
        self._specs[spec.name] = spec

    def resolve_toolset_names(self, enabled: Sequence[str]) -> set[str]:
        """Expand alias toolset (`full`) into concrete toolset names."""
        resolved: set[str] = set()
        for name in enabled:
            if name in _LEGACY_IGNORED_TOOLSETS:
                continue
            if name not in TOOLSETS:
                raise ValueError(f"Unknown toolset {name!r}.")
            if name == "full":
                resolved.update(_CONCRETE_TOOLSETS)
            else:
                resolved.add(name)
        return resolved

    def build_tools(
        self,
        ctx: ToolContext,
        *,
        enabled_toolsets: Sequence[str] | None = None,
        extra_tools: Sequence[BaseTool] = (),
    ) -> list[BaseTool]:
        """Instantiate enabled tools matching `enabled_toolsets` and `check_fn` gates."""
        requested = (
            list(enabled_toolsets)
            if enabled_toolsets is not None
            else list(ctx.config.toolsets.enabled)
        )
        active_toolsets = self.resolve_toolset_names(requested)

        tools: list[BaseTool] = []
        seen_names: set[str] = set()
        for spec in self._specs.values():
            if spec.toolset not in active_toolsets:
                continue
            if spec.check_fn is not None and not spec.check_fn(ctx.config):
                continue
            built = spec.factory(ctx)
            if built.name not in seen_names:
                tools.append(built)
                seen_names.add(built.name)

        for extra in extra_tools:
            if extra.name not in seen_names:
                tools.append(extra)
                seen_names.add(extra.name)

        return tools

    def describe_catalog(self, config: HermesConfig) -> list[dict[str, Any]]:
        """Return structured availability metadata for all registered tools."""
        active_toolsets = self.resolve_toolset_names(config.toolsets.enabled)
        catalog: list[dict[str, Any]] = []
        for spec in self._specs.values():
            available = spec.check_fn is None or spec.check_fn(config)
            catalog.append(
                {
                    "name": spec.name,
                    "toolset": spec.toolset,
                    "description": spec.description,
                    "available": available,
                    "enabled": available and spec.toolset in active_toolsets,
                }
            )
        return catalog


def build_default_registry() -> ToolsetRegistry:
    """Create a `ToolsetRegistry` pre-populated with all built-in Hermes domain tools."""
    registry = ToolsetRegistry()
    registry.register(
        ToolSpec(
            name="memory",
            toolset="learning",
            description="Manage curated MEMORY.md and USER.md entries.",
            factory=lambda ctx: create_memory_tool(ctx.memory_store),
            check_fn=lambda cfg: cfg.memory.enabled,
        )
    )
    registry.register(
        ToolSpec(
            name="skill_manage",
            toolset="learning",
            description="Create, edit, patch, read, and manage reusable skills.",
            factory=lambda ctx: create_skill_manage_tool(ctx.skill_manager),
        )
    )
    registry.register(
        ToolSpec(
            name="session_search",
            toolset="learning",
            description="Search, browse, and scroll archived conversation transcripts.",
            factory=lambda ctx: create_session_search_tool(
                ctx.session_archive,
                current_thread_id=ctx.current_thread_id,
            ),
        )
    )
    registry.register(
        ToolSpec(
            name="web_fetch",
            toolset="web",
            description="Fetch public HTTP/HTTPS web pages with SSRF protection.",
            factory=lambda ctx: create_web_fetch_tool(),
        )
    )
    return registry
