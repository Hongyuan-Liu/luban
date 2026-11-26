"""Universal skill-pack installer supporting GitHub `owner/repo`, Git URLs, and local directories."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from deepagents_hermes.skills.manager import ALLOWED_SUBDIRS, SKILL_NAME_RE, SkillManager

_GITHUB_SHORTHAND_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SKIP_DIR_NAMES = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})


@dataclass(slots=True)
class SkillInstallReport:
    """Summary of installing one or more skills from a local or Git source."""

    source: str
    installed: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


def resolve_skill_source(source: str) -> tuple[str, bool]:
    """Classify *source* into `(resolved_target, is_git_remote)`."""
    cleaned = source.strip()
    if not cleaned:
        raise ValueError("技能源地址不能为空。")
    local_candidate = Path(cleaned).expanduser()
    if local_candidate.exists():
        return str(local_candidate.resolve()), False
    if _GITHUB_SHORTHAND_RE.match(cleaned):
        return f"https://github.com/{cleaned}.git", True
    if cleaned.startswith(("https://", "http://", "git@", "ssh://", "file://")) or cleaned.endswith(
        ".git"
    ):
        return cleaned, True
    raise ValueError(
        f"无法识别的技能源：{source!r}。请传入本地路径、GitHub `owner/repo` 或完整 Git URL。"
    )


def discover_skill_dirs(root: Path) -> list[Path]:
    """Recursively locate valid `<skill-name>/SKILL.md` directories under *root*."""
    root = Path(root).resolve()
    found: list[Path] = []
    seen_names: set[str] = set()

    if (root / "SKILL.md").is_file() and SKILL_NAME_RE.match(root.name):
        return [root]

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _SKIP_DIR_NAMES and not d.startswith(".")
        )
        if "SKILL.md" not in filenames:
            continue
        candidate = Path(dirpath)
        name = candidate.name
        if not SKILL_NAME_RE.match(name) or name in seen_names:
            continue
        seen_names.add(name)
        found.append(candidate)
        # Do not descend into nested subdirectories of an already matched skill
        dirnames[:] = []

    found.sort(key=lambda p: p.name)
    return found


def _copy_supporting_files(manager: SkillManager, skill_name: str, skill_dir: Path) -> None:
    for subdir_name in sorted(ALLOWED_SUBDIRS):
        subdir = skill_dir / subdir_name
        if not subdir.is_dir() or subdir.is_symlink():
            continue
        for file_path in sorted(subdir.rglob("*")):
            if not file_path.is_file() or file_path.is_symlink():
                continue
            rel = file_path.relative_to(skill_dir).as_posix()
            try:
                text = file_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            manager.write_file(skill_name, rel, text)


def _install_from_directory(
    root: Path,
    target_skills_dir: Path,
    *,
    source_label: str,
    force: bool,
    guard: bool,
) -> SkillInstallReport:
    report = SkillInstallReport(source=source_label)
    skill_dirs = discover_skill_dirs(root)
    if not skill_dirs:
        raise ValueError(f"在 {source_label!r} 中未发现任何合法的 `<name>/SKILL.md` 技能目录。")

    manager = SkillManager(target_skills_dir, guard_agent_created=guard)
    for sdir in skill_dirs:
        name = sdir.name
        skill_md = sdir / "SKILL.md"
        try:
            content = skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            report.failed.append((name, str(exc)))
            continue

        exists = manager.read_skill(name) is not None
        if exists and not force:
            report.skipped.append(name)
            continue

        res = manager.edit(name, content) if exists else manager.create(name, content)
        if not res.success:
            report.failed.append((name, res.error or "Unknown skill validation error"))
            continue

        _copy_supporting_files(manager, name, sdir)
        if exists:
            report.updated.append(name)
        else:
            report.installed.append(name)

    return report


def install_skills_from_source(
    source: str,
    target_skills_dir: Path,
    *,
    ref: str | None = None,
    force: bool = False,
    guard: bool = True,
) -> SkillInstallReport:
    """Install one or more skills from a Git URL, GitHub `owner/repo`, or local directory."""
    resolved, is_git = resolve_skill_source(source)
    if not is_git:
        return _install_from_directory(
            Path(resolved),
            target_skills_dir,
            source_label=source,
            force=force,
            guard=guard,
        )

    with tempfile.TemporaryDirectory(prefix="dhermes_skill_install_") as tmp:
        clone_dir = Path(tmp) / "repo"
        cmd = ["git", "clone", "--depth", "1"]
        if ref:
            cmd.extend(["--branch", ref.strip()])
        cmd.extend([resolved, str(clone_dir)])
        proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=180)
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"拉取技能仓库失败：{err}")
        return _install_from_directory(
            clone_dir,
            target_skills_dir,
            source_label=source,
            force=force,
            guard=guard,
        )


__all__ = [
    "SkillInstallReport",
    "discover_skill_dirs",
    "install_skills_from_source",
    "resolve_skill_source",
]
