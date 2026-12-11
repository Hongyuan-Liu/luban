"""精选长期记忆文件（`MEMORY.md` / `USER.md`）存储管理器。

背景与职责：
    智能体需要将长期有效的项目事实与用户偏好持久化到本地 Markdown 文件中，并在后续
    会话加载到系统提示词。直接读写本地文件会面临并发写损毁、外部手动编辑被覆盖、
    敏感凭证或注入指令写入记忆，以及模型在同一轮反复超限重试等问题。

核心设计：
    1. 线程与进程双层锁（`_file_lock`）：结合进程内 `threading.RLock` 与跨进程文件锁
       （POSIX 使用 `fcntl.flock`，Windows 使用 `msvcrt.locking`）保证读写互斥。
    2. 原子写入（`_write_atomic`）：先写入同目录临时文件并执行 `flush` 与 `os.fsync`，
       再通过 `os.replace` 替换目标文件，避免异常中断产生残缺内容。
    3. 外部改动防护与自动备份（`_sync_and_check_drift_locked`）：每次修改前校验文件
       SHA-256 哈希和 `ENTRY_DELIMITER` 序列化回环一致性；一旦检测到外部修改、无法
       无损回环的手工格式或文件被外部删除，先保存 `.bak.<时间戳>` 备份并拒绝覆盖。
    4. 会话启动快照冻结（`load_from_disk` / `get_frozen_snapshot`）：首次加载时冻结一份
       只读快照供当前会话的系统提示词使用，后续写入会立即保存到磁盘并在下一次新会话生效。
    5. 严格安全扫描与单轮失败上限：写入前调用 `ThreatScanner(..., scope="strict")` 拦截
       密钥与注入文本，并限制单轮最多累计 `_MAX_FAILURES_PER_TURN`（3 次）整理或校验失败。
"""

from __future__ import annotations

import hashlib
import logging
import os
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None  # type: ignore[assignment]

msvcrt: Any = _msvcrt

from luban.security import ThreatScanner

logger = logging.getLogger(__name__)

ENTRY_DELIMITER = "\n§\n"
_MAX_FAILURES_PER_TURN = 3

MemoryTarget = Literal["memory", "user"]

_TARGET_FILENAMES: dict[MemoryTarget, str] = {
    "memory": "MEMORY.md",
    "user": "USER.md",
}


@dataclass(frozen=True, slots=True)
class MemoryResult:
    """精选长期记忆增删改操作的统一返回结果。

    Attributes:
        success: 本次操作是否成功。
        target: 目标记忆标识名称（通常为 `"memory"` 或 `"user"`）。
        entries: 操作完成后的条目列表；操作失败时为当前已知的条目列表。
        char_count: `entries` 经 `ENTRY_DELIMITER` 序列化后的总字符数。
        char_limit: 目标记忆文件允许的最大字符数。
        message: 操作成功时的说明信息。
        error: 操作失败时的错误详情；成功时为 `None`。
        drift_backup: 触发外部改动或格式异常防护时生成的备份文件路径；未备份时为 `None`。
    """

    success: bool
    target: str
    entries: list[str]
    char_count: int
    char_limit: int
    message: str = ""
    error: str | None = None
    drift_backup: str | None = None


def _sha256(text: str) -> str:
    """计算文本 UTF-8 编码后的十六进制 SHA-256 哈希值。

    Args:
        text: 待计算哈希的文本内容。

    Returns:
        64 位小写十六进制 SHA-256 摘要字符串。
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_entries(raw: str) -> list[str]:
    """将磁盘上的记忆文件原文按 `ENTRY_DELIMITER` 解析为条目列表。

    Args:
        raw: 记忆文件的原始文本内容。

    Returns:
        去除每条首尾空白并过滤空项后的记忆条目列表。
    """
    if not raw.strip():
        return []
    return [part.strip() for part in raw.split(ENTRY_DELIMITER) if part.strip()]


def _serialize_entries(entries: list[str]) -> str:
    """将记忆条目列表按 `ENTRY_DELIMITER` 序列化为磁盘存储文本。

    Args:
        entries: 记忆条目字符串列表。

    Returns:
        使用 `ENTRY_DELIMITER` 连接后的文本；列表为空时返回空字符串。
    """
    if not entries:
        return ""
    return ENTRY_DELIMITER.join(entries)


class CuratedMemoryStore:
    """管理 `MEMORY.md` 与 `USER.md` 的精选长期记忆存储器。

    提供跨线程与跨进程文件锁、原子写入、外部改动检测与备份、严格安全扫描、
    字符预算控制以及会话级提示词快照冻结能力。

    Attributes:
        _memories_dir: 存放 `MEMORY.md`、`USER.md` 及 `.memory.lock` 的目录路径。
        _limits: 各目标记忆文件（`"memory"` / `"user"`）的字符数上限映射。
        _scanner: 写入前执行 `strict` 级别扫描的 `ThreatScanner` 实例。
        _entries: 内存中缓存的各目标记忆条目列表。
        _last_hashes: 各目标上次成功同步时对应的磁盘文本 SHA-256 哈希。
        _initialized: 标记各目标是否已完成过至少一次磁盘同步。
        _frozen_snapshot: 首次加载时冻结的会话快照字典，未加载前为 `None`。
        _turn_failures: 当前对话轮次累计的校验或整理失败次数。
        _thread_lock: 保护同进程多线程并发访问的可重入锁。
    """

    def __init__(
        self,
        memories_dir: Path,
        *,
        memory_char_limit: int = 2200,
        user_char_limit: int = 1375,
        scanner: ThreatScanner | None = None,
    ) -> None:
        """初始化长期记忆存储器。

        Args:
            memories_dir: 记忆文件所在的目录路径。
            memory_char_limit: `MEMORY.md` 的最大字符数限制，默认 2200。
            user_char_limit: `USER.md` 的最大字符数限制，默认 1375。
            scanner: 可选的安全威胁扫描器；未传入时使用默认 `ThreatScanner` 实例。
        """
        self._memories_dir = Path(memories_dir)
        self._limits: dict[MemoryTarget, int] = {
            "memory": memory_char_limit,
            "user": user_char_limit,
        }
        self._scanner = scanner or ThreatScanner()
        self._entries: dict[MemoryTarget, list[str]] = {"memory": [], "user": []}
        self._last_hashes: dict[MemoryTarget, str | None] = {"memory": None, "user": None}
        self._initialized: dict[MemoryTarget, bool] = {"memory": False, "user": False}
        self._frozen_snapshot: dict[str, str] | None = None
        self._turn_failures = 0
        self._thread_lock = threading.RLock()

    def _target_path(self, target: MemoryTarget) -> Path:
        """返回指定记忆目标对应的本地文件路径。

        Args:
            target: 记忆目标类型（`"memory"` 或 `"user"`）。

        Returns:
            对应的 `MEMORY.md` 或 `USER.md` 路径对象。
        """
        return self._memories_dir / _TARGET_FILENAMES[target]

    def _lock_path(self) -> Path:
        """返回用于跨进程互斥的锁文件路径。

        Returns:
            记忆目录下的 `.memory.lock` 路径对象。
        """
        return self._memories_dir / ".memory.lock"

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
        """获取线程锁与跨进程文件排他锁的上下文管理器。

        功能描述：
            自动创建记忆目录并打开 `.memory.lock`，在持有进程内 `_thread_lock` 的同时，
            按平台使用 `fcntl.flock`（POSIX）或 `msvcrt.locking`（Windows）加排他锁，
            退出上下文时释放文件锁与线程锁。
        """
        self._memories_dir.mkdir(parents=True, exist_ok=True)
        with self._thread_lock, self._lock_path().open("a+b") as lock_file:
            if fcntl is not None:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                lock_file.seek(0, os.SEEK_END)
                if lock_file.tell() == 0:
                    lock_file.write(b"\0")
                    lock_file.flush()
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                yield

    def _write_atomic(self, path: Path, content: str) -> None:
        """以临时文件写入并原子替换的方式将内容保存到目标文件。

        功能描述：
            在同目录下创建临时文件，写入 UTF-8 文本并调用 `flush` 和 `os.fsync` 确保
            数据刷入磁盘，再通过 `os.replace` 替换目标路径；若过程中抛出异常，会自动
            清理临时文件后继续向上抛出。

        Args:
            path: 要写入的目标文件路径。
            content: 完整的文本内容。
        """
        self._memories_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=self._memories_dir,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

    def _create_drift_backup(self, path: Path, raw: str) -> Path:
        """为检测到冲突的记忆文件创建带时间戳的备份副本。

        Args:
            path: 发生外部改动或格式冲突的原文件路径。
            raw: 原文件当前的原始文本内容。

        Returns:
            生成的 `.bak.<时间戳>` 备份文件路径。
        """
        backup = self._memories_dir / f"{path.name}.bak.{int(time.time())}"
        if backup.exists():
            backup = self._memories_dir / f"{path.name}.bak.{time.time_ns()}"
        self._write_atomic(backup, raw)
        return backup

    def _char_count(self, entries: list[str]) -> int:
        """计算条目列表按磁盘格式序列化后的总字符数。

        Args:
            entries: 记忆条目列表。

        Returns:
            包含 `ENTRY_DELIMITER` 在内的序列化文本字符长度。
        """
        return len(_serialize_entries(entries))

    def _error_result(
        self,
        target: str,
        error: str,
        *,
        entries: list[str] | None = None,
        char_limit: int = 0,
        drift_backup: str | None = None,
    ) -> MemoryResult:
        """构造表示操作失败的 `MemoryResult` 实例。

        Args:
            target: 目标记忆标识名称。
            error: 失败原因描述。
            entries: 当前已知的条目列表；未传入时默认为空列表。
            char_limit: 目标字符数上限，默认为 0。
            drift_backup: 冲突备份文件路径（如有）。

        Returns:
            `success=False` 的 `MemoryResult` 对象。
        """
        current = list(entries) if entries is not None else []
        return MemoryResult(
            success=False,
            target=target,
            entries=current,
            char_count=self._char_count(current),
            char_limit=char_limit,
            error=error,
            drift_backup=drift_backup,
        )

    def _sync_and_check_drift_locked(self, target: MemoryTarget) -> MemoryResult | None:
        """在持锁状态下同步磁盘内容并检测外部修改或格式冲突。

        功能描述：
            1. 若目标文件存在，先读取内容并计算 SHA-256 哈希；若内存已完成初始化且
               磁盘哈希与 `_last_hashes[target]` 不一致，说明文件被外部改写，先创建
               备份并返回失败结果。
            2. 将原文解析后再重新序列化，若结果与原文不完全一致，说明文件包含无法无损
               回环的手工格式，同样先创建备份并拒绝覆盖。
            3. 若目标文件已被外部删除但内存中此前记录有非空条目与哈希，则拒绝写入并
               要求先重新加载。
            4. 全部校验通过后同步刷新 `_entries`、`_last_hashes` 与 `_initialized`。

        Args:
            target: 要同步与检查的目标记忆类型（`"memory"` 或 `"user"`）。

        Returns:
            检测到读取失败、外部修改、格式冲突或外部删除时返回失败 `MemoryResult`；
            状态正常时返回 `None`。
        """
        path = self._target_path(target)
        limit = self._limits[target]
        if path.exists():
            try:
                raw = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                return self._error_result(
                    target,
                    f"{path.name} exists on disk but could not be read: {exc}",
                    entries=self._entries[target],
                    char_limit=limit,
                )

            disk_hash = _sha256(raw)
            parsed = _parse_entries(raw)
            round_trip = _serialize_entries(parsed)

            if self._initialized[target]:
                expected_hash = self._last_hashes[target]
                if expected_hash is None or disk_hash != expected_hash:
                    backup = self._create_drift_backup(path, raw)
                    return self._error_result(
                        target,
                        (
                            f"External edit detected in {path.name}; refused overwrite. "
                            f"Backup saved to {backup}. Review and reconcile {path.name} "
                            "or reload the store before retrying."
                        ),
                        entries=self._entries[target],
                        char_limit=limit,
                        drift_backup=str(backup),
                    )
            if round_trip != raw:
                backup = self._create_drift_backup(path, raw)
                return self._error_result(
                    target,
                    (
                        f"{path.name} contains non-round-trippable formatting or manual notes; "
                        f"refused overwrite. Backup saved to {backup}. Clean up {path.name} "
                        "before mutating."
                    ),
                    entries=parsed,
                    char_limit=limit,
                    drift_backup=str(backup),
                )

            self._entries[target] = parsed
            self._last_hashes[target] = disk_hash
            self._initialized[target] = True
            return None

        if (
            self._initialized[target]
            and self._last_hashes[target] is not None
            and self._entries[target]
        ):
            return self._error_result(
                target,
                f"{path.name} was removed externally on disk; reload before mutating.",
                entries=self._entries[target],
                char_limit=limit,
            )

        self._entries[target] = []
        self._last_hashes[target] = None
        self._initialized[target] = True
        return None

    def load_from_disk(self) -> None:
        """从磁盘加载 `MEMORY.md` 和 `USER.md`，并在首次加载时冻结会话快照。

        功能描述：
            在 `_file_lock` 保护下读取两个记忆文件，刷新内存条目缓存与内容哈希；
            若文件读取或目录加锁失败，记录警告日志并保持空条目而不中断启动流程。
            当 `_frozen_snapshot` 为 `None` 时，将本次加载内容固化为当前会话的冻结快照。
        """
        loaded: dict[MemoryTarget, list[str]] = {"memory": [], "user": []}
        try:
            with self._file_lock():
                for target_key in ("memory", "user"):
                    path = self._target_path(target_key)
                    raw: str | None = None
                    if path.exists():
                        try:
                            raw = path.read_text(encoding="utf-8")
                        except (OSError, UnicodeDecodeError) as exc:
                            logger.warning(
                                "Failed to read %s during startup; keeping empty entries: %s",
                                path,
                                exc,
                            )
                    parsed = _parse_entries(raw) if raw is not None else []
                    self._entries[target_key] = parsed
                    self._last_hashes[target_key] = _sha256(raw) if raw is not None else None
                    self._initialized[target_key] = True
                    loaded[target_key] = parsed
        except OSError as exc:
            logger.warning(
                "Failed to lock memory directory %s on startup: %s", self._memories_dir, exc
            )

        if self._frozen_snapshot is None:
            self._frozen_snapshot = {
                "memory": _serialize_entries(loaded["memory"]),
                "user": _serialize_entries(loaded["user"]),
            }

    def get_frozen_snapshot(self) -> dict[str, str]:
        """返回会话启动时冻结的长期记忆快照副本。

        Returns:
            包含 `"memory"` 与 `"user"` 键的字典副本；若尚未加载过则返回空字符串映射。
        """
        if self._frozen_snapshot is None:
            return {"memory": "", "user": ""}
        return dict(self._frozen_snapshot)

    def read_entries(self, target: MemoryTarget) -> list[str]:
        """返回指定记忆目标当前的条目列表副本。

        Args:
            target: 记忆目标类型（`"memory"` 或 `"user"`）。

        Returns:
            当前内存中的记忆条目列表副本；若该目标尚未初始化会先触发 `load_from_disk`。
        """
        if not self._initialized[target]:
            self.load_from_disk()
        return list(self._entries[target])

    def reset_turn_failures(self) -> None:
        """重置当前对话轮次的校验与整理失败计数器。"""
        self._turn_failures = 0

    def _check_turn_cap(self, target: MemoryTarget) -> MemoryResult | None:
        """检查当前轮次失败次数是否已达到上限 `_MAX_FAILURES_PER_TURN`。

        Args:
            target: 本次操作的目标记忆类型。

        Returns:
            已达上限时返回跳过更新的失败 `MemoryResult`，否则返回 `None`。
        """
        if self._turn_failures >= _MAX_FAILURES_PER_TURN:
            return self._error_result(
                target,
                (
                    f"Memory update skipped: reached maximum of {_MAX_FAILURES_PER_TURN} "
                    "consolidation/validation failures in this turn."
                ),
                entries=self._entries[target],
                char_limit=self._limits[target],
            )
        return None

    def _record_consolidation_failure(self, target: MemoryTarget, error: str) -> MemoryResult:
        """累加本轮失败计数并返回对应的失败结果。

        Args:
            target: 本次操作的目标记忆类型。
            error: 失败原因描述。

        Returns:
            `success=False` 的 `MemoryResult` 对象。
        """
        self._turn_failures += 1
        return self._error_result(
            target,
            error,
            entries=self._entries[target],
            char_limit=self._limits[target],
        )

    def _commit_locked(
        self, target: MemoryTarget, new_entries: list[str], message: str
    ) -> MemoryResult:
        """在持锁状态下原子写入新条目并同步更新内存缓存与哈希。

        Args:
            target: 目标记忆类型（`"memory"` 或 `"user"`）。
            new_entries: 待写入的新条目列表。
            message: 操作成功提示消息。

        Returns:
            包含最新条目与字符计数的成功 `MemoryResult`。
        """
        path = self._target_path(target)
        limit = self._limits[target]
        serialized = _serialize_entries(new_entries)
        self._write_atomic(path, serialized)
        self._entries[target] = new_entries
        self._last_hashes[target] = _sha256(serialized)
        self._initialized[target] = True
        return MemoryResult(
            success=True,
            target=target,
            entries=list(new_entries),
            char_count=len(serialized),
            char_limit=limit,
            message=message,
        )

    def _resolve_match_index(
        self, entries: list[str], old_text: str
    ) -> tuple[int | None, str | None]:
        """根据子串 `old_text` 在条目列表中定位唯一匹配的条目索引。

        功能描述：
            先查找所有包含 `old_text.strip()` 的条目索引；若命中多条，仅当恰好存在一条
            与 `old_text.strip()` 完全相等的条目时视作唯一匹配，否则返回歧义错误。

        Args:
            entries: 当前记忆条目列表。
            old_text: 用于定位目标条目的子串或完整文本。

        Returns:
            二元组 `(index, error)`：匹配唯一时返回 `(索引, None)`，否则返回 `(None, 错误信息)`。
        """
        needle = old_text.strip()
        if not needle:
            return None, "old_text must be non-empty."
        matches = [idx for idx, item in enumerate(entries) if needle in item]
        if not matches:
            return None, f"No entry matching {needle!r} was found."
        if len(matches) > 1:
            exact = [idx for idx in matches if entries[idx] == needle]
            if len(exact) == 1:
                return exact[0], None
            return (
                None,
                f"Multiple entries ({len(matches)}) match {needle!r}; provide a more specific substring.",
            )
        return matches[0], None

    def _validate_entry_content_locked(
        self, target: MemoryTarget, cleaned: str, *, action_label: str, empty_message: str
    ) -> MemoryResult | None:
        """在持锁状态下校验待写入记忆条目的安全性与格式合法性。

        功能描述：
            依次执行三项检查：
            1. 调用 `ThreatScanner.first_threat_message(..., scope="strict")` 拦截提示词
               注入、密钥泄露及持久化后门等高危内容（安全拦截直接返回错误，不计入本轮
               整理失败次数）；
            2. 校验去除空白后的内容非空；
            3. 校验内容中不包含保留条目分隔符 `ENTRY_DELIMITER` 或独占一行的 `§`。

        Args:
            target: 目标记忆类型（`"memory"` 或 `"user"`）。
            cleaned: 已去除首尾空白的待写入内容。
            action_label: 安全拦截错误文案中的操作标签（如 `"entry"` 或 `"replacement"`）。
            empty_message: 内容为空时返回的错误提示文本。

        Returns:
            校验未通过时返回失败 `MemoryResult`，全部通过时返回 `None`。
        """
        if (threat := self._scanner.first_threat_message(cleaned, scope="strict")) is not None:
            return self._error_result(
                target,
                f"Blocked memory {action_label} by security scanner: {threat}",
                entries=self._entries[target],
                char_limit=self._limits[target],
            )
        if not cleaned:
            return self._record_consolidation_failure(target, empty_message)
        if ENTRY_DELIMITER in cleaned or any(line.strip() == "§" for line in cleaned.splitlines()):
            return self._record_consolidation_failure(
                target, "Memory entry content cannot contain the reserved '§' entry delimiter."
            )
        return None

    def add(self, target: MemoryTarget, content: str) -> MemoryResult:
        """向 `MEMORY.md` 或 `USER.md` 追加一条新的长期记忆条目。

        功能描述：
            依次校验目标合法性、本轮失败上限、磁盘外部改动状态与内容安全性；若完全
            相同的条目已存在则幂等返回成功；若追加后超出字符上限则累加本轮失败次数
            并拒绝写入；全部通过后原子写入磁盘。

        Args:
            target: 目标记忆类型（`"memory"` 或 `"user"`）。
            content: 待新增的记忆条目文本。

        Returns:
            描述本次追加操作结果的 `MemoryResult`。
        """
        if target not in _TARGET_FILENAMES:
            return self._error_result(str(target), f"Invalid memory target: {target!r}.")
        if (capped := self._check_turn_cap(target)) is not None:
            return capped

        cleaned = content.strip()
        with self._file_lock():
            if (drift_err := self._sync_and_check_drift_locked(target)) is not None:
                return drift_err
            val_err = self._validate_entry_content_locked(
                target,
                cleaned,
                action_label="entry",
                empty_message="Memory entry content cannot be empty.",
            )
            if val_err is not None:
                return val_err

            current = list(self._entries[target])
            if cleaned in current:
                limit = self._limits[target]
                return MemoryResult(
                    success=True,
                    target=target,
                    entries=current,
                    char_count=self._char_count(current),
                    char_limit=limit,
                    message=f"Entry already exists in {_TARGET_FILENAMES[target]}.",
                )

            candidate = [*current, cleaned]
            new_chars = self._char_count(candidate)
            limit = self._limits[target]
            if new_chars > limit:
                return self._record_consolidation_failure(
                    target,
                    (
                        f"Adding entry would exceed {target} character limit "
                        f"({new_chars}/{limit} chars). Consolidate or remove older entries first."
                    ),
                )
            return self._commit_locked(
                target, candidate, f"Added entry to {_TARGET_FILENAMES[target]}."
            )

    def replace(self, target: MemoryTarget, old_text: str, content: str) -> MemoryResult:
        """替换 `MEMORY.md` 或 `USER.md` 中由 `old_text` 唯一匹配的记忆条目。

        功能描述：
            依次校验目标合法性、本轮失败上限、磁盘外部改动状态与新内容安全性，利用
            `_resolve_match_index` 定位唯一匹配条目，并在确认替换后总字符数未超过上限
            后原子写入磁盘。

        Args:
            target: 目标记忆类型（`"memory"` 或 `"user"`）。
            old_text: 用于唯一匹配待替换条目的子串或完整文本。
            content: 替换后的新记忆条目文本。

        Returns:
            描述本次替换操作结果的 `MemoryResult`。
        """
        if target not in _TARGET_FILENAMES:
            return self._error_result(str(target), f"Invalid memory target: {target!r}.")
        if (capped := self._check_turn_cap(target)) is not None:
            return capped

        cleaned = content.strip()
        with self._file_lock():
            if (drift_err := self._sync_and_check_drift_locked(target)) is not None:
                return drift_err
            val_err = self._validate_entry_content_locked(
                target,
                cleaned,
                action_label="replacement",
                empty_message="Replacement memory entry content cannot be empty.",
            )
            if val_err is not None:
                return val_err

            current = list(self._entries[target])
            idx, match_err = self._resolve_match_index(current, old_text)
            if match_err is not None or idx is None:
                return self._record_consolidation_failure(target, match_err or "Match failed.")

            candidate = list(current)
            candidate[idx] = cleaned
            new_chars = self._char_count(candidate)
            limit = self._limits[target]
            if new_chars > limit:
                return self._record_consolidation_failure(
                    target,
                    (
                        f"Replacing entry would exceed {target} character limit "
                        f"({new_chars}/{limit} chars). Shorten the replacement text."
                    ),
                )
            return self._commit_locked(
                target, candidate, f"Replaced entry in {_TARGET_FILENAMES[target]}."
            )

    def remove(self, target: MemoryTarget, old_text: str) -> MemoryResult:
        """删除 `MEMORY.md` 或 `USER.md` 中由 `old_text` 唯一匹配的记忆条目。

        功能描述：
            依次校验目标合法性、本轮失败上限与磁盘外部改动状态，通过 `_resolve_match_index`
            找到唯一匹配条目并将其移除后原子写入磁盘。

        Args:
            target: 目标记忆类型（`"memory"` 或 `"user"`）。
            old_text: 用于唯一匹配待删除条目的子串或完整文本。

        Returns:
            描述本次删除操作结果的 `MemoryResult`。
        """
        if target not in _TARGET_FILENAMES:
            return self._error_result(str(target), f"Invalid memory target: {target!r}.")
        if (capped := self._check_turn_cap(target)) is not None:
            return capped

        with self._file_lock():
            if (drift_err := self._sync_and_check_drift_locked(target)) is not None:
                return drift_err

            current = list(self._entries[target])
            idx, match_err = self._resolve_match_index(current, old_text)
            if match_err is not None or idx is None:
                return self._record_consolidation_failure(target, match_err or "Match failed.")

            candidate = list(current)
            candidate.pop(idx)
            return self._commit_locked(
                target, candidate, f"Removed entry from {_TARGET_FILENAMES[target]}."
            )
