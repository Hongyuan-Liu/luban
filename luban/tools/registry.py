"""工具集注册中心 `ToolsetRegistry`、依赖上下文与默认工具目录定义。

本模块为 Luban 提供统一的工具注册与装配入口：每个内置或扩展工具通过声明式对象 `ToolSpec`
归属到指定工具集（`learning`、`web`、`mcp` 等），并可附带配置前置检查函数 `check_fn`。
运行时通过 `ToolsetRegistry.build_tools` 根据已启用的工具集列表（自动将 `full` 展开为全部
具体工具集，并兼容忽略旧版配置中的 `core`、`automation` 名称）与 `check_fn` 结果筛选并实例化
工具，同时按工具名称去重并支持追加 `extra_tools`。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.tools import BaseTool

from luban.config import LubanConfig
from luban.memory import CuratedMemoryStore
from luban.skills import SkillManager
from luban.storage import SessionArchive
from luban.tools.memory_tool import create_memory_tool
from luban.tools.session_search_tool import create_session_search_tool
from luban.tools.skill_manage_tool import create_skill_manage_tool
from luban.tools.web_tools import create_web_fetch_tool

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
    """单个内置或扩展工具的声明式注册描述。

    Attributes:
        name: 工具唯一注册名称，需与工厂生成的工具名保持一致。
        toolset: 所属工具集名称，必须存在于 `TOOLSETS` 中。
        description: 面向目录展示的简短英文说明，供 `describe_catalog` 输出。
        factory: 接收 `ToolContext` 并返回 `BaseTool` 实例的工厂函数。
        check_fn: 可选的配置级可用性检查函数；返回 `False` 时即使工具集已启用也会跳过该工具。
    """

    name: str
    toolset: str
    description: str
    factory: Callable[[ToolContext], BaseTool]
    check_fn: Callable[[LubanConfig], bool] | None = None


@dataclass(slots=True)
class ToolContext:
    """构建工具实例时传入工厂函数的共享依赖集合。

    Attributes:
        config: 当前应用的 `LubanConfig` 配置对象。
        memory_store: 供 `memory` 工具使用的 `CuratedMemoryStore` 实例。
        skill_manager: 供 `skill_manage` 工具使用的 `SkillManager` 实例。
        session_archive: 供 `session_search` 工具使用的 `SessionArchive` 实例。
        current_thread_id: 可选的当前会话 `thread_id`，作为运行时未传入配置时的默认回退值。
    """

    config: LubanConfig
    memory_store: CuratedMemoryStore
    skill_manager: SkillManager
    session_archive: SessionArchive
    current_thread_id: str | None = None


class ToolsetRegistry:
    """管理工具规格注册、工具集名称展开、前置检查与按需装配的注册表。

    Attributes:
        _specs: 按工具名称索引的 `ToolSpec` 注册字典，保持注册顺序。
    """

    def __init__(self) -> None:
        """初始化空的工具注册表。"""
        self._specs: dict[str, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        """注册或按名称覆盖一个 `ToolSpec` 条目。

        Args:
            spec: 待注册的工具规格对象，其 `toolset` 必须已在 `TOOLSETS` 中定义。

        Raises:
            ValueError: 当 `spec.toolset` 不在 `TOOLSETS` 中时抛出。
        """
        if spec.toolset not in TOOLSETS:
            raise ValueError(f"Unknown toolset {spec.toolset!r} for tool {spec.name!r}.")
        self._specs[spec.name] = spec

    def resolve_toolset_names(self, enabled: Sequence[str]) -> set[str]:
        """将配置中的工具集名称列表展开为具体工具集集合。

        功能描述:
            自动忽略旧版遗留名称（`_LEGACY_IGNORED_TOOLSETS` 中的 `core`、`automation`），
            遇到别名 `full` 时展开为 `_CONCRETE_TOOLSETS` 中的全部具体工具集名称。

        Args:
            enabled: 请求启用的工具集名称序列。

        Returns:
            展开并去重后的具体工具集名称集合。

        Raises:
            ValueError: 当序列中出现既非旧版忽略项也不在 `TOOLSETS` 中的未知名称时抛出。
        """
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
        """按已启用工具集与 `check_fn` 条件实例化工具列表，并合并去重 `extra_tools`。

        功能描述:
            先确定生效的工具集集合（优先使用 `enabled_toolsets`，未传时读取
            `ctx.config.toolsets.enabled`），随后遍历已注册的 `ToolSpec`，依次过滤
            所属工具集与 `check_fn(ctx.config)`，调用工厂创建实例并按 `tool.name` 去重；
            最后将尚未重名的 `extra_tools` 追加到结果末尾。

        Args:
            ctx: 包含配置与各领域存储依赖的 `ToolContext` 对象。
            enabled_toolsets: 可选的工具集覆盖列表；为 `None` 时使用 `ctx.config.toolsets.enabled`。
            extra_tools: 额外附带的外部工具（例如 MCP 加载的工具），若与已有工具同名则跳过。

        Returns:
            按注册顺序及 `extra_tools` 顺序排列的去重 `BaseTool` 列表。
        """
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

    def describe_catalog(self, config: LubanConfig) -> list[dict[str, Any]]:
        """生成所有已注册工具的可用性与启用状态目录。

        功能描述:
            对每个已注册的 `ToolSpec` 分别计算 `available`（`check_fn` 为空或返回 `True`）
            与 `enabled`（可用且所属工具集在当前配置中已启用），供 CLI 或 Web 界面展示。

        Args:
            config: 用于评估工具集开关与 `check_fn` 的 `LubanConfig` 配置对象。

        Returns:
            由字典构成的列表，每项包含 `name`、`toolset`、`description`、`available`
            和 `enabled` 五个字段。
        """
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
    """创建并预注册全部 Luban 内置领域工具的 `ToolsetRegistry`。

    功能描述:
        依次注册 `learning` 工具集下的 `memory`（受 `cfg.memory.enabled` 控制）、
        `skill_manage`、`session_search`，以及 `web` 工具集下的 `web_fetch`。

    Returns:
        已完成全部内置工具注册的 `ToolsetRegistry` 实例。
    """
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
