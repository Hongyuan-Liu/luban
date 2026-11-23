"""Cron job management LangChain tool decoupled via structural `CronStoreProtocol`."""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from typing import Any, Protocol, runtime_checkable

from langchain_core.tools import BaseTool, tool


@runtime_checkable
class CronStoreProtocol(Protocol):
    """Structural protocol satisfied by `cron.CronStore` without upward imports."""

    def list_jobs(self) -> list[Any]:
        """Return all persisted cron jobs."""
        ...

    def get_job(self, job_id: str) -> Any | None:
        """Return a single cron job by ID, or `None` if not found."""
        ...

    def create_job(
        self,
        *,
        name: str,
        schedule: str,
        prompt: str,
        delivery_target: str = "local",
        enabled: bool = True,
    ) -> Any:
        """Create and persist a new scheduled cron job."""
        ...

    def update_job(self, job_id: str, **updates: Any) -> Any | None:
        """Update fields on an existing cron job and return it, or `None` if missing."""
        ...

    def remove_job(self, job_id: str) -> bool:
        """Delete a cron job by ID and return whether it existed."""
        ...


def _serialize_job(job: Any) -> Any:
    if is_dataclass(job) and not isinstance(job, type):
        return asdict(job)
    if hasattr(job, "model_dump"):
        return job.model_dump()
    return job


def create_cron_tool(
    cron_store: CronStoreProtocol | None = None,
    *,
    default_delivery_target: str = "local",
) -> BaseTool:
    """Create the `cronjob` tool bound to an optional `CronStoreProtocol`."""
    resolved_default_target = (default_delivery_target or "local").strip() or "local"

    @tool("cronjob")
    def cron_tool(
        action: str,
        job_id: str | None = None,
        name: str | None = None,
        schedule: str | None = None,
        prompt: str | None = None,
        delivery_target: str | None = None,
        enabled: bool | None = None,
    ) -> str:
        """Manage recurring scheduled cron jobs.

        Args:
            action: One of "list", "get", "create", "update", or "remove".
            job_id: Job identifier for "get", "update", or "remove".
            name: Human-readable job name for "create" or "update".
            schedule: Cron expression (e.g. "0 9 * * *") for "create" or "update".
            prompt: Agent prompt executed when the job fires.
            delivery_target: Delivery destination (e.g. "local" or "telegram:<chat_id>").
            enabled: Whether the job is active.
        """
        if cron_store is None:
            return json.dumps(
                {
                    "success": False,
                    "action": action,
                    "error": "Cron store is not configured.",
                },
                ensure_ascii=False,
            )

        try:
            if action == "list":
                jobs = [_serialize_job(job) for job in cron_store.list_jobs()]
                return json.dumps(
                    {"success": True, "action": action, "jobs": jobs},
                    ensure_ascii=False,
                )

            if action == "get":
                if not job_id:
                    return json.dumps(
                        {"success": False, "action": action, "error": "'job_id' is required."},
                        ensure_ascii=False,
                    )
                job = cron_store.get_job(job_id)
                if job is None:
                    return json.dumps(
                        {
                            "success": False,
                            "action": action,
                            "error": f"Cron job {job_id!r} not found.",
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {"success": True, "action": action, "job": _serialize_job(job)},
                    ensure_ascii=False,
                )

            if action == "create":
                if not name or not schedule or not prompt:
                    return json.dumps(
                        {
                            "success": False,
                            "action": action,
                            "error": "'name', 'schedule', and 'prompt' are required for create.",
                        },
                        ensure_ascii=False,
                    )
                resolved_target = (
                    delivery_target.strip()
                    if delivery_target is not None and delivery_target.strip()
                    else resolved_default_target
                )
                job = cron_store.create_job(
                    name=name,
                    schedule=schedule,
                    prompt=prompt,
                    delivery_target=resolved_target,
                    enabled=True if enabled is None else enabled,
                )
                return json.dumps(
                    {"success": True, "action": action, "job": _serialize_job(job)},
                    ensure_ascii=False,
                )

            if action == "update":
                if not job_id:
                    return json.dumps(
                        {"success": False, "action": action, "error": "'job_id' is required."},
                        ensure_ascii=False,
                    )
                updates: dict[str, Any] = {}
                if name is not None:
                    updates["name"] = name
                if schedule is not None:
                    updates["schedule"] = schedule
                if prompt is not None:
                    updates["prompt"] = prompt
                if delivery_target is not None:
                    updates["delivery_target"] = delivery_target
                if enabled is not None:
                    updates["enabled"] = enabled
                job = cron_store.update_job(job_id, **updates)
                if job is None:
                    return json.dumps(
                        {
                            "success": False,
                            "action": action,
                            "error": f"Cron job {job_id!r} not found.",
                        },
                        ensure_ascii=False,
                    )
                return json.dumps(
                    {"success": True, "action": action, "job": _serialize_job(job)},
                    ensure_ascii=False,
                )

            if action in ("remove", "delete"):
                if not job_id:
                    return json.dumps(
                        {"success": False, "action": action, "error": "'job_id' is required."},
                        ensure_ascii=False,
                    )
                removed = cron_store.remove_job(job_id)
                return json.dumps(
                    {
                        "success": removed,
                        "action": action,
                        "job_id": job_id,
                        "removed": removed,
                        "error": None if removed else f"Cron job {job_id!r} not found.",
                    },
                    ensure_ascii=False,
                )
        except ValueError as exc:
            return json.dumps(
                {"success": False, "action": action, "error": str(exc)},
                ensure_ascii=False,
            )

        return json.dumps(
            {
                "success": False,
                "action": action,
                "error": (
                    f"Unsupported cron action {action!r}. "
                    "Expected 'list', 'get', 'create', 'update', or 'remove'."
                ),
            },
            ensure_ascii=False,
        )

    return cron_tool
