"""Shared CLI context, secret-loading helpers, and subcommand exports."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import click
from langchain_core.tools import BaseTool

from deepagents_hermes.config import (
    HermesConfig,
    HermesPaths,
    MCPServerConfig,
    load_env_secrets,
    resolve_paths,
)
from deepagents_hermes.tools import MCPLoader


@dataclass(slots=True)
class CliContext:
    """Resolved profile selection and filesystem paths for CLI invocations."""

    profile: str | None
    paths: HermesPaths


def get_cli_context(ctx: click.Context) -> CliContext:
    """Return the active `CliContext` from Click's context object."""
    obj = ctx.obj
    if isinstance(obj, CliContext):
        return obj
    return CliContext(profile=None, paths=resolve_paths())


def apply_env_secrets(paths: HermesPaths) -> dict[str, str]:
    """Load profile `.env` secrets into `os.environ` only for currently unset keys."""
    secrets = load_env_secrets(paths)
    for key, value in secrets.items():
        if key not in os.environ:
            os.environ[key] = value
    return secrets


def with_model_override(config: HermesConfig, model_spec: str | None) -> HermesConfig:
    """Return `config` with `model.primary` replaced when `model_spec` is provided."""
    if not model_spec or not model_spec.strip():
        return config
    return config.model_copy(
        update={"model": config.model.model_copy(update={"primary": model_spec.strip()})}
    )


@asynccontextmanager
async def open_mcp_tools(
    config: HermesConfig,
    *,
    loader_cls: Callable[[dict[str, MCPServerConfig]], Any] = MCPLoader,
) -> AsyncIterator[list[BaseTool]]:
    """Load MCP tools when `mcp_servers` is configured and `mcp` or `full` is enabled."""
    enabled = set(config.toolsets.enabled)
    if (
        config.mcp_servers
        and ("mcp" in enabled or "full" in enabled)
        and "webhook_safe" not in enabled
    ):
        async with loader_cls(config.mcp_servers) as mcp_loader:
            yield list(await mcp_loader.load_tools())
            return
    yield []


__all__ = [
    "CliContext",
    "apply_env_secrets",
    "get_cli_context",
    "open_mcp_tools",
    "with_model_override",
]
