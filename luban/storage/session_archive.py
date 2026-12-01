"""Thread-safe SQLite FTS5 session archive with compression lineage tracking."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path

from luban.config import redact_secrets
from luban.storage.models import (
    RUN_SELECT_SQL,
    SCHEMA_SQL,
    SESSION_SELECT_SQL,
    ArchivedMessage,
    ArchivedRun,
    ArchivedSession,
    DiscoveryHit,
    ScrollWindow,
    UsageTotals,
    is_compaction_message,
    resolve_lineage_root,
    row_to_message,
    row_to_run,
    row_to_session,
    sanitize_fts5_query,
    slice_around_message,
)

__all__ = [
    "ArchivedMessage",
    "ArchivedRun",
    "ArchivedSession",
    "DiscoveryHit",
    "ScrollWindow",
    "SessionArchive",
    "UsageTotals",
]

_HIDDEN_SOURCES = ("subagent", "tool")
_FTS_SCAN_LIMIT = 300
_BOOKEND_SIZE = 3


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class SessionArchive:
    """Thread-safe SQLite + FTS5 archive for session transcripts, lineage, and usage."""

    def __init__(self, db_path: Path) -> None:
        raw_path = str(db_path)
        if raw_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(raw_path, check_same_thread=False, isolation_level="IMMEDIATE")
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA_SQL)
            cols = {
                str(r["name"]) for r in self._conn.execute("PRAGMA table_info(sessions)").fetchall()
            }
            if "workspace_dir" not in cols:
                self._conn.execute(
                    "ALTER TABLE sessions ADD COLUMN workspace_dir TEXT NOT NULL DEFAULT ''"
                )
            self._conn.commit()

    def _get_session_locked(self, session_id: str) -> ArchivedSession | None:
        row = self._conn.execute(
            f"{SESSION_SELECT_SQL} WHERE s.session_id = ?",
            (session_id,),
        ).fetchone()
        return row_to_session(row) if row is not None else None

    def _get_session_messages_locked(self, session_id: str) -> list[ArchivedMessage]:
        rows = self._conn.execute(
            """
            SELECT id, session_id, role, content, tool_name, message_uid, created_at
            FROM messages
            WHERE session_id = ?
            ORDER BY id ASC
            """,
            (session_id,),
        ).fetchall()
        return [row_to_message(row) for row in rows]

    def create_session(
        self,
        session_id: str,
        thread_id: str,
        *,
        source: str = "cli",
        model: str = "",
        parent_session_id: str | None = None,
        title: str = "",
        workspace_dir: str = "",
    ) -> ArchivedSession:
        """Create and persist a new archived session segment."""
        now = _utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO sessions (
                    session_id, thread_id, source, model, parent_session_id, title,
                    workspace_dir, started_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    thread_id,
                    source,
                    model,
                    parent_session_id,
                    title,
                    workspace_dir,
                    now,
                ),
            )
            session = self._get_session_locked(session_id)
            assert session is not None
            return session

    def get_active_session_for_thread(self, thread_id: str) -> ArchivedSession | None:
        """Return the latest open session segment for ``thread_id``, or ``None``."""
        with self._lock:
            row = self._conn.execute(
                f"""
                {SESSION_SELECT_SQL}
                WHERE s.thread_id = ? AND s.ended_at IS NULL
                ORDER BY s.started_at DESC, s.rowid DESC
                LIMIT 1
                """,
                (thread_id,),
            ).fetchone()
            return row_to_session(row) if row is not None else None

    def split_session_on_compression(
        self,
        thread_id: str,
        new_session_id: str,
        *,
        model: str = "",
    ) -> ArchivedSession:
        """Close the active segment as ``compression`` and start a linked child segment."""
        now = _utc_now()
        with self._lock, self._conn:
            previous = self.get_active_session_for_thread(thread_id)
            parent_session_id: str | None = None
            source = "cli"
            title = ""
            workspace_dir = ""
            resolved_model = model
            if previous is not None:
                parent_session_id = previous.session_id
                source = previous.source
                title = previous.title
                workspace_dir = previous.workspace_dir
                resolved_model = model or previous.model
                self._conn.execute(
                    """
                    UPDATE sessions
                    SET ended_at = ?, end_reason = 'compression'
                    WHERE session_id = ?
                    """,
                    (now, previous.session_id),
                )
            self._conn.execute(
                """
                INSERT INTO sessions (
                    session_id, thread_id, source, model, parent_session_id, title,
                    workspace_dir, started_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_session_id,
                    thread_id,
                    source,
                    resolved_model,
                    parent_session_id,
                    title,
                    workspace_dir,
                    now,
                ),
            )
            created = self._get_session_locked(new_session_id)
            assert created is not None
            return created

    def end_session(self, session_id: str, *, end_reason: str) -> None:
        """Mark an archived session as ended with ``end_reason``."""
        now = _utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE sessions SET ended_at = ?, end_reason = ? WHERE session_id = ?",
                (now, end_reason, session_id),
            )

    def set_title(self, session_id: str, title: str) -> None:
        """Update the human-readable title of an archived session."""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE sessions SET title = ? WHERE session_id = ?",
                (title, session_id),
            )

    def append_message(
        self,
        session_id: str,
        role: str,
        content: str,
        *,
        tool_name: str | None = None,
        message_uid: str | None = None,
    ) -> int:
        """Append a message to ``session_id``; idempotent when ``message_uid`` repeats."""
        now = _utc_now()
        with self._lock, self._conn:
            if message_uid is not None:
                existing = self._conn.execute(
                    "SELECT id FROM messages WHERE session_id = ? AND message_uid = ?",
                    (session_id, message_uid),
                ).fetchone()
                if existing is not None:
                    return int(existing["id"])
            cursor = self._conn.execute(
                """
                INSERT INTO messages (session_id, role, content, tool_name, message_uid, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (session_id, role, content, tool_name, message_uid, now),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def record_usage(
        self,
        session_id: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        tool_calls: int = 0,
    ) -> None:
        """Accumulate token and tool-call counts for ``session_id``."""
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE sessions
                SET
                    input_tokens = input_tokens + ?,
                    output_tokens = output_tokens + ?,
                    cache_read_tokens = cache_read_tokens + ?,
                    tool_calls = tool_calls + ?
                WHERE session_id = ?
                """,
                (input_tokens, output_tokens, cache_read_tokens, tool_calls, session_id),
            )

    def record_run(
        self,
        run_id: str,
        thread_id: str,
        *,
        session_id: str | None = None,
        source: str = "cli",
        model: str = "",
        started_at: str | None = None,
        ended_at: str | None = None,
        latency_ms: int = 0,
        stop_reason: str = "completed",
        input_tokens: int = 0,
        output_tokens: int = 0,
        cache_read_tokens: int = 0,
        tool_calls: int = 0,
        error_message: str | None = None,
    ) -> ArchivedRun:
        """Persist per-turn observability metadata, redacting secrets in ``error_message``."""
        now = _utc_now()
        started = started_at or now
        ended = ended_at or now
        sanitized_error = redact_secrets(error_message) if error_message is not None else None
        clamped_latency = max(0, int(latency_ms))
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO runs (
                    run_id,
                    thread_id,
                    session_id,
                    source,
                    model,
                    started_at,
                    ended_at,
                    latency_ms,
                    stop_reason,
                    input_tokens,
                    output_tokens,
                    cache_read_tokens,
                    tool_calls,
                    error_message
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    thread_id,
                    session_id,
                    source,
                    model,
                    started,
                    ended,
                    clamped_latency,
                    stop_reason,
                    int(input_tokens),
                    int(output_tokens),
                    int(cache_read_tokens),
                    int(tool_calls),
                    sanitized_error,
                ),
            )
            row = self._conn.execute(
                f"{RUN_SELECT_SQL} WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            assert row is not None
            return row_to_run(row)

    def list_runs(
        self,
        *,
        thread_id: str | None = None,
        limit: int = 20,
    ) -> list[ArchivedRun]:
        """Return newest-first archived run rows, optionally filtered by ``thread_id``."""
        if limit <= 0:
            return []
        with self._lock:
            if thread_id is not None:
                rows = self._conn.execute(
                    f"""
                    {RUN_SELECT_SQL}
                    WHERE thread_id = ?
                    ORDER BY started_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (thread_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"""
                    {RUN_SELECT_SQL}
                    ORDER BY started_at DESC, rowid DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [row_to_run(row) for row in rows]

    def get_usage_totals(self, session_id: str | None = None) -> UsageTotals:
        """Return aggregated token and tool-call totals for one or all sessions."""
        where_clause = "WHERE session_id = ?" if session_id is not None else ""
        params: tuple[str, ...] = (session_id,) if session_id is not None else ()
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT
                    COALESCE(SUM(input_tokens), 0) AS input_tokens,
                    COALESCE(SUM(output_tokens), 0) AS output_tokens,
                    COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,
                    COALESCE(SUM(tool_calls), 0) AS tool_calls,
                    COUNT(*) AS session_count
                FROM sessions
                {where_clause}
                """,
                params,
            ).fetchone()
            assert row is not None
            return UsageTotals(
                input_tokens=int(row["input_tokens"]),
                output_tokens=int(row["output_tokens"]),
                cache_read_tokens=int(row["cache_read_tokens"]),
                tool_calls=int(row["tool_calls"]),
                session_count=int(row["session_count"]),
            )

    def search_discover(
        self,
        query: str,
        *,
        limit: int = 5,
        window: int = 5,
        exclude_thread_id: str | None = None,
    ) -> list[DiscoveryHit]:
        """Search archived messages via FTS5 with lineage dedup and cron demotion."""
        if limit <= 0:
            return []
        fts_query = sanitize_fts5_query(query)
        if fts_query is None:
            return []

        with self._lock:
            params: list[object] = [fts_query]
            exclude_clause = ""
            if exclude_thread_id is not None:
                exclude_clause = "AND s.thread_id != ?"
                params.append(exclude_thread_id)
            params.append(_FTS_SCAN_LIMIT)

            rows = self._conn.execute(
                f"""
                SELECT
                    m.id AS message_id,
                    m.session_id AS session_id,
                    s.thread_id AS thread_id,
                    s.source AS source,
                    s.title AS title,
                    s.started_at AS started_at,
                    bm25(messages_fts) AS bm25_score
                FROM messages_fts
                JOIN messages m ON m.id = messages_fts.rowid
                JOIN sessions s ON s.session_id = m.session_id
                WHERE messages_fts MATCH ?
                  AND s.source NOT IN ('subagent', 'tool')
                  {exclude_clause}
                ORDER BY
                    CASE WHEN s.source = 'cron' THEN 1 ELSE 0 END ASC,
                    bm25(messages_fts) ASC,
                    m.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()

            if not rows:
                return []

            parent_rows = self._conn.execute(
                "SELECT session_id, parent_session_id FROM sessions"
            ).fetchall()
            parent_map = {r["session_id"]: r["parent_session_id"] for r in parent_rows}

            ranked = sorted(
                rows,
                key=lambda r: (
                    1 if r["source"] == "cron" else 0,
                    float(r["bm25_score"]),
                    -int(r["message_id"]),
                ),
            )

            seen_roots: set[str] = set()
            hits: list[DiscoveryHit] = []
            for row in ranked:
                if row["source"] in _HIDDEN_SOURCES:
                    continue
                session_id = row["session_id"]
                root_id = resolve_lineage_root(session_id, parent_map)
                if root_id in seen_roots:
                    continue
                seen_roots.add(root_id)

                matched_id = int(row["message_id"])
                session_msgs = self._get_session_messages_locked(session_id)
                anchor_msgs, _, _ = slice_around_message(session_msgs, matched_id, window)

                clean_msgs = [m for m in session_msgs if not is_compaction_message(m.content)]
                bookend_start = clean_msgs[:_BOOKEND_SIZE]
                start_ids = {m.id for m in bookend_start}
                bookend_end = [m for m in clean_msgs[-_BOOKEND_SIZE:] if m.id not in start_ids]

                hits.append(
                    DiscoveryHit(
                        session_id=session_id,
                        thread_id=row["thread_id"],
                        source=row["source"],
                        title=row["title"],
                        started_at=row["started_at"],
                        score=-float(row["bm25_score"]),
                        matched_message_id=matched_id,
                        anchor_messages=anchor_msgs,
                        bookend_start=bookend_start,
                        bookend_end=bookend_end,
                    )
                )
                if len(hits) >= limit:
                    break

            return hits

    def scroll_messages(
        self,
        session_id: str,
        around_message_id: int,
        *,
        window: int = 5,
    ) -> ScrollWindow:
        """Return ``±window`` messages around ``around_message_id`` within ``session_id``."""
        with self._lock:
            session = self._get_session_locked(session_id)
            if session is None:
                raise ValueError(f"Session {session_id!r} not found.")
            messages = self._get_session_messages_locked(session_id)
            sliced, has_more_before, has_more_after = slice_around_message(
                messages, around_message_id, window
            )
            return ScrollWindow(
                session=session,
                around_message_id=around_message_id,
                messages=sliced,
                has_more_before=has_more_before,
                has_more_after=has_more_after,
            )

    def browse_sessions(
        self,
        *,
        limit: int = 10,
        include_cron: bool = True,
    ) -> list[ArchivedSession]:
        """List recent user-facing archived sessions ordered newest-first."""
        if limit <= 0:
            return []
        with self._lock:
            cron_filter = "" if include_cron else "AND s.source != 'cron'"
            rows = self._conn.execute(
                f"""
                {SESSION_SELECT_SQL}
                WHERE s.source NOT IN ('subagent', 'tool')
                  {cron_filter}
                ORDER BY s.started_at DESC, s.rowid DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [row_to_session(row) for row in rows]

    def get_session_transcript(
        self, session_id: str
    ) -> tuple[ArchivedSession, list[ArchivedMessage]] | None:
        """Return `(session, messages)` by exact ID or unique prefix, or `None` if absent."""
        cleaned = session_id.strip()
        if not cleaned:
            return None
        with self._lock:
            session = self._get_session_locked(cleaned)
            if session is None:
                escaped = (
                    cleaned.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                )
                rows = self._conn.execute(
                    f"""
                    {SESSION_SELECT_SQL}
                    WHERE s.session_id LIKE ? ESCAPE '\\'
                    ORDER BY s.started_at DESC, s.rowid DESC
                    LIMIT 2
                    """,
                    (escaped,),
                ).fetchall()
                if len(rows) == 1:
                    session = row_to_session(rows[0])
            if session is None:
                return None
            messages = self._get_session_messages_locked(session.session_id)
            return session, messages

    def list_threads(
        self,
        *,
        limit: int = 50,
        include_cron: bool = False,
    ) -> list[ArchivedSession]:
        """Return newest-first conversations deduplicated by `thread_id` with total msg counts."""
        if limit <= 0:
            return []
        with self._lock:
            cron_filter = "" if include_cron else "AND s.source != 'cron'"
            rows = self._conn.execute(
                f"""
                {SESSION_SELECT_SQL}
                WHERE s.source NOT IN ('subagent', 'tool')
                  {cron_filter}
                ORDER BY s.started_at DESC, s.rowid DESC
                """,
            ).fetchall()

            grouped: dict[str, list[ArchivedSession]] = {}
            order: list[str] = []
            for row in rows:
                sess = row_to_session(row)
                if sess.thread_id not in grouped:
                    grouped[sess.thread_id] = []
                    order.append(sess.thread_id)
                grouped[sess.thread_id].append(sess)

            result: list[ArchivedSession] = []
            for tid in order[:limit]:
                segs = grouped[tid]
                latest = segs[0]
                total_msgs = sum(s.message_count for s in segs)
                title = next((s.title for s in segs if s.title.strip()), "")
                if not title:
                    first_user = self._conn.execute(
                        """
                        SELECT m.content
                        FROM messages m
                        JOIN sessions s ON s.session_id = m.session_id
                        WHERE s.thread_id = ? AND m.role = 'user' AND TRIM(m.content) != ''
                        ORDER BY m.id ASC
                        LIMIT 1
                        """,
                        (tid,),
                    ).fetchone()
                    if first_user is not None:
                        snippet = " ".join(str(first_user["content"]).splitlines()).strip()
                        title = snippet[:48] + ("…" if len(snippet) > 48 else "")
                result.append(
                    ArchivedSession(
                        session_id=latest.session_id,
                        thread_id=latest.thread_id,
                        source=latest.source,
                        model=latest.model,
                        title=title,
                        parent_session_id=latest.parent_session_id,
                        started_at=latest.started_at,
                        ended_at=latest.ended_at,
                        end_reason=latest.end_reason,
                        input_tokens=sum(s.input_tokens for s in segs),
                        output_tokens=sum(s.output_tokens for s in segs),
                        cache_read_tokens=sum(s.cache_read_tokens for s in segs),
                        tool_calls=sum(s.tool_calls for s in segs),
                        message_count=total_msgs,
                        workspace_dir=next((s.workspace_dir for s in segs if s.workspace_dir), ""),
                    )
                )
            return result

    def get_thread_transcript(
        self, thread_id: str
    ) -> tuple[ArchivedSession, list[ArchivedMessage]] | None:
        """Return `(latest_session, merged_messages)` across all segments of `thread_id`."""
        cleaned = thread_id.strip()
        if not cleaned:
            return None
        with self._lock:
            rows = self._conn.execute(
                f"""
                {SESSION_SELECT_SQL}
                WHERE s.thread_id = ?
                ORDER BY s.started_at ASC, s.rowid ASC
                """,
                (cleaned,),
            ).fetchall()
            if not rows:
                return None
            segs = [row_to_session(r) for r in rows]
            latest = segs[-1]
            msg_rows = self._conn.execute(
                """
                SELECT m.id, m.session_id, m.role, m.content, m.tool_name, m.message_uid, m.created_at
                FROM messages m
                JOIN sessions s ON s.session_id = m.session_id
                WHERE s.thread_id = ?
                ORDER BY m.id ASC
                """,
                (cleaned,),
            ).fetchall()
            messages = [row_to_message(r) for r in msg_rows]
            return latest, messages

    def delete_thread(self, thread_id: str) -> int:
        """Delete all archived session segments and messages for `thread_id`."""
        cleaned = thread_id.strip()
        if not cleaned:
            return 0
        with self._lock, self._conn:
            seg_rows = self._conn.execute(
                "SELECT session_id FROM sessions WHERE thread_id = ?",
                (cleaned,),
            ).fetchall()
            if not seg_rows:
                self._conn.execute(
                    "DELETE FROM runs WHERE thread_id = ?",
                    (cleaned,),
                )
                return 0
            seg_ids = [str(r["session_id"]) for r in seg_rows]
            placeholders = ",".join("?" for _ in seg_ids)
            self._conn.execute(
                f"UPDATE sessions SET parent_session_id = NULL WHERE parent_session_id IN ({placeholders})",
                seg_ids,
            )
            self._conn.execute(
                "DELETE FROM runs WHERE thread_id = ?",
                (cleaned,),
            )
            cur = self._conn.execute(
                "DELETE FROM sessions WHERE thread_id = ?",
                (cleaned,),
            )
            return int(cur.rowcount or len(seg_ids))

    def rename_thread(self, thread_id: str, title: str) -> bool:
        """Update the display title for all segments of `thread_id`."""
        cleaned_tid = thread_id.strip()
        cleaned_title = title.strip()
        if not cleaned_tid or not cleaned_title:
            return False
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE sessions SET title = ? WHERE thread_id = ?",
                (cleaned_title, cleaned_tid),
            )
            return bool(cur.rowcount)

    def set_thread_archived(self, thread_id: str, *, archived: bool) -> bool:
        """Mark or unmark `thread_id` as user-archived without deleting its history."""
        cleaned_tid = thread_id.strip()
        if not cleaned_tid:
            return False
        with self._lock, self._conn:
            if archived:
                now = _utc_now()
                cur = self._conn.execute(
                    """
                    UPDATE sessions
                    SET end_reason = 'archived', ended_at = COALESCE(ended_at, ?)
                    WHERE thread_id = ?
                    """,
                    (now, cleaned_tid),
                )
                return bool(cur.rowcount)
            latest = self._conn.execute(
                """
                SELECT session_id FROM sessions
                WHERE thread_id = ?
                ORDER BY started_at DESC, rowid DESC
                LIMIT 1
                """,
                (cleaned_tid,),
            ).fetchone()
            if latest is None:
                return False
            self._conn.execute(
                "UPDATE sessions SET end_reason = NULL, ended_at = NULL WHERE session_id = ?",
                (str(latest["session_id"]),),
            )
            return True

    def close(self) -> None:
        """Close the underlying SQLite connection (idempotent)."""
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True
