"""Profile-scoped logging setup with automatic secret redaction."""

from __future__ import annotations

import logging
from typing import Any

from deepagents_hermes.config.loader import load_env_secrets, redact_secrets
from deepagents_hermes.config.paths import HermesPaths

LOGGER_NAME = "deepagents_hermes"


class SecretRedactingFilter(logging.Filter):
    """Logging filter that redacts known secret patterns and `.env` values."""

    def __init__(self, extra_secrets: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.extra_secrets = extra_secrets

    def filter(self, record: logging.LogRecord) -> bool:
        """Redact formatted log message and cached traceback text in-place."""
        rendered = record.getMessage()
        record.msg = redact_secrets(rendered, self.extra_secrets)
        record.args = ()
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text, self.extra_secrets)
        return True


class SecretRedactingFormatter(logging.Formatter):
    """Formatter that redacts secrets across message, exception tracebacks, and stack info."""

    def __init__(
        self,
        fmt: str | None = None,
        datefmt: str | None = None,
        *,
        extra_secrets: tuple[str, ...] = (),
    ) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self.extra_secrets = extra_secrets

    def formatException(self, ei: Any) -> str:
        """Redact secrets from formatted exception tracebacks before caching on the record."""
        return redact_secrets(super().formatException(ei), self.extra_secrets)

    def formatStack(self, stack_info: str) -> str:
        """Redact secrets from stack traces."""
        return redact_secrets(super().formatStack(stack_info), self.extra_secrets)

    def format(self, record: logging.LogRecord) -> str:
        """Redact secrets from the full rendered log record."""
        return redact_secrets(super().format(record), self.extra_secrets)


def setup_logging(
    paths: HermesPaths,
    *,
    level: str = "INFO",
    include_gateway: bool = False,
) -> logging.Logger:
    """Configure `deepagents_hermes` file handlers with secret redaction."""
    paths.logs_dir.mkdir(parents=True, exist_ok=True)
    numeric_level = getattr(logging, level.upper(), logging.INFO)

    secrets = tuple(v for v in load_env_secrets(paths).values() if len(v) >= 4)
    formatter = SecretRedactingFormatter(
        "%(asctime)s %(levelname)s [%(name)s] %(message)s",
        extra_secrets=secrets,
    )

    logger = logging.getLogger(LOGGER_NAME)
    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()

    logger.setLevel(numeric_level)
    logger.propagate = False

    def _add_file_handler(filename: str, handler_level: int) -> None:
        handler = logging.FileHandler(paths.logs_dir / filename, encoding="utf-8")
        handler.setLevel(handler_level)
        handler.setFormatter(formatter)
        logger.addHandler(handler)

    _add_file_handler("agent.log", numeric_level)
    _add_file_handler("errors.log", logging.WARNING)
    if include_gateway:
        _add_file_handler("gateway.log", numeric_level)

    return logger
