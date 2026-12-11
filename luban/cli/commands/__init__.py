"""CLI 子命令共享的上下文对象与运行前初始化辅助函数。

各个 Click 子命令都需要读取统一的数据目录配置（`LubanPaths`）、从 `.env` 注入
API 密钥环境变量、按命令行参数临时覆盖主模型，以及在需要时建立 MCP 工具连接。
本模块集中提供这些公共能力，并重导出 `open_mcp_tools`，避免在各个子命令中重复编写
路径解析与环境变量注入逻辑。
"""

from __future__ import annotations

import os
from dataclasses import dataclass

import click

from luban.config import (
    LubanConfig,
    LubanPaths,
    load_env_secrets,
    resolve_paths,
)
from luban.tools import open_mcp_tools


@dataclass(slots=True)
class CliContext:
    """保存在 Click `ctx.obj` 中的命令行运行上下文。

    Attributes:
        paths: 当前命令行调用解析得到的 `LubanPaths` 目录与文件路径集合。
    """

    paths: LubanPaths


def get_cli_context(ctx: click.Context) -> CliContext:
    """从 Click 上下文中获取当前生效的 `CliContext`。

    若 `ctx.obj` 已在顶层命令组初始化为 `CliContext`，则直接返回；否则现场调用
    `resolve_paths()` 构造一份默认上下文，保证子命令被单独调用或测试时仍可正常工作。

    Args:
        ctx: 当前执行中的 Click 命令上下文。

    Returns:
        包含 `LubanPaths` 的 `CliContext` 实例。
    """
    obj = ctx.obj
    if isinstance(obj, CliContext):
        return obj
    return CliContext(paths=resolve_paths())


def apply_env_secrets(paths: LubanPaths) -> dict[str, str]:
    """读取 `.env` 中的密钥并按“不覆盖已有环境变量”原则写入 `os.environ`。

    当终端进程外部已显式设置同名环境变量时，保持外部值不变，避免配置文件静默覆盖
    调用方临时传入的凭据。

    Args:
        paths: 包含 `.env` 文件位置的路径配置对象。

    Returns:
        从 `.env` 解析出的完整键值对字典。
    """
    secrets = load_env_secrets(paths)
    for key, value in secrets.items():
        if key not in os.environ:
            os.environ[key] = value
    return secrets


def with_model_override(config: LubanConfig, model_spec: str | None) -> LubanConfig:
    """按命令行 `--model` 参数临时替换 `config.model.primary`。

    未传入 `model_spec` 或仅为空白字符串时原样返回原配置；传入有效模型标识时，
    基于 `model_copy` 返回新配置对象，不修改原始配置实例，也不写回 `config.yaml`。

    Args:
        config: 已加载的 `LubanConfig` 配置对象。
        model_spec: 命令行指定的模型规格字符串（如 `openai:gpt-4o-mini`），可为 `None`。

    Returns:
        原始配置或已替换主模型字段的新配置副本。
    """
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
