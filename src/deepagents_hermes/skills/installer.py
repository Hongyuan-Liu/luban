"""Universal skill-pack installer supporting GitHub `owner/repo`, Git URLs, and local directories."""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from deepagents_hermes.skills.manager import ALLOWED_SUBDIRS, SKILL_NAME_RE, SkillManager

_GITHUB_SHORTHAND_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SKIP_DIR_NAMES = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv"})
_PACKS_MANIFEST = ".packs.json"


@dataclass(slots=True)
class SkillInstallReport:
    """Summary of installing one or more skills from a local or Git source."""

    source: str
    pack_name: str = ""
    installed: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)


def derive_pack_name(source: str) -> str:
    """Derive a clean pack slug from a GitHub shorthand, Git URL, or local directory."""
    cleaned = source.strip().rstrip("/")
    cleaned = cleaned.removesuffix(".git")
    tail = cleaned.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    slug = re.sub(r"[^a-z0-9-]+", "-", tail.lower()).strip("-")
    return slug[:64] or "custom-pack"


def _read_packs_manifest(target_skills_dir: Path) -> dict[str, dict[str, Any]]:
    manifest = target_skills_dir / _PACKS_MANIFEST
    if not manifest.is_file():
        return {}
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    packs = data.get("packs") if isinstance(data, dict) else None
    return dict(packs) if isinstance(packs, dict) else {}


def _write_packs_manifest(target_skills_dir: Path, packs: dict[str, dict[str, Any]]) -> None:
    target_skills_dir.mkdir(parents=True, exist_ok=True)
    manifest = target_skills_dir / _PACKS_MANIFEST
    payload = json.dumps({"packs": packs}, indent=2, ensure_ascii=False)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            dir=target_skills_dir,
            prefix=".packs.",
            suffix=".tmp",
            delete=False,
            encoding="utf-8",
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, manifest)
    except BaseException:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def list_installed_packs(target_skills_dir: Path) -> list[dict[str, Any]]:
    """Return all recorded skill packs in *target_skills_dir*."""
    packs = _read_packs_manifest(target_skills_dir)
    return [{"name": name, **meta} for name, meta in sorted(packs.items())]


def remove_skill_or_pack(
    target_skills_dir: Path,
    name_or_pack: str,
) -> tuple[str, list[str]]:
    """Remove an entire skill pack (by pack name or source) or a single user skill.

    Returns `(kind, removed_skill_names)` where `kind` is `'pack'` or `'skill'`.
    """
    cleaned = name_or_pack.strip()
    packs = _read_packs_manifest(target_skills_dir)

    matched_pack: str | None = None
    if cleaned in packs:
        matched_pack = cleaned
    else:
        for pname, meta in packs.items():
            if meta.get("source") == cleaned:
                matched_pack = pname
                break

    manager = SkillManager(target_skills_dir)
    if matched_pack is not None:
        skill_names = list(packs[matched_pack].get("skills") or [])
        removed: list[str] = []
        for sname in skill_names:
            if manager.read_skill(sname) is not None and manager.delete(sname).success:
                removed.append(sname)
        packs.pop(matched_pack, None)
        _write_packs_manifest(target_skills_dir, packs)
        return "pack", removed

    res = manager.delete(cleaned)
    if not res.success:
        raise ValueError(res.error or f"Skill or pack {cleaned!r} not found.")
    # Prune deleted single skill from any pack manifest referencing it
    changed = False
    for pname in list(packs):
        skills = [s for s in packs[pname].get("skills", []) if s != cleaned]
        if len(skills) != len(packs[pname].get("skills", [])):
            changed = True
            if skills:
                packs[pname]["skills"] = skills
            else:
                packs.pop(pname, None)
    if changed:
        _write_packs_manifest(target_skills_dir, packs)
    return "skill", [cleaned]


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
    pack_name: str | None,
    force: bool,
    guard: bool,
) -> SkillInstallReport:
    resolved_pack = (pack_name or derive_pack_name(source_label)).strip()
    report = SkillInstallReport(source=source_label, pack_name=resolved_pack)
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

    pack_members = sorted(set(report.installed + report.updated + report.skipped))
    if pack_members:
        packs = _read_packs_manifest(target_skills_dir)
        existing_members = set(packs.get(resolved_pack, {}).get("skills", []))
        packs[resolved_pack] = {
            "source": source_label,
            "skills": sorted(existing_members | set(pack_members)),
            "installed_at": datetime.now(UTC).isoformat(),
        }
        _write_packs_manifest(target_skills_dir, packs)

    return report


def install_skills_from_source(
    source: str,
    target_skills_dir: Path,
    *,
    pack_name: str | None = None,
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
            pack_name=pack_name,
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
            pack_name=pack_name,
            force=force,
            guard=guard,
        )


__all__ = [
    "SkillInstallReport",
    "derive_pack_name",
    "discover_skill_dirs",
    "install_skills_from_source",
    "list_installed_packs",
    "remove_skill_or_pack",
    "resolve_skill_source",
]
