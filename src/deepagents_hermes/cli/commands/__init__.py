"""Shared CLI context and secret-loading helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass

import click

from deepagents_hermes.config import (
    HermesConfig,
    HermesPaths,
    load_env_secrets,
    resolve_paths,
)
from deepagents_hermes.tools import open_mcp_tools


@dataclass(slots=True)
class CliContext:
    """Resolved filesystem paths for CLI invocations."""

    paths: HermesPaths


def get_cli_context(ctx: click.Context) -> CliContext:
    """Return the active `CliContext` from Click's context object."""
    obj = ctx.obj
    if isinstance(obj, CliContext):
        return obj
    return CliContext(paths=resolve_paths())


def apply_env_secrets(paths: HermesPaths) -> dict[str, str]:
    """Load `.env` secrets into `os.environ` only for currently unset keys."""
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


__all__ = [
    "CliContext",
    "apply_env_secrets",
    "get_cli_context",
    "open_mcp_tools",
    "with_model_override",
]
