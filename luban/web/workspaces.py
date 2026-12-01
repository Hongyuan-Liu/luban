"""Workspace (project directory) persistence and local directory browsing for Luban Web."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class WorkspaceEntry:
    """A registered project workspace directory."""

    path: str
    name: str
    added_at: str


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_dir(raw_path: str | Path) -> Path:
    text = str(raw_path).strip()
    if not text:
        raise ValueError("Workspace path cannot be empty.")
    target = Path(text).expanduser().resolve()
    if not target.exists():
        raise ValueError(f"Directory does not exist: {target}")
    if not target.is_dir():
        raise ValueError(f"Path is not a directory: {target}")
    return target


class WorkspaceStore:
    """Persist registered project directories in ``~/.luban/workspaces.json``."""

    def __init__(self, workspaces_file: Path) -> None:
        self.file_path = workspaces_file

    def _load_entries(self) -> list[WorkspaceEntry]:
        if not self.file_path.exists():
            return []
        try:
            raw = json.loads(self.file_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        items = raw.get("workspaces") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return []
        seen: set[str] = set()
        entries: list[WorkspaceEntry] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            path_str = str(item.get("path") or "").strip()
            if not path_str or path_str in seen:
                continue
            seen.add(path_str)
            p = Path(path_str)
            name = str(item.get("name") or p.name or path_str).strip() or path_str
            added_at = str(item.get("added_at") or _utc_now())
            entries.append(WorkspaceEntry(path=path_str, name=name, added_at=added_at))
        return entries

    def _save_entries(self, entries: list[WorkspaceEntry]) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"workspaces": [asdict(entry) for entry in entries]}
        content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.file_path.parent), prefix=".workspaces-", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(content)
            os.replace(tmp_name, self.file_path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def list_workspaces(self, active_workspace: Path) -> list[dict[str, Any]]:
        """Return all registered workspaces, ensuring ``active_workspace`` is always included."""
        active_str = str(active_workspace.resolve())
        entries = self._load_entries()
        if not any(entry.path == active_str for entry in entries):
            active_path = Path(active_str)
            entries.insert(
                0,
                WorkspaceEntry(
                    path=active_str,
                    name=active_path.name or active_str,
                    added_at=_utc_now(),
                ),
            )
            self._save_entries(entries)

        result: list[dict[str, Any]] = []
        for entry in entries:
            p = Path(entry.path)
            result.append(
                {
                    "path": entry.path,
                    "name": entry.name,
                    "added_at": entry.added_at,
                    "exists": p.is_dir(),
                    "is_active": entry.path == active_str,
                }
            )
        return result

    def add_workspace(self, raw_path: str | Path) -> dict[str, Any]:
        """Validate and register a project directory (idempotent)."""
        target = _normalize_dir(raw_path)
        path_str = str(target)
        entries = self._load_entries()
        existing = next((e for e in entries if e.path == path_str), None)
        if existing is None:
            existing = WorkspaceEntry(
                path=path_str,
                name=target.name or path_str,
                added_at=_utc_now(),
            )
            entries.append(existing)
            self._save_entries(entries)
        return {
            "path": existing.path,
            "name": existing.name,
            "added_at": existing.added_at,
            "exists": True,
        }

    def remove_workspace(self, raw_path: str | Path) -> bool:
        """Remove a project directory from the registry (never deletes files on disk)."""
        target_str = str(Path(str(raw_path).strip()).expanduser().resolve())
        entries = self._load_entries()
        filtered = [e for e in entries if e.path != target_str]
        if len(filtered) == len(entries):
            return False
        self._save_entries(filtered)
        return True


def browse_directory(raw_path: str | None = None) -> dict[str, Any]:
    """List subdirectories of ``raw_path`` (defaults to user home) for the Web folder picker."""
    home = Path.home().resolve()
    if raw_path is None or not str(raw_path).strip():
        current = home
    else:
        current = _normalize_dir(raw_path)

    parent_path = current.parent if current.parent != current else None
    entries: list[dict[str, str]] = []
    try:
        children = sorted(current.iterdir(), key=lambda p: p.name.lower())
    except PermissionError as exc:
        raise ValueError(f"Permission denied: {current}") from exc
    except OSError as exc:
        raise ValueError(f"Cannot read directory: {current} ({exc})") from exc

    for child in children:
        name = child.name
        if name.startswith("."):
            continue
        try:
            if child.is_dir():
                entries.append({"name": name, "path": str(child.resolve())})
        except OSError:
            continue

    return {
        "current": str(current),
        "parent": str(parent_path) if parent_path is not None else None,
        "home": str(home),
        "entries": entries,
    }


__all__ = ["WorkspaceEntry", "WorkspaceStore", "browse_directory"]
