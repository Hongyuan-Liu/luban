"""Optional MCP server tool loader wrapping `langchain-mcp-adapters`."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from types import TracebackType
from typing import Any, Self

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

from deepagents_hermes.config import HermesConfig, MCPServerConfig


def build_mcp_connections(servers: Mapping[str, MCPServerConfig]) -> dict[str, dict[str, Any]]:
    """Convert enabled `MCPServerConfig` entries into `MultiServerMCPClient` connections."""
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
    """Async context manager loading LangChain tools from configured MCP servers."""

    def __init__(
        self,
        servers: Mapping[str, MCPServerConfig],
        *,
        tool_name_prefix: bool = False,
    ) -> None:
        self._servers = dict(servers)
        self._tool_name_prefix = tool_name_prefix

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        return None

    async def load_tools(self) -> list[BaseTool]:
        """Load tools from all enabled MCP servers, returning `[]` when none are enabled."""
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
    config: HermesConfig,
    *,
    loader_cls: Callable[[dict[str, MCPServerConfig]], Any] = MCPLoader,
) -> AsyncIterator[list[BaseTool]]:
    """Load MCP tools when `mcp_servers` is configured and `mcp` or `full` is enabled."""
    enabled = set(config.toolsets.enabled)
    if config.mcp_servers and ("mcp" in enabled or "full" in enabled):
        async with loader_cls(config.mcp_servers) as mcp_loader:
            yield list(await mcp_loader.load_tools())
            return
    yield []
