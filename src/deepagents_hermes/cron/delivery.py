"""Cron failure summarization and delivery protocol."""

from __future__ import annotations

import logging
from typing import Protocol, runtime_checkable

from deepagents_hermes.cron.store import CronJob

logger = logging.getLogger(__name__)

MAX_FAILURE_SUMMARY_CHARS = 180

_RATE_LIMIT_MARKERS = ("429", "rate limit", "rate_limit", "too many requests", "quota")
_TIMEOUT_MARKERS = ("timeout", "timed out", "deadline exceeded")
_AUTH_MARKERS = (
    "401",
    "403",
    "unauthorized",
    "forbidden",
    "authentication",
    "invalid api key",
    "invalid_api_key",
    "api key",
)


def _classify_failure(error_lower: str) -> str:
    if any(marker in error_lower for marker in _RATE_LIMIT_MARKERS):
        return "rate limit"
    if any(marker in error_lower for marker in _TIMEOUT_MARKERS):
        return "timeout"
    if any(marker in error_lower for marker in _AUTH_MARKERS):
        return "authentication"
    return "error"


def summarize_cron_failure(job: CronJob, error: str | None) -> str:
    """Format a single-line failure summary classified by cause and capped at 180 chars."""
    detail = " ".join((error or "").split()) or "unknown error"
    category = _classify_failure(detail.lower())

    job_name = " ".join(job.name.split()) or job.id
    if len(job_name) > 40:
        job_name = job_name[:37] + "..."

    prefix = f"Cron '{job_name}' failed [{category}]: "
    if len(prefix) + len(detail) <= MAX_FAILURE_SUMMARY_CHARS:
        return prefix + detail

    available = MAX_FAILURE_SUMMARY_CHARS - len(prefix)
    if available >= 4:
        return prefix + detail[: available - 3] + "..."

    fallback = f"{prefix}{detail}"
    return fallback[: MAX_FAILURE_SUMMARY_CHARS - 3] + "..."


@runtime_checkable
class CronDeliverer(Protocol):
    """Async delivery target interface for cron job outputs and failure summaries."""

    async def deliver(self, target: str, text: str, *, job: CronJob) -> None:
        """Deliver `text` produced by `job` to `target`."""
        ...


class LocalCronDeliverer:
    """Default local deliverer that logs cron outputs when no gateway route is attached."""

    async def deliver(self, target: str, text: str, *, job: CronJob) -> None:
        """Log local cron delivery."""
        logger.info("Cron delivery [%s] (%s): %s", target, job.name, text[:120])


__all__ = [
    "MAX_FAILURE_SUMMARY_CHARS",
    "CronDeliverer",
    "LocalCronDeliverer",
    "summarize_cron_failure",
]
