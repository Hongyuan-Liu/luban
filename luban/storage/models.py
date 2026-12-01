"""Data models and pure query/window helpers for the session archive."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from dataclasses import dataclass

_COMPACTION_PREFIXES = ("[CONTEXT COMPACTION", "[CONTEXT SUMMARY]:")
_MAX_FTS_TOKENS = 32
_TOKEN_RE = re.compile(r"[^\W_]+")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'cli',
    model TEXT NOT NULL DEFAULT '',
    parent_session_id TEXT REFERENCES sessions(session_id),
    title TEXT NOT NULL DEFAULT '',
    workspace_dir TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT,
    end_reason TEXT,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sessions_thread ON sessions(thread_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_started ON sessions(started_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(session_id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    tool_name TEXT,
    message_uid TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(session_id, message_uid)
);
CREATE INDEX IF NOT EXISTS idx_messages_session_id ON messages(session_id, id);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content,
    content='messages',
    content_rowid='id',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content);
END;
CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content);
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    session_id TEXT,
    source TEXT NOT NULL,
    model TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    stop_reason TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    tool_calls INTEGER NOT NULL DEFAULT 0,
    error_message TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_thread_started ON runs(thread_id, started_at DESC);
"""

RUN_SELECT_SQL = """
SELECT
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
FROM runs
"""

SESSION_SELECT_SQL = """
SELECT
    s.session_id,
    s.thread_id,
    s.source,
    s.model,
    s.parent_session_id,
    s.title,
    s.workspace_dir,
    s.started_at,
    s.ended_at,
    s.end_reason,
    s.input_tokens,
    s.output_tokens,
    s.cache_read_tokens,
    s.tool_calls,
    (SELECT COUNT(*) FROM messages m WHERE m.session_id = s.session_id) AS message_count
FROM sessions s
"""


@dataclass(frozen=True, slots=True)
class ArchivedRun:
    """Observability telemetry for a single agent turn execution."""

    run_id: str
    thread_id: str
    session_id: str | None
    source: str
    model: str
    started_at: str
    ended_at: str
    latency_ms: int
    stop_reason: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    tool_calls: int
    error_message: str | None


@dataclass(frozen=True, slots=True)
class ArchivedSession:
    """Metadata and usage totals for a single archived session segment."""

    session_id: str
    thread_id: str
    source: str
    model: str
    title: str
    parent_session_id: str | None
    started_at: str
    ended_at: str | None
    end_reason: str | None
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    tool_calls: int
    message_count: int = 0
    workspace_dir: str = ""


@dataclass(frozen=True, slots=True)
class ArchivedMessage:
    """A single persisted message inside an archived session."""

    id: int
    session_id: str
    role: str
    content: str
    tool_name: str | None
    message_uid: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class DiscoveryHit:
    """Ranked FTS5 search hit with anchor window and compaction-free bookends."""

    session_id: str
    thread_id: str
    source: str
    title: str
    started_at: str
    score: float
    matched_message_id: int
    anchor_messages: list[ArchivedMessage]
    bookend_start: list[ArchivedMessage]
    bookend_end: list[ArchivedMessage]


@dataclass(frozen=True, slots=True)
class ScrollWindow:
    """Contiguous slice of messages centered around an anchor message."""

    session: ArchivedSession
    around_message_id: int
    messages: list[ArchivedMessage]
    has_more_before: bool
    has_more_after: bool


@dataclass(frozen=True, slots=True)
class UsageTotals:
    """Aggregated token and tool-call counters across one or all sessions."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    tool_calls: int
    session_count: int


def sanitize_fts5_query(raw_query: str) -> str | None:
    """Tokenize and quote raw text so arbitrary punctuation/operators never break FTS5."""
    normalized = unicodedata.normalize("NFC", raw_query)
    tokens = _TOKEN_RE.findall(normalized)[:_MAX_FTS_TOKENS]
    if not tokens:
        return None
    return " ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens)


def is_compaction_message(content: str) -> bool:
    """Return True when ``content`` is an auto-generated compaction/summary prefix."""
    return content.lstrip().startswith(_COMPACTION_PREFIXES)


def row_to_session(row: sqlite3.Row) -> ArchivedSession:
    """Convert a SQLite row into an ``ArchivedSession``."""
    return ArchivedSession(
        session_id=row["session_id"],
        thread_id=row["thread_id"],
        source=row["source"],
        model=row["model"],
        title=row["title"],
        parent_session_id=row["parent_session_id"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        end_reason=row["end_reason"],
        input_tokens=int(row["input_tokens"]),
        output_tokens=int(row["output_tokens"]),
        cache_read_tokens=int(row["cache_read_tokens"]),
        tool_calls=int(row["tool_calls"]),
        message_count=int(row["message_count"]),
        workspace_dir=str(row["workspace_dir"]) if "workspace_dir" in set(row.keys()) else "",
    )


def row_to_message(row: sqlite3.Row) -> ArchivedMessage:
    """Convert a SQLite row into an ``ArchivedMessage``."""
    return ArchivedMessage(
        id=int(row["id"]),
        session_id=row["session_id"],
        role=row["role"],
        content=row["content"],
        tool_name=row["tool_name"],
        message_uid=row["message_uid"],
        created_at=row["created_at"],
    )


def row_to_run(row: sqlite3.Row) -> ArchivedRun:
    """Convert a SQLite row into an ``ArchivedRun``."""
    return ArchivedRun(
        run_id=row["run_id"],
        thread_id=row["thread_id"],
        session_id=row["session_id"],
        source=row["source"],
        model=row["model"],
        started_at=row["started_at"],
        ended_at=row["ended_at"],
        latency_ms=int(row["latency_ms"]),
        stop_reason=row["stop_reason"],
        input_tokens=int(row["input_tokens"]),
        output_tokens=int(row["output_tokens"]),
        cache_read_tokens=int(row["cache_read_tokens"]),
        tool_calls=int(row["tool_calls"]),
        error_message=row["error_message"],
    )


def resolve_lineage_root(session_id: str, parent_map: dict[str, str | None]) -> str:
    """Walk ``parent_session_id`` links to the root session with cycle protection."""
    current = session_id
    visited: set[str] = set()
    while current not in visited:
        visited.add(current)
        parent = parent_map.get(current)
        if not parent or parent in visited:
            return current
        current = parent
    return current


def slice_around_message(
    messages: list[ArchivedMessage],
    around_message_id: int,
    window: int,
) -> tuple[list[ArchivedMessage], bool, bool]:
    """Slice ``±window`` messages around ``around_message_id`` and report boundary flags."""
    index = next((i for i, msg in enumerate(messages) if msg.id == around_message_id), None)
    if index is None:
        raise ValueError(f"Message {around_message_id} not found in session.")
    safe_window = max(0, window)
    start = max(0, index - safe_window)
    end = min(len(messages), index + safe_window + 1)
    return messages[start:end], start > 0, end < len(messages)
