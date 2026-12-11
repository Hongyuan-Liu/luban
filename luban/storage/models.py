"""会话归档库的数据表定义、只读结果模型以及纯查询与切片辅助函数。

背景与痛点：
    会话归档涉及建表 DDL、复用度高的查询片段、多种返回结构体，以及 FTS5 查询词转义、压缩摘要识别、
    分段链追溯与消息窗口截取等无状态逻辑；把它们从 `SessionArchive` 中独立出来，可以让主存储类专注
    SQLite 事务与线程锁控制，同时让纯函数便于直接做单元测试。

核心设计：
    - `SCHEMA_SQL` 声明 `sessions`、`messages`、`messages_fts`（FTS5 全文索引及增删改同步触发器）
      和 `runs` 四类表与索引，辅以 `RUN_SELECT_SQL`、`SESSION_SELECT_SQL` 复用查询列清单；
    - `ArchivedRun`、`ArchivedSession`、`ArchivedMessage`、`DiscoveryHit`、`ScrollWindow`、
      `UsageTotals` 统一定义为 `frozen=True, slots=True` 的不可变数据类；
    - 纯辅助函数覆盖 FTS5 安全分词（`sanitize_fts5_query`）、压缩消息判定
      （`is_compaction_message`）、SQLite 行转模型、`parent_session_id` 根分段查找
      （`resolve_lineage_root`）以及按消息 ID 截取前后窗口（`slice_around_message`）。
"""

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
    """单次 Agent 轮次执行的运行遥测与错误记录。

    Attributes:
        run_id: 单次轮次执行的唯一标识。
        thread_id: 所属对话线程 ID。
        session_id: 关联的归档会话分段 ID（未绑定分段时为 `None`）。
        source: 触发来源（如 `"cli"`、`"web"`、`"cron"`）。
        model: 本轮使用的模型名称。
        started_at: 轮次开始时间（UTC ISO 8601 字符串）。
        ended_at: 轮次结束时间（UTC ISO 8601 字符串）。
        latency_ms: 本轮耗时（毫秒，不小于 0）。
        stop_reason: 本轮结束原因（如 `"completed"`、`"error"`）。
        input_tokens: 本轮输入 Token 数。
        output_tokens: 本轮输出 Token 数。
        cache_read_tokens: 本轮命中提示词缓存的 Token 数。
        tool_calls: 本轮调用工具的总次数。
        error_message: 脱敏后的错误信息；正常结束时为 `None`。
    """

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
    """单个归档会话分段（或按 `thread_id` 合并后的对话）元数据与用量统计。

    Attributes:
        session_id: 当前会话分段的主键 ID。
        thread_id: 所属完整对话的线程 ID，同场对话压缩切出的多个分段共享同一 `thread_id`。
        source: 会话来源（如 `"cli"`、`"web"`、`"cron"`、`"subagent"`）。
        model: 该分段使用的模型名称。
        title: 面向用户的会话标题。
        parent_session_id: 压缩切分前的上一分段 `session_id`；根分段为 `None`。
        started_at: 分段开始时间（UTC ISO 8601 字符串）。
        ended_at: 分段结束时间；仍在活动中时为 `None`。
        end_reason: 分段结束原因（如 `"compression"`、`"archived"`）；未结束时为 `None`。
        input_tokens: 累计输入 Token 数。
        output_tokens: 累计输出 Token 数。
        cache_read_tokens: 累计缓存读取 Token 数。
        tool_calls: 累计工具调用次数。
        message_count: 该分段（或聚合线程）包含的归档消息总数。
        workspace_dir: 关联的工作区目录路径字符串。
    """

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
    """归档会话中的单条持久化消息记录。

    Attributes:
        id: SQLite `messages` 表自增主键，决定同一会话内消息的严格先后顺序。
        session_id: 所属归档会话分段 ID。
        role: 消息角色（如 `"user"`、`"assistant"`、`"tool"`）。
        content: 消息纯文本内容。
        tool_name: 工具消息对应的工具名称；非工具消息为 `None`。
        message_uid: 用于同一分段内幂等去重的稳定消息唯一键；可为 `None`。
        created_at: 消息写入时间（UTC ISO 8601 字符串）。
    """

    id: int
    session_id: str
    role: str
    content: str
    tool_name: str | None
    message_uid: str | None
    created_at: str


@dataclass(frozen=True, slots=True)
class DiscoveryHit:
    """FTS5 跨会话全文检索的单条命中结果及附带上下文片段。

    Attributes:
        session_id: 命中消息所在的归档会话分段 ID。
        thread_id: 命中消息所属对话线程 ID。
        source: 会话来源标识。
        title: 会话标题。
        started_at: 命中会话分段的开始时间。
        score: 正向相关性得分（由 SQLite `bm25()` 负值取反得到，越大越相关）。
        matched_message_id: 命中消息在 `messages` 表中的主键 `id`。
        anchor_messages: 以 `matched_message_id` 为中心截取的前后窗口消息列表。
        bookend_start: 过滤掉压缩摘要后该分段开头的前 3 条消息。
        bookend_end: 过滤掉压缩摘要且排除 `bookend_start` 重叠项后的末尾最多 3 条消息。
    """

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
    """以指定锚点消息为中心截取的连续消息翻页窗口。

    Attributes:
        session: 所属归档会话分段元数据。
        around_message_id: 本次截取所围绕的锚点消息 `id`。
        messages: 截取出的连续消息列表（按 `id` 升序）。
        has_more_before: 锚点窗口之前是否还有更早的消息。
        has_more_after: 锚点窗口之后是否还有更新的消息。
    """

    session: ArchivedSession
    around_message_id: int
    messages: list[ArchivedMessage]
    has_more_before: bool
    has_more_after: bool


@dataclass(frozen=True, slots=True)
class UsageTotals:
    """单个会话分段或全库范围汇总的 Token 与工具调用统计。

    Attributes:
        input_tokens: 总输入 Token 数。
        output_tokens: 总输出 Token 数。
        cache_read_tokens: 总缓存读取 Token 数。
        tool_calls: 总工具调用次数。
        session_count: 参与统计的会话分段记录条数。
    """

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    tool_calls: int
    session_count: int


def sanitize_fts5_query(raw_query: str) -> str | None:
    """将原始查询文本安全分词并加双引号转义，避免特殊字符破坏 SQLite FTS5 语法。

    功能描述：
        先执行 Unicode NFC 规范化，再用 `_TOKEN_RE` 提取最多 `_MAX_FTS_TOKENS`（32）个词元，
        将每个词元用双引号包裹并以空格拼接（在 FTS5 中表示多词隐式 AND 检索）。

    Args:
        raw_query: 用户或工具传入的原始检索文本。

    Returns:
        str | None: 可直接传入 `MATCH ?` 的 FTS5 查询表达式；提取不到有效词元时返回 `None`。
    """
    normalized = unicodedata.normalize("NFC", raw_query)
    tokens = _TOKEN_RE.findall(normalized)[:_MAX_FTS_TOKENS]
    if not tokens:
        return None
    return " ".join(f'"{token.replace(chr(34), chr(34) * 2)}"' for token in tokens)


def is_compaction_message(content: str) -> bool:
    """判断消息文本是否以系统自动生成的上下文压缩摘要前缀开头。

    Args:
        content: 待检测的消息文本内容。

    Returns:
        bool: 去除左侧空白后以 `_COMPACTION_PREFIXES` 中任一前缀开头时返回 `True`。
    """
    return content.lstrip().startswith(_COMPACTION_PREFIXES)


def row_to_session(row: sqlite3.Row) -> ArchivedSession:
    """将 `SESSION_SELECT_SQL` 查询得到的 `sqlite3.Row` 转换为 `ArchivedSession`。

    Args:
        row: SQLite 会话查询结果行（兼容旧查询中不含 `workspace_dir` 列的情况）。

    Returns:
        ArchivedSession: 转换后的不可变会话分段对象。
    """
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
    """将 `messages` 表查询得到的 `sqlite3.Row` 转换为 `ArchivedMessage`。

    Args:
        row: SQLite 消息查询结果行。

    Returns:
        ArchivedMessage: 转换后的不可变消息对象。
    """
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
    """将 `RUN_SELECT_SQL` 查询得到的 `sqlite3.Row` 转换为 `ArchivedRun`。

    Args:
        row: SQLite 轮次运行记录查询结果行。

    Returns:
        ArchivedRun: 转换后的不可变轮次记录对象。
    """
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
    """沿 `parent_session_id` 链路向上追溯当前会话所属压缩分段链的根 `session_id`。

    功能描述：
        从 `session_id` 出发不断读取 `parent_map` 中的父节点 ID，直到父节点为空或检测到已访问过的
        节点（防止异常成环导致死循环），返回该链最顶层的 `session_id`。

    Args:
        session_id: 起始会话分段 ID。
        parent_map: 全库 `session_id -> parent_session_id` 映射字典。

    Returns:
        str: 该压缩分段链的根 `session_id`。
    """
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
    """在消息列表中截取目标消息前后各 `window` 条消息，并返回两侧是否仍有剩余消息。

    Args:
        messages: 单个会话分段内按 `id` 升序排列的完整消息列表。
        around_message_id: 作为截取中心的锚点消息 `id`。
        window: 锚点前后各自扩展的条数（负数会被视为 `0`）。

    Returns:
        tuple[list[ArchivedMessage], bool, bool]: 依次返回截取后的消息切片、前面是否还有
            更早消息以及后面是否还有更新消息。

    Raises:
        ValueError: 当 `around_message_id` 不存在于 `messages` 中时抛出。
    """
    index = next((i for i, msg in enumerate(messages) if msg.id == around_message_id), None)
    if index is None:
        raise ValueError(f"Message {around_message_id} not found in session.")
    safe_window = max(0, window)
    start = max(0, index - safe_window)
    end = min(len(messages), index + safe_window + 1)
    return messages[start:end], start > 0, end < len(messages)
