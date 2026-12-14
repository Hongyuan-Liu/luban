"""Unit tests for AsyncSqliteSaver wrapper and SQLite FTS5 SessionArchive."""

from __future__ import annotations

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from langgraph.checkpoint.base import empty_checkpoint

from luban.runtime.events import TurnCompleted
from luban.storage import (
    ArchivedMessage,
    ArchivedRun,
    ArchivedSession,
    DiscoveryHit,
    ScrollWindow,
    SessionArchive,
    UsageTotals,
    open_checkpointer,
)


def test_open_checkpointer_persists_across_reopen(tmp_path: Path) -> None:
    db = tmp_path / "nested" / "checkpoints.sqlite"

    async def _run() -> None:
        config = {"configurable": {"thread_id": "t-persist", "checkpoint_ns": ""}}
        checkpoint = empty_checkpoint()
        checkpoint["id"] = "cp-1"

        async with open_checkpointer(db) as saver:
            assert saver is not None
            await saver.aput(
                config,
                checkpoint,
                {"source": "input", "step": 0, "parents": {}},
                {},
            )

        assert db.exists()

        async with open_checkpointer(db) as reopened:
            loaded = await reopened.aget_tuple(config)
            assert loaded is not None
            assert loaded.checkpoint["id"] == "cp-1"

    asyncio.run(_run())


def test_session_archive_lifecycle_compression_and_idempotency(tmp_path: Path) -> None:
    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:
        s1 = archive.create_session("s1", "t1", source="cli", model="gpt-4o", title="Initial")
        assert isinstance(s1, ArchivedSession)
        assert s1.session_id == "s1"
        assert s1.thread_id == "t1"
        assert s1.ended_at is None
        assert archive.get_active_session_for_thread("t1") == s1

        archive.set_title("s1", "Updated title")
        active = archive.get_active_session_for_thread("t1")
        assert active is not None and active.title == "Updated title"

        id1 = archive.append_message("s1", "user", "hello world", message_uid="uid-1")
        id1_dup = archive.append_message("s1", "user", "hello world", message_uid="uid-1")
        assert id1 == id1_dup

        id2 = archive.append_message(
            "s1", "assistant", "called tool", tool_name="execute", message_uid="uid-2"
        )
        assert id2 > id1

        s2 = archive.split_session_on_compression("t1", "s2")
        assert s2.session_id == "s2"
        assert s2.parent_session_id == "s1"
        assert s2.source == "cli"
        assert s2.model == "gpt-4o"
        assert s2.title == "Updated title"
        assert s2.ended_at is None

        active_after_split = archive.get_active_session_for_thread("t1")
        assert active_after_split is not None and active_after_split.session_id == "s2"

        archive.end_session("s2", end_reason="user_exit")
        assert archive.get_active_session_for_thread("t1") is None

        sessions = {s.session_id: s for s in archive.browse_sessions(limit=10)}
        assert sessions["s1"].end_reason == "compression"
        assert sessions["s1"].ended_at is not None
        assert sessions["s1"].message_count == 2
        assert sessions["s2"].end_reason == "user_exit"
    finally:
        archive.close()


def test_session_archive_usage_totals(tmp_path: Path) -> None:
    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:
        archive.create_session("s1", "t1")
        archive.create_session("s2", "t2")
        archive.record_usage(
            "s1", input_tokens=100, output_tokens=40, cache_read_tokens=20, tool_calls=2
        )
        archive.record_usage(
            "s1", input_tokens=50, output_tokens=10, cache_read_tokens=5, tool_calls=1
        )
        archive.record_usage("s2", input_tokens=200, output_tokens=80)

        s1_usage = archive.get_usage_totals("s1")
        assert isinstance(s1_usage, UsageTotals)
        assert s1_usage.input_tokens == 150
        assert s1_usage.output_tokens == 50
        assert s1_usage.cache_read_tokens == 25
        assert s1_usage.tool_calls == 3
        assert s1_usage.session_count == 1

        all_usage = archive.get_usage_totals()
        assert all_usage.input_tokens == 350
        assert all_usage.output_tokens == 130
        assert all_usage.cache_read_tokens == 25
        assert all_usage.tool_calls == 3
        assert all_usage.session_count == 2
    finally:
        archive.close()


def test_session_archive_discover_lineage_cron_demotion_and_bookends(tmp_path: Path) -> None:
    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:
        # Interactive session split by compression
        archive.create_session("s1", "t1", source="cli", model="m1", title="Deploy notes")
        archive.append_message("s1", "user", "Let's deploy redis cluster")
        archive.append_message("s1", "assistant", "Configured redis sentinel on port 26379")
        archive.split_session_on_compression("t1", "s2", model="m1")
        archive.append_message("s2", "assistant", "[CONTEXT SUMMARY]: old redis summary")
        archive.append_message("s2", "assistant", "[CONTEXT COMPACTION]: compacted history")
        archive.append_message("s2", "user", "Check redis cluster failover")
        archive.append_message("s2", "assistant", "Failover tested on redis sentinel")

        # Noisy cron session matching same keyword more times
        archive.create_session("cron1", "tcron", source="cron", model="m1", title="Nightly")
        archive.append_message("cron1", "assistant", "redis redis redis nightly health check")

        # Hidden subagent and tool sessions
        archive.create_session("sub1", "tsub", source="subagent", model="m1")
        archive.append_message("sub1", "assistant", "redis internal subagent note")
        archive.create_session("tool1", "ttool", source="tool", model="m1")
        archive.append_message("tool1", "assistant", "redis internal tool note")

        hits = archive.search_discover("redis", limit=5, window=1)
        assert all(isinstance(h, DiscoveryHit) for h in hits)
        session_ids = [h.session_id for h in hits]
        assert "sub1" not in session_ids
        assert "tool1" not in session_ids
        assert session_ids[0] in ("s1", "s2")  # interactive ranks above cron
        assert "cron1" in session_ids
        assert session_ids.index("cron1") > 0
        assert sum(1 for sid in session_ids if sid in ("s1", "s2")) == 1  # lineage deduped
        assert all(
            "[CONTEXT SUMMARY]:" not in m.content and "[CONTEXT COMPACTION" not in m.content
            for h in hits
            for m in h.bookend_start + h.bookend_end
        )
        assert all(isinstance(m, ArchivedMessage) for h in hits for m in h.anchor_messages)

        # Exclude current thread
        filtered = archive.search_discover("redis", limit=5, exclude_thread_id="t1")
        assert [h.session_id for h in filtered] == ["cron1"]
    finally:
        archive.close()


def test_session_archive_fts5_special_chars_do_not_crash(tmp_path: Path) -> None:
    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:
        archive.create_session("s1", "t1", source="cli")
        archive.append_message("s1", "user", "Debugging C++ foo:bar error and 中文测试")
        for raw_query in [
            "C++",
            '"unclosed quote',
            "foo:bar",
            "OR NOT AND",
            "***",
            "",
            "   ",
            "NEAR(foo, bar)",
            "a\x00b",
            "中文测试",
        ]:
            hits = archive.search_discover(raw_query)
            assert isinstance(hits, list)

        assert len(archive.search_discover("C++")) == 1
        assert len(archive.search_discover("foo:bar")) == 1
        assert len(archive.search_discover("中文测试")) == 1
        assert archive.search_discover("***") == []
        assert archive.search_discover("   ") == []
    finally:
        archive.close()


def test_session_archive_scroll_and_browse(tmp_path: Path) -> None:
    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:
        archive.create_session("s1", "t1", source="cli", title="Scroll test")
        archive.create_session("s2", "t2", source="cli", title="Other")
        ids: list[int] = []
        for i in range(12):
            ids.append(archive.append_message("s1", "user", f"msg-{i}"))
            # Interleave another session so global message IDs are non-contiguous
            archive.append_message("s2", "user", f"other-{i}")

        win = archive.scroll_messages("s1", around_message_id=ids[6], window=2)
        assert isinstance(win, ScrollWindow)
        assert [m.content for m in win.messages] == ["msg-4", "msg-5", "msg-6", "msg-7", "msg-8"]
        assert win.has_more_before is True
        assert win.has_more_after is True

        head_win = archive.scroll_messages("s1", around_message_id=ids[0], window=2)
        assert [m.content for m in head_win.messages] == ["msg-0", "msg-1", "msg-2"]
        assert head_win.has_more_before is False
        assert head_win.has_more_after is True

        with pytest.raises(ValueError):
            archive.scroll_messages("missing", around_message_id=ids[0])
        with pytest.raises(ValueError):
            archive.scroll_messages("s1", around_message_id=999999)

        archive.create_session("cron1", "tc", source="cron", title="Cron job")
        assert len(archive.browse_sessions(limit=5, include_cron=True)) == 3
        assert len(archive.browse_sessions(limit=5, include_cron=False)) == 2
    finally:
        archive.close()


def test_session_archive_thread_safety_and_wal_mode(tmp_path: Path) -> None:
    db_path = tmp_path / "archive.sqlite"
    archive = SessionArchive(db_path)
    try:
        conn = sqlite3.connect(str(db_path))
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            assert str(mode).lower() == "wal"
        finally:
            conn.close()

        archive.create_session("s1", "t1")

        def worker(worker_idx: int) -> None:
            for step in range(15):
                archive.append_message("s1", "user", f"worker-{worker_idx} token-{step}")
                archive.search_discover("worker", limit=3)

        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(worker, i) for i in range(4)]
            for fut in futures:
                fut.result()

        sessions = archive.browse_sessions(limit=5)
        assert sessions[0].message_count == 60
    finally:
        archive.close()


def test_session_archive_record_and_list_runs_redacts_secrets(tmp_path: Path) -> None:
    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:
        run = archive.record_run(
            run_id="run-1",
            thread_id="thread-a",
            session_id="sess-1",
            source="web",
            model="openai:gpt-4o",
            started_at="2026-12-01T00:00:00Z",
            ended_at="2026-12-01T00:00:02Z",
            latency_ms=2000,
            stop_reason="circuit_breaker",
            input_tokens=120,
            output_tokens=40,
            cache_read_tokens=80,
            tool_calls=3,
            error_message="Failed with key sk-1234567890abcdef1234567890",
        )
        assert isinstance(run, ArchivedRun)
        assert run.stop_reason == "circuit_breaker"
        assert "sk-1234567890abcdef1234567890" not in (run.error_message or "")
        assert "[REDACTED]" in (run.error_message or "")

        rows = archive.list_runs(thread_id="thread-a", limit=10)
        assert len(rows) == 1
        assert rows[0].run_id == "run-1"
        assert rows[0].latency_ms == 2000
        assert rows[0].input_tokens == 120
        assert rows[0].output_tokens == 40
        assert rows[0].cache_read_tokens == 80
        assert rows[0].tool_calls == 3
    finally:
        archive.close()


def test_session_archive_list_runs_ordering_and_turn_completed_metadata(tmp_path: Path) -> None:
    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:
        archive.create_session("s-a", "thread-a")
        r_old = archive.record_run(
            run_id="run-old",
            thread_id="thread-a",
            source="cli",
            model="openai:gpt-4o",
            started_at="2026-12-01T00:00:00Z",
            ended_at="2026-12-01T00:00:01Z",
            latency_ms=1000,
            stop_reason="completed",
        )
        assert r_old.session_id is None
        assert r_old.error_message is None

        archive.record_run(
            run_id="run-new",
            thread_id="thread-b",
            source="web",
            model="anthropic:claude",
            started_at="2026-12-01T00:01:00Z",
            ended_at="2026-12-01T00:01:03Z",
            latency_ms=3000,
            stop_reason="timeout",
        )

        all_runs = archive.list_runs(limit=10)
        assert [r.run_id for r in all_runs] == ["run-new", "run-old"]
        assert archive.list_runs(limit=1)[0].run_id == "run-new"
        assert archive.list_runs(limit=0) == []
        assert [r.run_id for r in archive.list_runs(thread_id="thread-a")] == ["run-old"]

        assert archive.delete_thread("thread-a") == 1
        assert archive.list_runs(thread_id="thread-a") == []
        assert [r.run_id for r in archive.list_runs(limit=10)] == ["run-new"]
    finally:
        archive.close()

    default_evt = TurnCompleted(thread_id="t1", final_text="ok")
    assert default_evt.run_id == ""
    assert default_evt.latency_ms == 0
    assert default_evt.stop_reason == "completed"
    assert default_evt.tool_calls == 0

    meta_evt = TurnCompleted(
        thread_id="t1",
        final_text="stopped",
        run_id="run-9",
        latency_ms=420,
        stop_reason="max_iterations",
        tool_calls=5,
    )
    assert meta_evt.run_id == "run-9"
    assert meta_evt.latency_ms == 420
    assert meta_evt.stop_reason == "max_iterations"
    assert meta_evt.tool_calls == 5
