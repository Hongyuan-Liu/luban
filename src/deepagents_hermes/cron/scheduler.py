"""File-locked cron scheduler and isolated `AgentSessionRuntime` runner builder."""

from __future__ import annotations

import asyncio
import fcntl
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.types import Checkpointer

from deepagents_hermes.agent.models import create_chat_model
from deepagents_hermes.config import HermesConfig, HermesPaths
from deepagents_hermes.cron.delivery import CronDeliverer, summarize_cron_failure
from deepagents_hermes.cron.store import (
    CronJob,
    CronStore,
    compute_next_run,
    parse_utc_timestamp,
)
from deepagents_hermes.runtime import AgentSessionRuntime
from deepagents_hermes.storage import SessionArchive

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CronRunResult:
    """Outcome of executing a single scheduled or manually triggered cron job."""

    job_id: str
    job_name: str
    success: bool
    output: str = ""
    output_path: Path | None = None
    error: str | None = None
    summary: str | None = None
    started_at: str = ""
    finished_at: str = ""
    delivery_error: str | None = None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _is_job_due(job: CronJob, now: datetime) -> bool:
    if not job.enabled:
        return False
    next_run = parse_utc_timestamp(job.next_run_at)
    if next_run is None:
        return True
    return next_run <= now


class CronScheduler:
    """Non-blocking `fcntl.flock` cron scheduler with per-job fault isolation."""

    def __init__(
        self,
        store: CronStore,
        lock_file: Path,
        runner: Callable[[CronJob], Awaitable[str]],
        deliverer: CronDeliverer | None = None,
        *,
        tick_seconds: int = 60,
    ) -> None:
        self.store = store
        self.lock_file = Path(lock_file)
        self.runner = runner
        self.deliverer = deliverer
        self.tick_seconds = max(1, int(tick_seconds))

    async def _deliver_safely(self, job: CronJob, text: str) -> str | None:
        if self.deliverer is None:
            return None
        try:
            await self.deliverer.deliver(job.delivery_target, text, job=job)
        except Exception as exc:  # noqa: BLE001 - isolate delivery errors from other jobs
            logger.warning("Cron delivery failed for job %s (%s): %s", job.id, job.name, exc)
            return str(exc) or type(exc).__name__
        return None

    async def _execute_job(self, job: CronJob, *, now: datetime) -> CronRunResult:
        started = datetime.now(UTC)
        next_run: str | None = job.next_run_at
        try:
            next_run = compute_next_run(job.schedule, after=now)
            output_text = await self.runner(job)
        except Exception as exc:  # noqa: BLE001 - isolate job failures across tick
            finished = datetime.now(UTC)
            err_msg = str(exc) or type(exc).__name__
            summary = summarize_cron_failure(job, err_msg)
            self.store.update_job(
                job.id,
                last_run_at=started.isoformat(),
                next_run_at=next_run,
                last_status="error",
            )
            delivery_error = await self._deliver_safely(job, summary)
            return CronRunResult(
                job_id=job.id,
                job_name=job.name,
                success=False,
                error=err_msg,
                summary=summary,
                started_at=started.isoformat(),
                finished_at=finished.isoformat(),
                delivery_error=delivery_error,
            )

        finished = datetime.now(UTC)
        output_path = self.store.save_output(job.id, output_text, timestamp=started)
        self.store.update_job(
            job.id,
            last_run_at=started.isoformat(),
            next_run_at=next_run,
            last_status="success",
        )
        delivery_error = await self._deliver_safely(job, output_text)
        return CronRunResult(
            job_id=job.id,
            job_name=job.name,
            success=True,
            output=output_text,
            output_path=output_path,
            started_at=started.isoformat(),
            finished_at=finished.isoformat(),
            delivery_error=delivery_error,
        )

    async def tick(self, *, now: datetime | None = None) -> list[CronRunResult]:
        """Acquire non-blocking tick lock, run all due jobs with fault isolation, and release."""
        self.lock_file.parent.mkdir(parents=True, exist_ok=True)
        lock_handle = self.lock_file.open("a+", encoding="utf-8")
        locked = False
        try:
            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except BlockingIOError:
                return []

            current_time = _ensure_utc(now) if now is not None else datetime.now(UTC)
            due_jobs = [job for job in self.store.list_jobs() if _is_job_due(job, current_time)]
            results: list[CronRunResult] = []
            for job in due_jobs:
                results.append(await self._execute_job(job, now=current_time))
            return results
        finally:
            if locked:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            lock_handle.close()

    async def run_job_now(self, job_id: str) -> CronRunResult:
        """Immediately execute a job by ID regardless of its `next_run_at` or `enabled` flag."""
        job = self.store.get_job(job_id)
        if job is None:
            raise ValueError(f"Cron job {job_id!r} not found.")
        return await self._execute_job(job, now=datetime.now(UTC))

    async def run_forever(self, stop_event: asyncio.Event) -> None:
        """Run `tick()` periodically until `stop_event` is set."""
        while not stop_event.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unexpected error during cron scheduler tick")
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self.tick_seconds)
            except TimeoutError:
                continue


def build_cron_runner(
    config: HermesConfig,
    paths: HermesPaths,
    workspace_dir: Path,
    checkpointer: Checkpointer,
    session_archive: SessionArchive,
    model_override: BaseChatModel | str | None = None,
    *,
    cron_store: CronStore | None = None,
    enabled_toolsets: Sequence[str] | None = None,
) -> Callable[[CronJob], Awaitable[str]]:
    """Build an isolated async job runner tagged `source='cron'` with `deny_dangerous`."""

    async def _run_job(job: CronJob) -> str:
        resolved_model: BaseChatModel | None = None
        if isinstance(model_override, BaseChatModel):
            resolved_model = model_override
        elif isinstance(model_override, str) and model_override.strip():
            resolved_model = create_chat_model(config.model, model_override=model_override.strip())
        elif job.model_override:
            resolved_model = create_chat_model(config.model, model_override=job.model_override)

        ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        thread_id = f"cron-{job.id}-{ts}"
        runtime = AgentSessionRuntime(
            config,
            paths,
            workspace_dir,
            checkpointer,
            model_override=resolved_model,
            session_archive=session_archive,
            cron_store=cron_store,
            source="cron",
            approval_mode_override="deny_dangerous",
            enabled_toolsets=enabled_toolsets,
        )
        try:
            completed = await runtime.run_turn(thread_id, job.prompt)
            return completed.final_text
        finally:
            runtime.close()

    return _run_job


__all__ = [
    "CronRunResult",
    "CronScheduler",
    "build_cron_runner",
]
