"""可选的外部 MCP 服务器工具加载模块。

本模块对 `langchain-mcp-adapters` 的 `MultiServerMCPClient` 做轻量封装，负责将 Luban
配置中的 `MCPServerConfig` 映射转换为客户端连接字典，并按工具集开关按需加载外部工具。
核心设计包括：通过 `build_mcp_connections` 校验并过滤已启用的 `stdio`、`streamable_http`
与 `sse` 连接配置；通过 `MCPLoader` 异步上下文管理器统一封装工具拉取；通过 `open_mcp_tools`
在未配置 `mcp_servers` 或未启用 `mcp`/`full` 工具集时直接返回空列表，避免无谓的外部连接开销。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from types import TracebackType
from typing import Any, Self

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

from luban.config import LubanConfig, MCPServerConfig


def build_mcp_connections(servers: Mapping[str, MCPServerConfig]) -> dict[str, dict[str, Any]]:
    """将已启用的 `MCPServerConfig` 映射转换为 `MultiServerMCPClient` 所需的连接配置字典。

    功能描述:
        遍历 `servers`，跳过 `enabled=False` 的条目；对 `stdio` 传输校验 `command` 并组装
        `args` 与可选 `env`，对 `streamable_http` 与 `sse` 传输校验 `url` 并组装可选
        `headers`。

    Args:
        servers: 以服务器名称为键、`MCPServerConfig` 为值的配置映射。

    Returns:
        可直接传入 `MultiServerMCPClient` 的连接配置字典，键为已启用的服务器名称。

    Raises:
        ValueError: 当 `stdio` 缺少 `command`、`streamable_http`/`sse` 缺少 `url`，
            或配置了不支持的 `transport` 类型时抛出。
    """
    connections: dict[str, dict[str, Any]] = {}
    for name, cfg in servers.items():
        if not cfg.enabled:
            continue
        if cfg.transport == "stdio":
            if not cfg.command:
                raise ValueError(f"MCP server {name!r} with stdio transport requires 'command'.")
            conn: dict[str, Any] = {
                "transport": "stdio",
                "command": cfg.command,
                "args": list(cfg.args),
            }
            if cfg.env:
                conn["env"] = dict(cfg.env)
            connections[name] = conn
        elif cfg.transport in ("streamable_http", "sse"):
            if not cfg.url:
                raise ValueError(
                    f"MCP server {name!r} with {cfg.transport} transport requires 'url'."
                )
            conn = {
                "transport": cfg.transport,
                "url": cfg.url,
            }
            if cfg.headers:
                conn["headers"] = dict(cfg.headers)
            connections[name] = conn
        else:
            raise ValueError(f"Unsupported MCP transport {cfg.transport!r} for server {name!r}.")
    return connections


class MCPLoader:
    """从已配置 MCP 服务器加载 LangChain 工具的异步上下文管理器。

    Attributes:
        _servers: 拷贝保存的 MCP 服务器配置映射（键为服务器名，值为 `MCPServerConfig`）。
        _tool_name_prefix: 是否在构造 `MultiServerMCPClient` 时开启工具名称前缀。
    """

    def __init__(
        self,
        servers: Mapping[str, MCPServerConfig],
        *,
        tool_name_prefix: bool = False,
    ) -> None:
        """初始化 MCP 工具加载器。

        Args:
            servers: MCP 服务器配置映射，初始化时会复制为内部字典保存。
            tool_name_prefix: 为 `True` 时将 `tool_name_prefix=True` 透传给
                `MultiServerMCPClient`，避免多服务器工具重名冲突。
        """
        self._servers = dict(servers)
        self._tool_name_prefix = tool_name_prefix

    async def __aenter__(self) -> Self:
        """进入异步上下文并返回当前 `MCPLoader` 实例。

        Returns:
            当前 `MCPLoader` 实例本身。
        """
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        """退出异步上下文且不吞掉上下文内抛出的异常。

        Args:
            exc_type: 上下文内发生的异常类型，无异常时为 `None`。
            exc_val: 上下文内发生的异常实例，无异常时为 `None`。
            exc_tb: 异常对应的调用栈回溯对象，无异常时为 `None`。

        Returns:
            固定返回 `None`，保持异常正常向上传播。
        """
        return None  # noqa: RET501

    async def load_tools(self) -> list[BaseTool]:
        """从所有已启用的 MCP 服务器拉取工具列表。

        功能描述:
            调用 `build_mcp_connections` 生成有效连接配置；若没有任何已启用的服务器，
            直接返回空列表 `[]`；否则初始化 `MultiServerMCPClient` 并异步拉取工具。

        Returns:
            由已启用 MCP 服务器暴露的 `BaseTool` 列表。
        """
        connections = build_mcp_connections(self._servers)
        if not connections:
            return []
        if self._tool_name_prefix:
            client = MultiServerMCPClient(connections, tool_name_prefix=True)
        else:
            client = MultiServerMCPClient(connections)
        return await client.get_tools()


@asynccontextmanager
async def open_mcp_tools(
    config: LubanConfig,
    *,
    loader_cls: Callable[[dict[str, MCPServerConfig]], Any] = MCPLoader,
) -> AsyncIterator[list[BaseTool]]:
    """根据 `LubanConfig` 按需打开 MCP 加载器并产出外部工具列表。

    功能描述:
        仅当 `config.mcp_servers` 非空且 `config.toolsets.enabled` 包含 `mcp` 或 `full`
        时，才实例化 `loader_cls` 并拉取工具；否则直接产出空列表 `[]`。

    Args:
        config: 当前应用的完整 `LubanConfig` 配置对象。
        loader_cls: 用于创建加载器实例的可调用对象，默认为 `MCPLoader`，方便测试注入替身。

    Yields:
        当前会话可用的 MCP `BaseTool` 列表。
    """
    enabled = set(config.toolsets.enabled)
    if config.mcp_servers and ("mcp" in enabled or "full" in enabled):
        async with loader_cls(config.mcp_servers) as mcp_loader:
            yield list(await mcp_loader.load_tools())
            return
    yield []
