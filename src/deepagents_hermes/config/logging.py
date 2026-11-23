"""Profile-scoped logging setup with automatic secret redaction."""

from __future__ import annotations

import logging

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
    redacting_filter = SecretRedactingFilter(extra_secrets=secrets)
    formatter = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")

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
        handler.addFilter(redacting_filter)
        logger.addHandler(handler)

    _add_file_handler("agent.log", numeric_level)
    _add_file_handler("errors.log", logging.WARNING)
    if include_gateway:
        _add_file_handler("gateway.log", numeric_level)

    return logger
