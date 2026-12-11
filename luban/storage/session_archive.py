"""线程安全的 SQLite + FTS5 会话归档库：负责保存对话历史、压缩分段链、运行指标与跨会话检索。

背景与痛点：
    LangGraph 的 SQLite checkpointer 专为图状态断点恢复设计，不适合做跨会话全文检索、长期 Token
    统计或面向用户的历史线程管理；此外 CLI、Web 工作台与后台中间件会在多线程下并发访问同一个归档
    库，如果缺少线程锁、消息幂等去重和压缩分段机制，就会出现写锁冲突、重复入库或超长对话难以检索
    的问题。

核心设计：
    - `SessionArchive` 使用 `threading.RLock` 串行化访问单个 `sqlite3.Connection`，并开启 WAL
      日志模式、外键约束和 5000ms 忙等待超时；
    - 用 `thread_id` 标识一整场对话，遇到上下文压缩时通过 `split_session_on_compression` 关闭
      旧分段并新建子分段（`S1 → S2 → S3`，通过 `parent_session_id` 串成链）：底层分段保存方便
      控制检索粒度和单段用量统计，对外浏览和回看完整对话时按 `thread_id` 无损合并；
    - 消息追加通过 `(session_id, message_uid)` 实现幂等去重；轮次错误在写入 `runs` 表前统一经
      `redact_secrets` 脱敏密钥；
    - `search_discover` 基于 SQLite FTS5 与 BM25 相关性检索，自动隐藏 `subagent`/`tool` 来源、
      把 `cron` 降权排在人工对话之后，并按分段链根 `session_id` 去重。
"""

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
    """返回当前 UTC 时间的 ISO 8601 字符串。"""
    return datetime.now(UTC).isoformat()


class SessionArchive:
    """基于 SQLite 与 FTS5 的线程安全会话归档管理器。

    功能描述：
        封装 `sessions`、`messages`、`messages_fts` 和 `runs` 表的初始化、列迁移、事务写入、
        用量统计、FTS5 跨会话全文检索，以及按单分段或按 `thread_id` 维度的历史浏览、重命名、
        归档状态切换与级联删除。

    Attributes:
        _lock: 保护单连接并发读写的 `threading.RLock` 可重入锁。
        _closed: 标记底层 SQLite 连接是否已关闭的布尔值。
        _conn: 开启 `sqlite3.Row` 与 `IMMEDIATE` 事务级别的底层数据库连接。
    """

    def __init__(self, db_path: Path) -> None:
        """打开 SQLite 会话归档库并初始化表结构与触发器。

        功能描述：
            当 `db_path` 不是 `:memory:` 时自动创建缺失的父目录，以 `check_same_thread=False` 和
            `isolation_level="IMMEDIATE"` 打开连接，随后调用 `_init_schema()` 完成建表与兼容迁移。

        Args:
            db_path: SQLite 数据库文件路径；传入 `Path(":memory:")` 时使用内存数据库。
        """
        raw_path = str(db_path)
        if raw_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._closed = False
        self._conn = sqlite3.connect(raw_path, check_same_thread=False, isolation_level="IMMEDIATE")
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        """配置 SQLite PRAGMA、执行建表脚本并补齐旧库缺失的列。

        功能描述：
            开启 WAL 模式、外键级联与 5000ms `busy_timeout`，执行 `SCHEMA_SQL` 创建表、索引与
            FTS5 同步触发器；若旧版本数据库的 `sessions` 表缺少 `workspace_dir` 列，则自动
            `ALTER TABLE` 补齐。
        """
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
        """在已持有 `_lock` 的前提下按主键 `session_id` 查询单个会话分段。

        Args:
            session_id: 目标会话分段 ID。

        Returns:
            ArchivedSession | None: 查到时返回会话分段对象，不存在时返回 `None`。
        """
        row = self._conn.execute(
            f"{SESSION_SELECT_SQL} WHERE s.session_id = ?",
            (session_id,),
        ).fetchone()
        return row_to_session(row) if row is not None else None

    def _get_session_messages_locked(self, session_id: str) -> list[ArchivedMessage]:
        """在已持有 `_lock` 的前提下按 `id` 升序查询单个会话分段的全部消息。

        Args:
            session_id: 目标会话分段 ID。

        Returns:
            list[ArchivedMessage]: 该分段内按写入顺序排列的消息列表。
        """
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
        """创建并保存一条新的归档会话分段记录。

        Args:
            session_id: 新会话分段的唯一主键 ID。
            thread_id: 所属对话线程 ID。
            source: 会话来源标识，默认 `"cli"`。
            model: 本分段使用的模型名称，默认空字符串。
            parent_session_id: 上一段的 `session_id`（非压缩子段时为 `None`）。
            title: 初始会话标题，默认空字符串。
            workspace_dir: 关联的工作区目录路径，默认空字符串。

        Returns:
            ArchivedSession: 刚写入数据库的会话分段对象。
        """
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
        """查询指定 `thread_id` 下最新一条未结束（`ended_at IS NULL`）的会话分段。

        Args:
            thread_id: 目标对话线程 ID。

        Returns:
            ArchivedSession | None: 找到活动分段时返回该对象，否则返回 `None`。
        """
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
        """在上下文压缩点关闭当前活动分段，并创建挂接在其下的新分段。

        功能描述：
            在单个写事务内查找 `thread_id` 当前未结束的活动分段：若存在则将其 `ended_at` 设为当前
            时间、`end_reason` 记为 `'compression'`，并继承原分段的 `source`、`title`、
            `workspace_dir` 和回退 `model`，创建 `parent_session_id` 指向旧分段的新分段；若此前
            没有活动分段，则以默认值直接创建新的根分段。

        Args:
            thread_id: 发生上下文压缩的对话线程 ID。
            new_session_id: 待创建的新会话分段 ID。
            model: 新分段使用的模型名；为空时沿用上一段的 `model`。

        Returns:
            ArchivedSession: 新建的归档会话分段对象。
        """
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
        """将指定归档会话分段标记为已结束并记录结束原因。

        Args:
            session_id: 目标会话分段 ID。
            end_reason: 结束原因标签（如 `"user_exit"`、`"compression"`、`"archived"`）。
        """
        now = _utc_now()
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE sessions SET ended_at = ?, end_reason = ? WHERE session_id = ?",
                (now, end_reason, session_id),
            )

    def set_title(self, session_id: str, title: str) -> None:
        """更新单个归档会话分段的可读标题。

        Args:
            session_id: 目标会话分段 ID。
            title: 新的展示标题。
        """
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
        """向指定会话分段追加一条消息；重复传入相同 `message_uid` 时保持幂等。

        功能描述：
            当 `message_uid` 非空且同一 `session_id` 下已存在对应记录时，直接返回已有消息的 `id`
            而不重复写入；否则插入新行（同时由数据库触发器同步更新 `messages_fts` 索引）并返回自增 `id`。

        Args:
            session_id: 目标归档会话分段 ID。
            role: 消息角色（如 `"user"`、`"assistant"`、`"tool"`）。
            content: 消息纯文本内容。
            tool_name: 可选的工具名称。
            message_uid: 可选的幂等去重唯一标识。

        Returns:
            int: 已有或新插入消息的数据库自增主键 `id`。
        """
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
        """为指定会话分段累加 Token 消耗与工具调用计数。

        Args:
            session_id: 目标归档会话分段 ID。
            input_tokens: 本次新增输入 Token 数。
            output_tokens: 本次新增输出 Token 数。
            cache_read_tokens: 本次新增缓存读取 Token 数。
            tool_calls: 本次新增工具调用次数。
        """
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
        """记录单次 Agent 轮次的运行指标，并在入库前对 `error_message` 做密钥脱敏。

        功能描述：
            `started_at` 或 `ended_at` 未传入时回退为当前 UTC 时间；`latency_ms` 自动截断为不小于
            0 的整数；`error_message` 非空时先经 `redact_secrets` 脱敏再写入 `runs` 表。

        Args:
            run_id: 本轮执行的唯一标识。
            thread_id: 所属对话线程 ID。
            session_id: 关联的归档会话分段 ID，可为 `None`。
            source: 调用来源（如 `"cli"`、`"web"`、`"cron"`）。
            model: 本轮使用的模型名。
            started_at: 轮次开始时间（UTC ISO 字符串），省略时取当前时间。
            ended_at: 轮次结束时间（UTC ISO 字符串），省略时取当前时间。
            latency_ms: 本轮执行耗时（毫秒）。
            stop_reason: 结束原因，默认 `"completed"`。
            input_tokens: 输入 Token 数。
            output_tokens: 输出 Token 数。
            cache_read_tokens: 缓存读取 Token 数。
            tool_calls: 工具调用次数。
            error_message: 可选的异常信息（入库前自动脱敏）。

        Returns:
            ArchivedRun: 刚写入数据库的轮次运行记录对象。
        """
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
        """按开始时间倒序返回最近的轮次运行记录，可按 `thread_id` 过滤。

        Args:
            thread_id: 指定时仅返回该对话线程的运行记录；为 `None` 时返回全库记录。
            limit: 最多返回条数；小于等于 0 时直接返回空列表。

        Returns:
            list[ArchivedRun]: 按最新优先排列的轮次运行记录列表。
        """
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
        """汇总单个会话分段或全库所有会话分段的 Token 与工具调用总数。

        Args:
            session_id: 指定时只统计该会话分段；为 `None` 时汇总整个 `sessions` 表。

        Returns:
            UsageTotals: 汇总后的 Token 消耗、工具调用次数与分段数。
        """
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
        """基于 SQLite FTS5 全文检索历史消息，按压缩分段链去重并降低 `cron` 权重。

        功能描述：
            1. 先调用 `sanitize_fts5_query` 安全转义查询词；
            2. 在 `messages_fts` 上扫描最多 `_FTS_SCAN_LIMIT` 条命中，排除 `subagent`/`tool`
               来源及可选的 `exclude_thread_id`，将 `cron` 排在人工对话之后，再按 BM25 相关性与
               消息新旧排序；
            3. 通过 `resolve_lineage_root` 把命中归并到压缩分段链的根 `session_id` 去重，同一链条
               只保留排在最前的 1 条命中；
            4. 为每条保留命中拼装锚点前后 `window` 条消息，以及过滤掉压缩摘要后的开头前 3 条
               （`bookend_start`）和末尾不重叠的后 3 条（`bookend_end`）消息。

        Args:
            query: 用户或检索工具传入的原始搜索关键词。
            limit: 最多返回的命中条数；小于等于 0 时直接返回空列表。
            window: 每条命中围绕锚点消息前后各自截取的消息条数，默认 5。
            exclude_thread_id: 可选的排除线程 ID（用于检索历史时跳过当前正在进行的对话）。

        Returns:
            list[DiscoveryHit]: 按排序优先级排列的跨会话检索命中列表。
        """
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
        """在指定会话分段内截取锚点消息前后各 `window` 条消息用于上下文翻页。

        Args:
            session_id: 目标归档会话分段 ID。
            around_message_id: 作为窗口中心的锚点消息主键 `id`。
            window: 锚点前后各自扩展的消息条数，默认 5。

        Returns:
            ScrollWindow: 包含会话元数据、消息切片及前后边界标记的翻页结果。

        Raises:
            ValueError: 当 `session_id` 不存在，或 `around_message_id` 不在该分段内时抛出。
        """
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
        """按开始时间倒序列出面向用户的归档会话分段。

        功能描述：
            自动过滤 `subagent` 与 `tool` 内部来源分段；当 `include_cron=False` 时同时过滤 `cron`
            定时任务会话。

        Args:
            limit: 最多返回的会话分段条数；小于等于 0 时返回空列表。
            include_cron: 是否包含 `source='cron'` 的定时任务会话，默认 `True`。

        Returns:
            list[ArchivedSession]: 按最新优先排列的归档会话分段列表。
        """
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
        """按完整 `session_id` 或唯一前缀查询单个会话分段及其全部消息。

        功能描述：
            先尝试精确匹配 `session_id`；未命中时对通配符转义后做前缀 `LIKE` 查询，仅当恰好命中
            1 条记录时采纳，避免存在歧义的短前缀误返回其他会话。

        Args:
            session_id: 完整会话分段 ID 或其唯一前缀。

        Returns:
            tuple[ArchivedSession, list[ArchivedMessage]] | None: 找到时返回 `(session, messages)`；
                输入为空、未找到或前缀匹配到多条时返回 `None`。
        """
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
        """按 `thread_id` 去重并聚合全部分段，返回最新活跃优先的对话列表。

        功能描述：
            排除 `subagent`、`tool`（以及 `include_cron=False` 时的 `cron`）后，将同一 `thread_id`
            下因压缩切分产生的多个分段合并为一条汇总 `ArchivedSession`：沿用最新分段的基础字段，累加
            所有分段的 `message_count`、Token 和工具调用次数，优先选取已有非空 `title`，缺失时取该
            线程首条非空 `user` 消息的前 48 个字符作为兜底标题。

        Args:
            limit: 最多返回的对话线程数；小于等于 0 时返回空列表。
            include_cron: 是否包含定时任务对话，默认 `False`。

        Returns:
            list[ArchivedSession]: 按最近分段活跃时间倒序排列的聚合对话列表。
        """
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
        """查询指定 `thread_id` 的最新分段元数据以及跨全部分段合并后的完整消息记录。

        功能描述：
            按分段创建时间升序取出最新分段作为代表 `ArchivedSession`，再将该线程所有分段的归档消息
            按 `messages.id` 升序一次性查出返回。

        Args:
            thread_id: 目标对话线程 ID。

        Returns:
            tuple[ArchivedSession, list[ArchivedMessage]] | None: 查到时返回
                `(latest_session, merged_messages)`；输入为空或线程不存在时返回 `None`。
        """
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
        """删除指定 `thread_id` 关联的全部会话分段、消息及轮次运行记录。

        功能描述：
            先将其他记录中指向待删分段的 `parent_session_id` 外键置空以避免约束冲突，再删除该线程
            的 `runs` 与 `sessions` 行（关联的 `messages` 借外键 `ON DELETE CASCADE` 自动级联删除）。

        Args:
            thread_id: 待删除的对话线程 ID。

        Returns:
            int: 实际删除的 `sessions` 分段记录条数；输入为空或不存在会话时返回 `0`。
        """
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
        """统一更新指定 `thread_id` 下所有会话分段的展示标题。

        Args:
            thread_id: 目标对话线程 ID。
            title: 新的对话标题（自动去除首尾空白）。

        Returns:
            bool: 至少更新了 1 条分段记录时返回 `True`；参数为空或未找到线程时返回 `False`。
        """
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
        """标记或取消指定 `thread_id` 的用户归档状态，不删除任何历史记录。

        功能描述：
            当 `archived=True` 时，将该线程所有分段的 `end_reason` 更新为 `'archived'` 并为尚未结束
            的分段补齐 `ended_at`；当 `archived=False` 时，仅将最新分段的 `end_reason` 和
            `ended_at` 置回 `NULL` 以恢复活动状态。

        Args:
            thread_id: 目标对话线程 ID。
            archived: `True` 表示设为已归档，`False` 表示取消归档并恢复最新分段。

        Returns:
            bool: 目标线程存在且更新成功时返回 `True`，否则返回 `False`。
        """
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
        """幂等关闭底层 SQLite 数据库连接，重复调用安全无副作用。"""
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True
