"""YAML config loading/saving, dot-path accessors, `.env` secrets, and redaction."""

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

from deepagents_hermes.config.paths import HermesPaths
from deepagents_hermes.config.schema import HermesConfig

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


def load_config(paths: HermesPaths) -> HermesConfig:
    """Load `config.yaml` into a validated `HermesConfig`, returning defaults if missing."""
    if not paths.config_file.exists():
        return HermesConfig()
    raw = paths.config_file.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    if data is None:
        return HermesConfig()
    if not isinstance(data, dict):
        raise TypeError(f"Expected YAML mapping in {paths.config_file}, got {type(data).__name__}.")
    return HermesConfig.model_validate(data)


def save_config(paths: HermesPaths, config: HermesConfig) -> None:
    """Atomically write `HermesConfig` to `paths.config_file`."""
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


def load_env_secrets(paths: HermesPaths) -> dict[str, str]:
    """Load secret key/value pairs from the profile `.env` file without mutating `os.environ`."""
    if not paths.env_file.is_file():
        return {}
    raw = dotenv_values(paths.env_file)
    return {key: val for key, val in raw.items() if val is not None}


def set_env_secret(paths: HermesPaths, env_var: str, secret_value: str) -> None:
    """Atomically upsert `env_var=secret_value` in `paths.env_file` with `0600` permissions."""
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


def get_config_value(config: HermesConfig, dotted_key: str) -> Any:
    """Resolve a dotted key path from `HermesConfig`."""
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


def set_config_value(paths: HermesPaths, dotted_key: str, value: Any) -> HermesConfig:
    """Update a dotted config key in `config.yaml`, rejecting raw secrets."""
    parts = _validate_non_secret_key(dotted_key)
    config = load_config(paths)

    # Verify traversal on the typed model structure before mutating serialized dict.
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

    updated = HermesConfig.model_validate(data)
    save_config(paths, updated)
    return updated


def redact_secrets(text: str, extra_secrets: Sequence[str] = ()) -> str:
    """Mask known API key/token patterns and explicit secret literals in `text`."""
    result = text
    for secret in sorted((s for s in extra_secrets if s and len(s) >= 4), key=len, reverse=True):
        result = result.replace(secret, "[REDACTED]")
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result
