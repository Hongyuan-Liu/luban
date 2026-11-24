"""Unit tests for CronStore, failure summarizer, delivery protocol, and CronScheduler."""

from __future__ import annotations

import asyncio
import fcntl
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from deepagents_hermes.cron import (
    CronDeliverer,
    CronJob,
    CronRunResult,
    CronScheduler,
    CronStore,
    summarize_cron_failure,
)
from deepagents_hermes.tools import CronStoreProtocol, create_cron_tool


class _RecordingDeliverer:
    def __init__(self, sink: list[tuple[str, str]], *, fail_target: str | None = None) -> None:
        self._sink = sink
        self._fail_target = fail_target

    async def deliver(self, target: str, text: str, *, job: CronJob) -> None:
        if self._fail_target is not None and target == self._fail_target:
            raise RuntimeError(f"Delivery failed for {target}")
        self._sink.append((target, text))


def test_cron_store_crud_validation_and_protocol(tmp_path: Path) -> None:
    jobs_file = tmp_path / "cron" / "jobs.json"
    outputs_dir = tmp_path / "cron" / "outputs"
    store = CronStore(jobs_file, outputs_dir)

    assert isinstance(store, CronStoreProtocol)
    assert store.list_jobs() == []
    assert store.get_job("missing") is None
    assert store.remove_job("missing") is False

    with pytest.raises(ValueError):
        store.create_job("bad-cron", "not a cron", "hello")
    with pytest.raises(ValueError):
        store.create_job("", "* * * * *", "hello")
    with pytest.raises(ValueError):
        store.create_job("empty-prompt", "* * * * *", "   ")

    job1 = store.create_job("daily-report", "0 9 * * *", "Summarize status")
    job2 = store.create_job(
        name="hourly-ping",
        schedule="0 * * * *",
        prompt="Ping endpoint",
        delivery_target="telegram:12345",
        model_override="openai:gpt-4o-mini",
        enabled=False,
    )

    assert job1.id
    assert job1.enabled is True
    assert job1.delivery_target == "local"
    assert job1.next_run_at is not None
    assert datetime.fromisoformat(job1.next_run_at).tzinfo is not None

    assert job2.enabled is False
    assert job2.delivery_target == "telegram:12345"
    assert job2.model_override == "openai:gpt-4o-mini"

    # Re-open from disk to verify JSON persistence
    reloaded = CronStore(jobs_file, outputs_dir)
    assert [j.id for j in reloaded.list_jobs()] == [job1.id, job2.id]
    assert reloaded.get_job(job1.id) == job1

    with pytest.raises(ValueError):
        reloaded.update_job(job1.id, schedule="99 99 * * *")

    updated = reloaded.update_job(job1.id, schedule="*/5 * * * *", delivery_target="slack:ops")
    assert updated is not None
    assert updated.schedule == "*/5 * * * *"
    assert updated.delivery_target == "slack:ops"
    assert updated.next_run_at is not None
    assert reloaded.update_job("nonexistent", enabled=True) is None

    ts = datetime(2026, 11, 23, 9, 30, 0, tzinfo=UTC)
    out_path = reloaded.save_output(job1.id, "Report OK", timestamp=ts)
    assert out_path.exists()
    assert out_path.parent == outputs_dir
    assert out_path.read_text(encoding="utf-8") == "Report OK"

    # Integration with cronjob LangChain tool via CronStoreProtocol
    cron_tool = create_cron_tool(reloaded)
    tool_created = json.loads(
        cron_tool.invoke(
            {
                "action": "create",
                "name": "tool-job",
                "schedule": "15 10 * * *",
                "prompt": "Check queue",
            }
        )
    )
    assert tool_created["success"] is True
    assert reloaded.get_job(tool_created["job"]["id"]) is not None

    assert reloaded.remove_job(job2.id) is True
    assert reloaded.get_job(job2.id) is None


def test_summarize_cron_failure_categories() -> None:
    job = CronJob(id="j1", name="daily", schedule="0 9 * * *", prompt="hi")
    assert "rate limit" in summarize_cron_failure(job, "HTTP 429 rate limit exceeded").lower()
    assert "timeout" in summarize_cron_failure(job, "ReadTimeout while calling model").lower()
    assert "authentication" in summarize_cron_failure(job, "HTTP 401 Unauthorized").lower()
    assert "authentication" in summarize_cron_failure(job, "HTTP 403 Forbidden").lower()

    generic = summarize_cron_failure(job, "Disk\nfull\twhile writing output")
    assert "\n" not in generic
    assert len(generic) <= 180
    assert "disk full while writing output" in generic.lower()

    empty_err = summarize_cron_failure(job, None)
    assert len(empty_err) <= 180 and empty_err

    long_job = CronJob(id="j2", name="x" * 150, schedule="0 9 * * *", prompt="hi")
    long_summary = summarize_cron_failure(long_job, "Error detail " + ("z" * 300))
    assert len(long_summary) <= 180
    assert "\n" not in long_summary


def test_cron_scheduler_lock_contention_and_fault_isolation(tmp_path: Path) -> None:
    async def _run() -> None:
        store = CronStore(tmp_path / "jobs.json", tmp_path / "outputs")
        j1 = store.create_job("fail-job", "* * * * *", "boom")
        j2 = store.create_job("ok-job", "* * * * *", "succeed")
        past = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
        store.update_job(j1.id, next_run_at=past)
        store.update_job(j2.id, next_run_at=past)

        delivered: list[tuple[str, str]] = []
        deliverer = _RecordingDeliverer(delivered)
        assert isinstance(deliverer, CronDeliverer)

        async def runner(job: CronJob) -> str:
            if job.id == j1.id:
                raise RuntimeError("HTTP 429 rate limit")
            return "all green"

        lock_file = tmp_path / ".tick.lock"
        scheduler = CronScheduler(store, lock_file, runner, deliverer)

        # Hold lock externally -> tick skips cleanly
        with lock_file.open("w") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                assert await scheduler.tick() == []
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

        # Lock released -> j1 fails gracefully, j2 STILL runs and delivers!
        results = await scheduler.tick()
        assert len(results) == 2
        assert all(isinstance(r, CronRunResult) for r in results)
        assert results[0].success is False
        assert results[1].success is True
        assert results[1].output_path is not None and results[1].output_path.exists()
        assert any("rate limit" in msg.lower() for _, msg in delivered)
        assert any("all green" in msg for _, msg in delivered)

        # Both jobs' next_run_at advanced so immediate second tick is a no-op
        assert await scheduler.tick() == []
        updated_j1 = store.get_job(j1.id)
        updated_j2 = store.get_job(j2.id)
        assert updated_j1 is not None and updated_j1.last_status == "error"
        assert updated_j2 is not None and updated_j2.last_status == "success"

    asyncio.run(_run())


def test_cron_scheduler_disabled_run_now_delivery_isolation_and_run_forever(tmp_path: Path) -> None:
    async def _run() -> None:
        store = CronStore(tmp_path / "jobs.json", tmp_path / "outputs")
        disabled_job = store.create_job(
            "disabled-job", "* * * * *", "should not auto run", enabled=False
        )
        past = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
        store.update_job(disabled_job.id, next_run_at=past)

        bad_delivery_job = store.create_job(
            "bad-deliver", "* * * * *", "hi", delivery_target="broken:1"
        )
        good_job = store.create_job("good-job", "* * * * *", "ok", delivery_target="local")
        store.update_job(bad_delivery_job.id, next_run_at=past)
        store.update_job(good_job.id, next_run_at=past)

        delivered: list[tuple[str, str]] = []
        calls: list[str] = []

        async def runner(job: CronJob) -> str:
            calls.append(job.id)
            return f"ran:{job.name}"

        scheduler = CronScheduler(
            store,
            tmp_path / ".tick.lock",
            runner,
            _RecordingDeliverer(delivered, fail_target="broken:1"),
            tick_seconds=1,
        )

        # Disabled job skipped; broken delivery does not block good_job
        results = await scheduler.tick()
        assert [r.job_id for r in results] == [bad_delivery_job.id, good_job.id]
        assert results[0].delivery_error is not None
        assert results[1].success is True and results[1].delivery_error is None
        assert ("local", "ran:good-job") in delivered
        assert disabled_job.id not in calls

        # run_job_now triggers even disabled job
        manual = await scheduler.run_job_now(disabled_job.id)
        assert manual.success is True
        assert manual.output == "ran:disabled-job"

        with pytest.raises(ValueError):
            await scheduler.run_job_now("does-not-exist")

        # run_forever executes tick and stops cleanly on stop_event
        stop_event = asyncio.Event()
        store.update_job(
            good_job.id, next_run_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        )

        async def _stopper() -> None:
            while len(delivered) < 2:
                await asyncio.sleep(0.01)
            stop_event.set()

        await asyncio.gather(scheduler.run_forever(stop_event), _stopper())
        assert ("local", "ran:good-job") in delivered

    asyncio.run(_run())


def test_cron_scheduler_isolates_malformed_schedule_in_tick(tmp_path: Path) -> None:
    async def _run() -> None:
        jobs_file = tmp_path / "jobs.json"
        outputs_dir = tmp_path / "outputs"
        store = CronStore(jobs_file, outputs_dir)
        valid_job = store.create_job("healthy-job", "* * * * *", "run ok")
        past = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
        store.update_job(valid_job.id, next_run_at=past)

        # Inject a job with a malformed cron expression directly into jobs.json
        payload = json.loads(jobs_file.read_text(encoding="utf-8"))
        payload["jobs"].insert(
            0,
            {
                "id": "cron-corrupt",
                "name": "corrupt-job",
                "schedule": "not a cron expr",
                "prompt": "should fail safely",
                "enabled": True,
                "delivery_target": "local",
                "next_run_at": past,
            },
        )
        jobs_file.write_text(json.dumps(payload), encoding="utf-8")

        delivered: list[tuple[str, str]] = []
        ran: list[str] = []

        async def runner(job: CronJob) -> str:
            ran.append(job.id)
            return f"ok:{job.id}"

        scheduler = CronScheduler(
            store,
            tmp_path / ".tick.lock",
            runner,
            _RecordingDeliverer(delivered),
        )
        results = await scheduler.tick()
        assert [r.job_id for r in results] == ["cron-corrupt", valid_job.id]
        assert results[0].success is False
        assert "invalid cron schedule" in (results[0].error or "").lower()
        assert results[1].success is True
        assert ran == [valid_job.id]
        assert any(target == "local" and "ok:" in msg for target, msg in delivered)

    asyncio.run(_run())
