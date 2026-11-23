"""Configuration CLI subcommands (`dhermes config ...`)."""

from __future__ import annotations

from typing import Any

import click
import yaml

from deepagents_hermes.cli.commands import get_cli_context
from deepagents_hermes.config import (
    HermesConfig,
    get_config_value,
    load_config,
    load_env_secrets,
    redact_secrets,
    save_config,
    set_config_value,
)

_SENSITIVE_KEY_TOKENS = ("api_key", "secret", "token", "password", "authorization")


def _mask_sensitive_mapping(data: Any, *, force_mask: bool = False) -> Any:
    if isinstance(data, dict):
        masked: dict[str, Any] = {}
        for key, val in data.items():
            lower = str(key).lower().replace("-", "_")
            is_env_dict = lower == "env"
            is_secret_key = force_mask or (
                not lower.endswith("_env") and any(tok in lower for tok in _SENSITIVE_KEY_TOKENS)
            )
            if isinstance(val, dict):
                masked[key] = _mask_sensitive_mapping(val, force_mask=force_mask or is_env_dict)
            elif isinstance(val, list):
                masked[key] = [
                    "[REDACTED]" if (is_secret_key and isinstance(item, str) and item) else item
                    for item in val
                ]
            elif is_secret_key and val not in (None, ""):
                masked[key] = "[REDACTED]"
            else:
                masked[key] = val
        return masked
    return data


def _resolve_dotted_mapping(tree: Any, dotted_key: str) -> Any:
    current = tree
    for part in dotted_key.split("."):
        current = current[part]
    return current


def _parse_cli_value(raw_value: str) -> Any:
    try:
        parsed = yaml.safe_load(raw_value)
    except yaml.YAMLError:
        return raw_value
    return (
        raw_value if parsed is None and raw_value.strip().lower() not in {"null", "~"} else parsed
    )


@click.group("config")
def config_group() -> None:
    """Initialize, inspect, and update non-secret `config.yaml` settings."""


@config_group.command("init")
@click.pass_context
def config_init(ctx: click.Context) -> None:
    """Initialize profile directories and `config.yaml` if not already present."""
    paths = get_cli_context(ctx).paths
    paths.ensure_dirs()
    cfg = load_config(paths) if paths.config_file.exists() else HermesConfig()
    save_config(paths, cfg)
    click.echo(f"Initialized config at {paths.config_file}")


@config_group.command("show")
@click.pass_context
def config_show(ctx: click.Context) -> None:
    """Display the active configuration with secrets redacted."""
    paths = get_cli_context(ctx).paths
    cfg = load_config(paths)
    secrets = load_env_secrets(paths)
    extra = tuple(val for val in secrets.values() if val)

    masked_data = _mask_sensitive_mapping(cfg.model_dump(mode="json"))
    rendered = yaml.safe_dump(masked_data, sort_keys=False, allow_unicode=True).rstrip()
    click.echo(redact_secrets(rendered, extra_secrets=extra))
    if secrets:
        key_list = ", ".join(f"{k}=[REDACTED]" for k in sorted(secrets))
        click.echo(f"\n# .env keys: {key_list}")


@config_group.command("get")
@click.argument("key")
@click.pass_context
def config_get(ctx: click.Context, key: str) -> None:
    """Read a dotted configuration key from `config.yaml`."""
    paths = get_cli_context(ctx).paths
    cfg = load_config(paths)
    secrets = load_env_secrets(paths)
    extra = tuple(val for val in secrets.values() if val)

    try:
        get_config_value(cfg, key)
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc

    masked_tree = _mask_sensitive_mapping(cfg.model_dump(mode="json"))
    value = _resolve_dotted_mapping(masked_tree, key)

    if isinstance(value, (dict, list)):
        rendered = yaml.safe_dump(value, sort_keys=False, allow_unicode=True).rstrip()
        click.echo(redact_secrets(rendered, extra_secrets=extra))
    elif value is None:
        click.echo("null")
    else:
        click.echo(redact_secrets(str(value), extra_secrets=extra))


@config_group.command("set")
@click.argument("key")
@click.argument("value")
@click.pass_context
def config_set(ctx: click.Context, key: str, value: str) -> None:
    """Update a dotted configuration key in `config.yaml`."""
    paths = get_cli_context(ctx).paths
    parsed_value = _parse_cli_value(value)
    try:
        set_config_value(paths, key, parsed_value)
    except (ValueError, KeyError, TypeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Updated {key} in {paths.config_file}")


__all__ = ["config_group"]
