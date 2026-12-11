"""Luban Web 工作区目录持久化存储与本机目录浏览工具模块。

背景与职责：
    Web 工作台支持用户在多个本机项目目录之间快速切换，并在添加工作区时通过前端文件夹
    选择器浏览本机目录树。本模块负责两类基础能力：
    1. `WorkspaceStore`：把已登记的项目目录清单以原子写入方式保存在 `~/.luban/workspaces.json`，
       保证当前活跃目录始终可见，同时在移除记录时绝不误删磁盘目录；
    2. `browse_directory`：按路径列出当前目录的父级路径与非隐藏子目录列表，供前端目录
       选择器逐级导航。
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from luban.utils import atomic_write_text


@dataclass(slots=True)
class WorkspaceEntry:
    """单条已登记的项目工作区记录。

    Attributes:
        path: 规范化后的目录绝对路径字符串。
        name: 用于界面展示的工作区名称（默认取目录名）。
        added_at: 登记该工作区的 UTC 时间（ISO 8601 格式字符串）。
    """

    path: str
    name: str
    added_at: str


def _utc_now() -> str:
    """返回当前 UTC 时间的 ISO 8601 字符串。"""
    return datetime.now(UTC).isoformat()


def _normalize_dir(raw_path: str | Path) -> Path:
    """校验并将输入路径展开规范化为存在的目录绝对路径。

    Args:
        raw_path: 原始目录路径（支持 `~` 用户目录前缀及相对路径）。

    Returns:
        Path: 展开用户目录并解析符号链接后的绝对目录 `Path` 对象。

    Raises:
        ValueError: 当路径为空、目标不存在或目标不是目录时抛出。
    """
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
    """基于 JSON 文件管理已登记工作区目录列表的存储类。

    功能描述：
        读写 `~/.luban/workspaces.json`（或指定路径的 JSON 文件），负责去重解析、原子保存、
        自动补录当前活跃工作区，以及按路径增删登记记录。

    Attributes:
        file_path: 工作区清单 JSON 文件的路径对象。
    """

    def __init__(self, workspaces_file: Path) -> None:
        """初始化工作区存储实例。

        Args:
            workspaces_file: 用于持久化工作区清单的 JSON 文件路径。
        """
        self.file_path = workspaces_file

    def _load_entries(self) -> list[WorkspaceEntry]:
        """从 JSON 文件读取并去重工作区记录列表。

        功能描述：
            兼容 `{"workspaces": [...]}` 对象结构与顶层列表结构；若文件不存在、读取出错
            或内容格式异常则安全降级返回空列表，避免损坏文件阻断启动。

        Returns:
            list[WorkspaceEntry]: 去重后的有效 `WorkspaceEntry` 列表。
        """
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
        """将工作区记录列表以 UTF-8 JSON 格式原子写入 `self.file_path`。

        Args:
            entries: 待保存的 `WorkspaceEntry` 列表。
        """
        payload = {"workspaces": [asdict(entry) for entry in entries]}
        content = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        atomic_write_text(self.file_path, content, prefix=".workspaces-")

    def list_workspaces(self, active_workspace: Path) -> list[dict[str, Any]]:
        """返回全部已登记工作区列表，并确保当前 `active_workspace` 始终在列。

        功能描述：
            若当前活跃工作区尚未登记，会将其自动插入列表首位并保存回文件；随后为每条记录
            动态计算目录当前是否存在（`exists`）以及是否为活跃工作区（`is_active`）。

        Args:
            active_workspace: 运行时当前正在使用的工作区目录路径。

        Returns:
            list[dict[str, Any]]: 包含 `path`、`name`、`added_at`、`exists`、`is_active` 字段的字典列表。
        """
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
        """校验并幂等登记一个项目目录。

        Args:
            raw_path: 待登记的目录路径；若已存在相同规范化路径则直接返回既有记录。

        Returns:
            dict[str, Any]: 包含 `path`、`name`、`added_at` 与 `exists=True` 的工作区信息字典。

        Raises:
            ValueError: 路径为空、不存在或不是目录时由 `_normalize_dir` 抛出。
        """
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
        """从工作区注册表移除指定路径记录，绝不删除磁盘上的实际文件或目录。

        Args:
            raw_path: 要从注册表中移除的目录路径。

        Returns:
            bool: 找到并移除了对应记录时返回 `True`，未找到匹配记录时返回 `False`。
        """
        target_str = str(Path(str(raw_path).strip()).expanduser().resolve())
        entries = self._load_entries()
        filtered = [e for e in entries if e.path != target_str]
        if len(filtered) == len(entries):
            return False
        self._save_entries(filtered)
        return True


def browse_directory(raw_path: str | None = None) -> dict[str, Any]:
    """列出 `raw_path` 下的非隐藏子目录，供 Web 端文件夹选择器浏览本机目录。

    功能描述：
        当 `raw_path` 为 `None` 或空白字符串时默认从当前用户主目录开始浏览；对子目录按名称
        不区分大小写排序，自动跳过以 `.` 开头的隐藏目录及无法探测权限的子项。

    Args:
        raw_path: 目标目录路径；为空时默认使用用户主目录 `Path.home()`。

    Returns:
        dict[str, Any]: 包含 `current`（当前目录）、`parent`（父目录或 `None`）、`home`
        （用户主目录）与 `entries`（子目录 `{"name", "path"}` 列表）的字典。

    Raises:
        ValueError: 目标路径无效、无访问权限或读取目录失败时抛出。
    """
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
