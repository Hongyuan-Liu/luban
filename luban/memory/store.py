"""Curated MEMORY.md and USER.md store with locking, drift guard, and frozen snapshot."""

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
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]

try:
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - POSIX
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
    """Result of a curated memory mutation operation."""

    success: bool
    target: str
    entries: list[str]
    char_count: int
    char_limit: int
    message: str = ""
    error: str | None = None
    drift_backup: str | None = None


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _parse_entries(raw: str) -> list[str]:
    if not raw.strip():
        return []
    return [part.strip() for part in raw.split(ENTRY_DELIMITER) if part.strip()]


def _serialize_entries(entries: list[str]) -> str:
    if not entries:
        return ""
    return ENTRY_DELIMITER.join(entries)


class CuratedMemoryStore:
    """Manages `MEMORY.md` and `USER.md` with atomic writes, drift guard, and prompt freeze."""

    def __init__(
        self,
        memories_dir: Path,
        *,
        memory_char_limit: int = 2200,
        user_char_limit: int = 1375,
        scanner: ThreatScanner | None = None,
    ) -> None:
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
        return self._memories_dir / _TARGET_FILENAMES[target]

    def _lock_path(self) -> Path:
        return self._memories_dir / ".memory.lock"

    @contextmanager
    def _file_lock(self) -> Iterator[None]:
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
        backup = self._memories_dir / f"{path.name}.bak.{int(time.time())}"
        if backup.exists():
            backup = self._memories_dir / f"{path.name}.bak.{time.time_ns()}"
        self._write_atomic(backup, raw)
        return backup

    def _char_count(self, entries: list[str]) -> int:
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
        """Load `MEMORY.md` and `USER.md` entries and freeze the session snapshot once."""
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
        """Return an immutable copy of the session-start frozen memory snapshot."""
        if self._frozen_snapshot is None:
            return {"memory": "", "user": ""}
        return dict(self._frozen_snapshot)

    def read_entries(self, target: MemoryTarget) -> list[str]:
        """Return a copy of the current entries for *target* (`memory` or `user`)."""
        if not self._initialized[target]:
            self.load_from_disk()
        return list(self._entries[target])

    def reset_turn_failures(self) -> None:
        """Reset the per-turn failure cap counter."""
        self._turn_failures = 0

    def _check_turn_cap(self, target: MemoryTarget) -> MemoryResult | None:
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
        """Append a new entry to `MEMORY.md` or `USER.md`."""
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
        """Replace a uniquely matched entry in `MEMORY.md` or `USER.md`."""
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
        """Remove a uniquely matched entry from `MEMORY.md` or `USER.md`."""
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
