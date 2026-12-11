"""配置管理子命令模块（`luban config ...`）。

负责提供 `init`、`show`、`get`、`set` 四个命令行子命令，用于初始化配置目录、
查看当前生效配置、按点分路径读取单项配置以及写入非敏感配置项。

核心设计：
- `config.yaml` 仅保存非敏感配置，API 密钥统一放在 `.env`；
- `show` 与 `get` 输出前先基于整棵配置树做递归脱敏（`_mask_sensitive_mapping`），
  再结合 `.env` 中的明文值调用 `redact_secrets`，确保 `mcp_servers.<name>.env`
  或 `headers.Authorization` 下的嵌套值即使单独通过 `config get` 查询也不会泄露；
- `set` 通过 `yaml.safe_load` 解析命令行字符串，兼容布尔值、数字与列表等类型输入。
"""

from __future__ import annotations

from typing import Any

import click
import yaml

from luban.cli.commands import get_cli_context
from luban.config import (
    LubanConfig,
    get_config_value,
    load_config,
    load_env_secrets,
    redact_secrets,
    save_config,
    set_config_value,
)

_SENSITIVE_KEY_TOKENS = ("api_key", "secret", "token", "password", "authorization")


def _mask_sensitive_mapping(data: Any, *, force_mask: bool = False) -> Any:
    """递归扫描配置映射并将敏感键名或 `env` 子树下的非空值替换为 `[REDACTED]`。

    键名匹配规则：忽略大小写并将 `-` 归一化为 `_`；名称以 `_env` 结尾的字段表示环境变量名
    本身（如 `api_key_env`），不视为明文密钥；键名为 `env` 的嵌套字典会对其下所有子键
    开启强制脱敏。

    Args:
        data: 待脱敏的配置数据结构（通常来自 `cfg.model_dump(mode="json")`）。
        force_mask: 为 `True` 时强制遮蔽当前层级及所有下级非空标量值。

    Returns:
        脱敏后的新数据结构；非字典输入原样返回。
    """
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
    """按点分键路径从嵌套字典中逐层取值。

    Args:
        tree: 已展开或已脱敏的嵌套字典结构。
        dotted_key: 点分路径，如 `model.primary` 或 `mcp_servers.demo.env.DEMO_KEY`。

    Returns:
        路径终点对应的值。

    Raises:
        KeyError: 路径中的任意一级键不存在时抛出。
    """
    current = tree
    for part in dotted_key.split("."):
        current = current[part]
    return current


def _parse_cli_value(raw_value: str) -> Any:
    """将命令行传入的配置值字符串解析为对应的 Python 类型。

    优先使用 `yaml.safe_load` 解析布尔、数值、列表和 `null`/`~`；若 YAML 解析报错，
    或输入为空串等导致结果意外变为 `None`（而非显式 `null`/`~`），则回退保留原始字符串。

    Args:
        raw_value: 用户在 `luban config set` 中传入的原始字符串。

    Returns:
        解析后的标量或容器值，或回退后的原始字符串。
    """
    try:
        parsed = yaml.safe_load(raw_value)
    except yaml.YAMLError:
        return raw_value
    return (
        raw_value if parsed is None and raw_value.strip().lower() not in {"null", "~"} else parsed
    )


@click.group("config")
def config_group() -> None:
    """初始化、查看与修改 config.yaml 非敏感配置。"""


@config_group.command("init")
@click.pass_context
def config_init(ctx: click.Context) -> None:
    """初始化数据目录与默认 config.yaml 配置文件。"""
    paths = get_cli_context(ctx).paths
    paths.ensure_dirs()
    cfg = load_config(paths) if paths.config_file.exists() else LubanConfig()
    save_config(paths, cfg)
    click.echo(f"Initialized config at {paths.config_file}")


@config_group.command("show")
@click.pass_context
def config_show(ctx: click.Context) -> None:
    """显示当前生效配置（自动脱敏敏感字段与 .env 密钥）。"""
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
    """按点分键名读取 config.yaml 中的指定配置项。"""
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
    """按点分键名更新 config.yaml 中的指定配置项。"""
    paths = get_cli_context(ctx).paths
    parsed_value = _parse_cli_value(value)
    try:
        set_config_value(paths, key, parsed_value)
    except (ValueError, KeyError, TypeError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Updated {key} in {paths.config_file}")


__all__ = ["config_group"]
