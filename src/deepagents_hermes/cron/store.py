"""Cron job persistence model and JSON-backed `CronStore`."""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from croniter import croniter
from pydantic import BaseModel

_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def validate_cron_schedule(schedule: str) -> str:
    """Validate a cron expression with `croniter.is_valid` and return it stripped."""
    if not isinstance(schedule, str):
        raise TypeError(f"Cron schedule must be a string, got {type(schedule).__name__}.")
    cleaned = schedule.strip()
    if not cleaned or not croniter.is_valid(cleaned):
        raise ValueError(f"Invalid cron schedule: {schedule!r}")
    return cleaned


def compute_next_run(schedule: str, *, after: datetime | None = None) -> str:
    """Compute the next UTC ISO-8601 fire timestamp for `schedule` after `after`."""
    cleaned = validate_cron_schedule(schedule)
    base = _ensure_utc(after) if after is not None else datetime.now(UTC)
    next_dt = croniter(cleaned, base).get_next(datetime)
    return _ensure_utc(next_dt).isoformat()


def parse_utc_timestamp(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC `datetime`."""
    if not raw:
        return None
    return _ensure_utc(datetime.fromisoformat(raw))


class CronJob(BaseModel):
    """Persisted scheduled cron job specification and last-run metadata."""

    id: str
    name: str
    schedule: str
    prompt: str
    enabled: bool = True
    delivery_target: str = "local"
    model_override: str | None = None
    last_run_at: str | None = None
    next_run_at: str | None = None
    last_status: str | None = None


class CronStore:
    """Thread-safe JSON file store for `CronJob` definitions and output transcripts."""

    def __init__(self, jobs_file: Path, outputs_dir: Path) -> None:
        self.jobs_file = Path(jobs_file)
        self.outputs_dir = Path(outputs_dir)
        self._lock = threading.RLock()

    def _read_jobs_locked(self) -> list[CronJob]:
        if not self.jobs_file.is_file():
            return []
        raw_text = self.jobs_file.read_text(encoding="utf-8").strip()
        if not raw_text:
            return []
        payload = json.loads(raw_text)
        raw_jobs = payload.get("jobs", []) if isinstance(payload, dict) else payload
        if not isinstance(raw_jobs, list):
            raise TypeError(f"Corrupt cron jobs payload in {self.jobs_file}.")
        return [CronJob.model_validate(item) for item in raw_jobs]

    def _write_jobs_locked(self, jobs: list[CronJob]) -> None:
        self.jobs_file.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(
            {"jobs": [job.model_dump(mode="json") for job in jobs]},
            indent=2,
            ensure_ascii=False,
        )
        fd, tmp_path = tempfile.mkstemp(
            prefix=".jobs.",
            suffix=".tmp",
            dir=str(self.jobs_file.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(serialized)
            os.replace(tmp_path, self.jobs_file)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    def list_jobs(self) -> list[CronJob]:
        """Return all persisted cron jobs."""
        with self._lock:
            return self._read_jobs_locked()

    def get_job(self, job_id: str) -> CronJob | None:
        """Return a single cron job by ID, or `None` if not found."""
        with self._lock:
            for job in self._read_jobs_locked():
                if job.id == job_id:
                    return job
            return None

    def create_job(
        self,
        name: str,
        schedule: str,
        prompt: str,
        *,
        delivery_target: str = "local",
        model_override: str | None = None,
        enabled: bool = True,
    ) -> CronJob:
        """Validate, create, and persist a new scheduled cron job."""
        cleaned_name = name.strip()
        if not cleaned_name:
            raise ValueError("Cron job name must not be empty.")
        cleaned_prompt = prompt.strip()
        if not cleaned_prompt:
            raise ValueError("Cron job prompt must not be empty.")
        cleaned_schedule = validate_cron_schedule(schedule)
        cleaned_target = (delivery_target or "local").strip() or "local"

        job = CronJob(
            id=f"cron-{uuid.uuid4().hex[:8]}",
            name=cleaned_name,
            schedule=cleaned_schedule,
            prompt=cleaned_prompt,
            enabled=enabled,
            delivery_target=cleaned_target,
            model_override=model_override,
            next_run_at=compute_next_run(cleaned_schedule),
        )
        with self._lock:
            jobs = self._read_jobs_locked()
            jobs.append(job)
            self._write_jobs_locked(jobs)
        return job

    def update_job(self, job_id: str, **fields: Any) -> CronJob | None:
        """Update fields on an existing cron job and return it, or `None` if missing."""
        if "id" in fields:
            raise ValueError("Cron job 'id' cannot be modified.")
        unknown = set(fields) - set(CronJob.model_fields)
        if unknown:
            raise ValueError(f"Unknown CronJob fields: {', '.join(sorted(unknown))}")

        with self._lock:
            jobs = self._read_jobs_locked()
            for idx, existing in enumerate(jobs):
                if existing.id != job_id:
                    continue

                updates = dict(fields)
                if "name" in updates and updates["name"] is not None:
                    cleaned_name = str(updates["name"]).strip()
                    if not cleaned_name:
                        raise ValueError("Cron job name must not be empty.")
                    updates["name"] = cleaned_name
                if "prompt" in updates and updates["prompt"] is not None:
                    cleaned_prompt = str(updates["prompt"]).strip()
                    if not cleaned_prompt:
                        raise ValueError("Cron job prompt must not be empty.")
                    updates["prompt"] = cleaned_prompt
                if "schedule" in updates and updates["schedule"] is not None:
                    cleaned_schedule = validate_cron_schedule(str(updates["schedule"]))
                    updates["schedule"] = cleaned_schedule
                    if "next_run_at" not in updates:
                        updates["next_run_at"] = compute_next_run(cleaned_schedule)
                if (
                    updates.get("enabled") is True
                    and existing.next_run_at is None
                    and "next_run_at" not in updates
                ):
                    target_schedule = updates.get("schedule", existing.schedule)
                    updates["next_run_at"] = compute_next_run(target_schedule)

                updated = existing.model_copy(update=updates)
                jobs[idx] = updated
                self._write_jobs_locked(jobs)
                return updated
            return None

    def remove_job(self, job_id: str) -> bool:
        """Delete a cron job by ID and return whether it existed."""
        with self._lock:
            jobs = self._read_jobs_locked()
            remaining = [job for job in jobs if job.id != job_id]
            if len(remaining) == len(jobs):
                return False
            self._write_jobs_locked(remaining)
            return True

    def save_output(
        self,
        job_id: str,
        content: str,
        *,
        timestamp: datetime | None = None,
    ) -> Path:
        """Persist a cron execution output transcript in `outputs_dir` and return its path."""
        self.outputs_dir.mkdir(parents=True, exist_ok=True)
        safe_id = _SAFE_SEGMENT_RE.sub("_", job_id).strip("._") or "job"
        stamp = _ensure_utc(timestamp or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
        candidate = self.outputs_dir / f"{safe_id}-{stamp}.md"
        counter = 1
        while candidate.exists():
            candidate = self.outputs_dir / f"{safe_id}-{stamp}-{counter}.md"
            counter += 1
        candidate.write_text(content, encoding="utf-8")
        return candidate


__all__ = [
    "CronJob",
    "CronStore",
    "compute_next_run",
    "parse_utc_timestamp",
    "validate_cron_schedule",
]
