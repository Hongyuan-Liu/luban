"""YAML 配置读写、点分路径访问、`.env` 密钥管理与敏感信息脱敏模块。

本模块实现 Luban 配置持久化与凭据隔离的核心逻辑：
- 将普通行为配置写入 `config.yaml`，并禁止直接把疑似 API Key、Token、密码等明文密钥
  写入该文件（仅允许 `*_env` 环境变量名引用）；
- 将真实密钥单独保存在权限为 `0600` 的 `.env` 文件中，读取时默认不修改当前进程
  `os.environ`，写入时采用同目录临时文件加 `os.replace` 原子更新并同步当前进程环境；
- 提供基于点分路径（如 `model.primary`）的读写辅助函数，以及按正则规则与已知密钥列表
  进行字符串脱敏的 `redact_secrets`。
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel

from luban.config.paths import LubanPaths
from luban.config.schema import LubanConfig

_SECRET_KEY_TOKENS = ("api_key", "secret", "token", "password")

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"), "[REDACTED]"),
    (re.compile(r"sk-[A-Za-z0-9_-]{12,}"), "[REDACTED]"),
    (re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{12,}"), "[REDACTED]"),
    (re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"), "[REDACTED]"),
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), "[REDACTED]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._-]{12,}"), r"\1[REDACTED]"),
)


def _validate_non_secret_key(dotted_key: str) -> list[str]:
    """校验点分配置键格式并拦截试图向 `config.yaml` 写入明文密钥的键名。

    功能描述：
        按 `.` 拆分配置键并检查是否存在空键或空段；若任意路径段包含 `api_key`、`secret`、
        `token` 或 `password` 且不以 `_env` 结尾，则拒绝写入并抛出 `ValueError`，防止明文
        密钥被误存到普通配置文件中。

    Args:
        dotted_key: 点分格式的配置键路径，例如 `"model.primary"` 或 `"model.api_key_env"`。

    Returns:
        list[str]: 拆分后的配置路径段列表。

    Raises:
        ValueError: 配置键为空、包含空段或命中敏感密钥键名规则时抛出。
    """
    parts = dotted_key.split(".")
    if not dotted_key or any(not part for part in parts):
        raise ValueError(f"Invalid config key: {dotted_key!r}")
    for part in parts:
        lower = part.lower()
        if not lower.endswith("_env") and any(tok in lower for tok in _SECRET_KEY_TOKENS):
            raise ValueError(
                f"Refusing to store secret in config.yaml for key {dotted_key!r}; "
                "use .env for secrets instead."
            )
    return parts


def load_config(paths: LubanPaths) -> LubanConfig:
    """从 `paths.config_file` 读取 YAML 配置并校验为 `LubanConfig`。

    当配置文件不存在或文件内容为空时返回默认 `LubanConfig()` 实例；否则使用
    `yaml.safe_load` 解析为字典，再通过 Pydantic 完成字段校验与类型转换。

    Args:
        paths: Luban 运行时路径集合，从中读取 `config_file` 路径。

    Returns:
        LubanConfig: 校验通过的配置对象。

    Raises:
        TypeError: YAML 顶层内容不是映射（字典）类型时抛出。
        ValidationError: 配置字段不符合 `LubanConfig` 约束时抛出。
    """
    if not paths.config_file.exists():
        return LubanConfig()
    raw = paths.config_file.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    if data is None:
        return LubanConfig()
    if not isinstance(data, dict):
        raise TypeError(f"Expected YAML mapping in {paths.config_file}, got {type(data).__name__}.")
    return LubanConfig.model_validate(data)


def save_config(paths: LubanPaths, config: LubanConfig) -> None:
    """将 `LubanConfig` 以原子方式序列化写入 `paths.config_file`。

    功能描述：
        确保父目录存在后，将配置序列化为保留字段顺序的 UTF-8 YAML 文本，先写入同目录临时
        文件并调用 `flush` 与 `os.fsync` 同步到磁盘，再通过 `os.replace` 原子替换目标文件；
        任一步骤异常时清理临时文件并继续抛出异常。

    Args:
        paths: Luban 运行时路径集合，决定目标 `config_file` 位置。
        config: 待保存的配置对象。

    Raises:
        OSError: 创建目录、写入临时文件或替换目标文件失败时抛出。
    """
    paths.config_file.parent.mkdir(parents=True, exist_ok=True)
    rendered = yaml.safe_dump(
        config.model_dump(mode="json"),
        sort_keys=False,
        allow_unicode=True,
    )
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=paths.config_file.parent,
            prefix=".config.",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(rendered)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, paths.config_file)
    except BaseException:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


def load_env_secrets(paths: LubanPaths) -> dict[str, str]:
    """从 `paths.env_file` 读取密钥键值对，且不修改当前进程 `os.environ`。

    Args:
        paths: Luban 运行时路径集合，从中定位 `.env` 文件。

    Returns:
        dict[str, str]: `.env` 文件中值为非 `None` 的环境变量名与对应密钥值字典；
        若 `.env` 文件不存在则返回空字典。
    """
    if not paths.env_file.is_file():
        return {}
    raw = dotenv_values(paths.env_file)
    return {key: val for key, val in raw.items() if val is not None}


def set_env_secret(paths: LubanPaths, env_var: str, secret_value: str) -> None:
    """将单条 `env_var=secret_value` 记录原子写入 `paths.env_file` 并设为 `0600` 权限。

    功能描述：
        先校验环境变量名格式（须匹配 `^[A-Z][A-Z0-9_]{0,63}$`）及密钥值中不含换行符，
        再读取现有 `.env` 行内容进行原地更新（若已存在同名键则覆盖首个匹配行并去除重复行，
        不存在则追加到末尾），随后通过权限为 `0600` 的同目录临时文件原子替换目标 `.env`，
        最后把该键值同步写入当前进程的 `os.environ`。

    Args:
        paths: Luban 运行时路径集合，决定 `.env` 文件位置。
        env_var: 目标环境变量名称，前后空白会被自动去除。
        secret_value: 对应的明文密钥值，不允许包含 `\n` 或 `\r`。

    Raises:
        ValueError: 环境变量名不合法或密钥值包含换行符时抛出。
        OSError: 文件读写、权限修改或原子替换失败时抛出。
    """
    cleaned_key = env_var.strip()
    if not _ENV_KEY_RE.match(cleaned_key):
        raise ValueError(
            f"Invalid environment variable name: {env_var!r}. Must match {_ENV_KEY_RE.pattern}."
        )
    if "\n" in secret_value or "\r" in secret_value:
        raise ValueError("Secret value must not contain newline characters.")

    paths.env_file.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if paths.env_file.is_file():
        lines = paths.env_file.read_text(encoding="utf-8").splitlines()

    prefix = f"{cleaned_key}="
    rendered_line = f"{cleaned_key}={secret_value}"
    replaced = False
    new_lines: list[str] = []
    for line in lines:
        if line.strip().startswith(prefix):
            if not replaced:
                new_lines.append(rendered_line)
                replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.append(rendered_line)

    payload = "\n".join(new_lines) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=paths.env_file.parent,
            prefix=".env.",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as handle:
            tmp_path = Path(handle.name)
            os.chmod(tmp_path, 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, paths.env_file)
        os.chmod(paths.env_file, 0o600)
    except BaseException:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    os.environ[cleaned_key] = secret_value


def get_config_value(config: LubanConfig, dotted_key: str) -> Any:
    """按点分路径从 `LubanConfig` 中读取指定配置项的值。

    支持沿嵌套的 Pydantic `BaseModel` 字段与 `dict` 键逐层向下解析。

    Args:
        config: 已加载的 `LubanConfig` 实例。
        dotted_key: 点分格式的配置键路径，例如 `"model.primary"`。

    Returns:
        Any: 对应配置项的当前值。

    Raises:
        KeyError: 键为空、任意路径段不存在或遇到无法继续向下索引的非模型/非字典对象时抛出。
    """
    if not dotted_key:
        raise KeyError("Config key must not be empty.")
    current: Any = config
    for part in dotted_key.split("."):
        if isinstance(current, BaseModel):
            fields = type(current).model_fields
            if part not in fields:
                raise KeyError(f"Unknown config key: {dotted_key!r}")
            current = getattr(current, part)
        elif isinstance(current, dict):
            if part not in current:
                raise KeyError(f"Unknown config key: {dotted_key!r}")
            current = current[part]
        else:
            raise KeyError(f"Cannot traverse into {part!r} for key {dotted_key!r}")
    return current


def set_config_value(paths: LubanPaths, dotted_key: str, value: Any) -> LubanConfig:
    """按点分路径更新 `config.yaml` 中的配置项，并拒绝直接写入明文密钥。

    功能描述：
        依次执行密钥键名检查、加载现有配置、在强类型模型结构上校验中间路径与叶节点是否合法、
        在导出的字典副本上修改目标字段、通过 `LubanConfig.model_validate` 重新校验整份配置，
        最终原子写回 `config.yaml`。

    Args:
        paths: Luban 运行时路径集合，用于读取并写回 `config.yaml`。
        dotted_key: 待修改的点分格式配置键路径。
        value: 要写入的新值。

    Returns:
        LubanConfig: 更新并保存后的新配置对象。

    Raises:
        ValueError: 键名格式非法或触发明文密钥拦截规则时抛出。
        KeyError: 路径中存在未知配置字段或中间节点不是字典时抛出。
        ValidationError: 新值不符合目标字段类型或约束时抛出。
    """
    parts = _validate_non_secret_key(dotted_key)
    config = load_config(paths)

    cursor: Any = config
    for part in parts[:-1]:
        if isinstance(cursor, BaseModel):
            if part not in type(cursor).model_fields:
                raise KeyError(f"Unknown config key: {dotted_key!r}")
            cursor = getattr(cursor, part)
        elif isinstance(cursor, dict):
            cursor = cursor.get(part, {})
        else:
            raise KeyError(f"Unknown config key: {dotted_key!r}")

    leaf = parts[-1]
    if isinstance(cursor, BaseModel) and leaf not in type(cursor).model_fields:
        raise KeyError(f"Unknown config key: {dotted_key!r}")

    data = config.model_dump(mode="python")
    target_dict: dict[str, Any] = data
    for part in parts[:-1]:
        child = target_dict.setdefault(part, {})
        if not isinstance(child, dict):
            raise KeyError(f"Cannot descend through non-mapping key {part!r} in {dotted_key!r}")
        target_dict = child
    target_dict[leaf] = value

    updated = LubanConfig.model_validate(data)
    save_config(paths, updated)
    return updated


def redact_secrets(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """对文本中的已知明文密钥与常见令牌格式进行脱敏替换。

    功能描述：
        先将 `extra_secrets` 中长度不少于 4 的明文密钥按长度从长到短替换为 `[REDACTED]`
        （避免短子串抢先替换导致长密钥残留），再依次用 `_SECRET_PATTERNS` 中的正则匹配
        Anthropic、OpenAI、GitHub、Slack、Google API Key 及 `Bearer` 令牌并替换为脱敏占位符。

    Args:
        text: 待脱敏的原始文本。
        extra_secrets: 额外需要精确匹配的明文密钥序列（如从 `.env` 读取的值），默认为空。

    Returns:
        str: 完成脱敏处理后的文本。
    """
    result = text
    for secret in sorted((s for s in extra_secrets if s and len(s) >= 4), key=len, reverse=True):
        result = result.replace(secret, "[REDACTED]")
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result
