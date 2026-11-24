"""End-to-end integration tests for CronScheduler with isolated AgentSessionRuntime."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage

from deepagents_hermes.config import HermesConfig, resolve_paths
from deepagents_hermes.cron import (
    CronJob,
    CronScheduler,
    CronStore,
    build_cron_runner,
)
from deepagents_hermes.storage import SessionArchive, open_checkpointer
from tests.conftest import ScriptedFakeChatModel


class _RecordingDeliverer:
    def __init__(self, sink: list[tuple[str, str]]) -> None:
        self._sink = sink

    async def deliver(self, target: str, text: str, *, job: CronJob) -> None:
        self._sink.append((target, text))


class _FailingFirstCallModel(ScriptedFakeChatModel):
    """Fake model that raises on its first call, then returns scripted responses."""

    error_message: str = "ReadTimeout while calling model"

    def _next_message(self, messages: list[Any]) -> AIMessage:
        msg = super()._next_message(messages)
        if len(self.recorded_calls) == 1:
            raise RuntimeError(self.error_message)
        return msg


def test_cron_executes_isolated_agent_marked_source_cron_and_denies_dangerous_shell(
    tmp_path: Path,
) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)

    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "call-danger-1",
                        "name": "execute",
                        "args": {"command": "rm -rf /"},
                    }
                ],
            ),
            AIMessage(content="Disk check complete: dangerous command denied."),
        ]
    )

    async def _run() -> None:
        cron_store = CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)
        job = cron_store.create_job("nightly", "* * * * *", "check disk")
        cron_store.update_job(
            job.id,
            next_run_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        )

        session_archive = SessionArchive(paths.archive_db)
        delivered: list[tuple[str, str]] = []
        try:
            async with open_checkpointer(paths.checkpoints_db) as checkpointer:
                runner = build_cron_runner(
                    HermesConfig(),
                    paths,
                    workspace,
                    checkpointer,
                    session_archive,
                    model_override=llm,
                )
                scheduler = CronScheduler(
                    cron_store,
                    paths.cron_lock_file,
                    runner,
                    _RecordingDeliverer(delivered),
                )

                results = await scheduler.tick()
                assert len(results) == 1
                assert results[0].success is True
                assert results[0].output_path is not None and results[0].output_path.exists()
                assert "Disk check complete" in results[0].output
                assert "Disk check complete" in results[0].output_path.read_text(encoding="utf-8")
                assert delivered == [("local", results[0].output)]

                # Verify dangerous shell command was denied inline without HITL interrupt
                assert len(llm.recorded_calls) == 2
                tool_msgs = [m for m in llm.recorded_calls[1] if isinstance(m, ToolMessage)]
                assert any(
                    "denied" in str(m.content).lower()
                    and "deny_dangerous" in str(m.content).lower()
                    for m in tool_msgs
                )

                archived_all = session_archive.browse_sessions(limit=5, include_cron=True)
                assert any(
                    s.source == "cron" and s.thread_id.startswith(f"cron-{job.id}-")
                    for s in archived_all
                )
                archived_interactive = session_archive.browse_sessions(limit=5, include_cron=False)
                assert not any(s.source == "cron" for s in archived_interactive)
        finally:
            session_archive.close()

    asyncio.run(_run())


def test_cron_e2e_multi_job_fault_isolation_and_failure_delivery(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)

    llm = _FailingFirstCallModel(
        responses=[
            AIMessage(content="unused first"),
            AIMessage(content="Second job completed cleanly."),
        ],
    )

    async def _run() -> None:
        cron_store = CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)
        j1 = cron_store.create_job("flaky", "* * * * *", "first task", delivery_target="local")
        j2 = cron_store.create_job(
            "healthy", "* * * * *", "second task", delivery_target="telegram:99"
        )
        past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        cron_store.update_job(j1.id, next_run_at=past)
        cron_store.update_job(j2.id, next_run_at=past)

        session_archive = SessionArchive(paths.archive_db)
        delivered: list[tuple[str, str]] = []
        try:
            async with open_checkpointer(paths.checkpoints_db) as checkpointer:
                runner = build_cron_runner(
                    HermesConfig(),
                    paths,
                    workspace,
                    checkpointer,
                    session_archive,
                    model_override=llm,
                )
                scheduler = CronScheduler(
                    cron_store,
                    paths.cron_lock_file,
                    runner,
                    _RecordingDeliverer(delivered),
                )

                results = await scheduler.tick()
                assert len(results) == 2
                assert results[0].success is False
                assert results[1].success is True
                assert results[1].output_path is not None and results[1].output_path.exists()
                assert any(
                    target == "local" and "timeout" in msg.lower() for target, msg in delivered
                )
                assert ("telegram:99", "Second job completed cleanly.") in delivered
        finally:
            session_archive.close()

    asyncio.run(_run())
