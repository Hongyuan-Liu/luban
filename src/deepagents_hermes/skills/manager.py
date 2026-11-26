"""Self-evolving skill manager with frontmatter validation, path confinement, and scanning."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import yaml

from deepagents_hermes.security import ThreatScanner

SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
ALLOWED_SUBDIRS = frozenset({"references", "templates", "scripts", "assets"})
MAX_SKILL_NAME_LEN = 64
MAX_SKILL_DESCRIPTION_LEN = 1024


@dataclass(frozen=True, slots=True)
class SkillResult:
    """Result of a skill management operation."""

    success: bool
    name: str
    path: str | None = None
    message: str = ""
    error: str | None = None


def _parse_frontmatter(content: str) -> tuple[dict[str, object] | None, str | None]:
    normalized = content.replace("\r\n", "\n")
    if not normalized.startswith("---\n"):
        return None, "SKILL.md must start with YAML frontmatter ('---')."
    rest = normalized[4:]
    end_idx = rest.find("\n---")
    if end_idx == -1:
        return None, "SKILL.md YAML frontmatter is missing a closing '---' delimiter."
    raw_yaml = rest[:end_idx]
    after = rest[end_idx + 4 :]
    if after and not after.startswith("\n"):
        return None, "SKILL.md closing '---' delimiter must be on its own line."

    try:
        parsed = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        return None, f"Invalid YAML frontmatter: {exc}"

    if not isinstance(parsed, dict):
        return None, "SKILL.md YAML frontmatter must be a mapping."
    return parsed, None


def _validate_frontmatter(
    expected_name: str, content: str
) -> tuple[dict[str, object] | None, str | None]:
    meta, parse_err = _parse_frontmatter(content)
    if parse_err is not None or meta is None:
        return None, parse_err

    fm_name = meta.get("name")
    if not isinstance(fm_name, str) or not SKILL_NAME_RE.match(fm_name):
        return None, (
            f"Frontmatter 'name' must be a string matching {SKILL_NAME_RE.pattern} "
            f"(max {MAX_SKILL_NAME_LEN} chars)."
        )
    if fm_name != expected_name:
        return None, f"Frontmatter 'name' ({fm_name!r}) must match skill name ({expected_name!r})."

    description = meta.get("description")
    if not isinstance(description, str) or not description.strip():
        return None, "Frontmatter 'description' must be a non-empty string."
    if len(description) > MAX_SKILL_DESCRIPTION_LEN:
        return None, (
            f"Frontmatter 'description' exceeds {MAX_SKILL_DESCRIPTION_LEN} characters "
            f"({len(description)})."
        )
    return meta, None


def _write_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent,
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


class SkillManager:
    """CRUD and supporting-file manager for `$HERMES_HOME/skills/`."""

    def __init__(
        self,
        skills_dir: Path,
        *,
        guard_agent_created: bool = False,
        scanner: ThreatScanner | None = None,
    ) -> None:
        self._skills_dir = Path(skills_dir)
        self._guard_agent_created = guard_agent_created
        self._scanner = scanner or ThreatScanner()

    def _fail(self, name: str, error: str, *, path: Path | None = None) -> SkillResult:
        return SkillResult(
            success=False,
            name=name,
            path=str(path) if path is not None else None,
            error=error,
        )

    def _resolve_skill_dir(self, name: str) -> tuple[Path | None, str | None]:
        if not isinstance(name, str) or not SKILL_NAME_RE.match(name):
            return None, (f"Invalid skill name {name!r}: must match {SKILL_NAME_RE.pattern}.")
        skills_root = self._skills_dir.resolve()
        skill_dir = self._skills_dir / name
        if skill_dir.is_symlink():
            return None, f"Skill directory {name!r} cannot be a symlink."
        resolved = skill_dir.resolve()
        if resolved == skills_root or not resolved.is_relative_to(skills_root):
            return None, f"Skill path for {name!r} escapes skills directory."
        return skill_dir, None

    def _resolve_confined_file(
        self,
        skill_dir: Path,
        rel_path: str,
        *,
        allow_skill_md: bool = False,
    ) -> tuple[Path | None, str | None]:
        if not rel_path or "\x00" in rel_path or "\\" in rel_path:
            return None, f"Invalid relative path: {rel_path!r}."
        if rel_path.startswith("/") or Path(rel_path).is_absolute():
            return None, f"Absolute paths are not allowed: {rel_path!r}."

        parts = Path(rel_path).parts
        if not parts or any(part in ("", ".", "..") for part in parts):
            return None, f"Path traversal segments are not allowed: {rel_path!r}."

        if rel_path == "SKILL.md":
            if not allow_skill_md:
                return None, "Use edit() or patch() to modify SKILL.md."
        elif len(parts) < 2 or parts[0] not in ALLOWED_SUBDIRS:
            allowed = ", ".join(sorted(ALLOWED_SUBDIRS))
            return None, (f"Supporting files must live under one of [{allowed}]: {rel_path!r}.")

        skill_root = skill_dir.resolve()
        cursor = skill_dir
        for part in parts:
            cursor = cursor / part
            if cursor.is_symlink():
                return None, f"Symlink traversal is not allowed: {rel_path!r}."

        target = skill_dir.joinpath(*parts)
        resolved = target.resolve()
        if resolved == skill_root or not resolved.is_relative_to(skill_root):
            return None, f"Resolved path escapes skill directory: {rel_path!r}."
        return target, None

    def _scan_if_guarded(self, content: str) -> str | None:
        if not self._guard_agent_created:
            return None
        return self._scanner.first_threat_message(content, scope="strict")

    def create(self, name: str, content: str) -> SkillResult:
        """Create a new skill directory with validated `SKILL.md`."""
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")

        if skill_dir.exists():
            return self._fail(
                name,
                f"Skill {name!r} already exists; use edit() or patch() instead.",
                path=skill_dir,
            )

        _, fm_err = _validate_frontmatter(name, content)
        if fm_err is not None:
            return self._fail(name, fm_err)

        skill_md = skill_dir / "SKILL.md"
        try:
            _write_atomic(skill_md, content)
            if (threat := self._scan_if_guarded(content)) is not None:
                shutil.rmtree(skill_dir, ignore_errors=True)
                return self._fail(
                    name,
                    f"Skill {name!r} blocked by security guard and rolled back: {threat}",
                )
        except OSError as exc:
            shutil.rmtree(skill_dir, ignore_errors=True)
            return self._fail(name, f"Failed to create skill {name!r}: {exc}")

        return SkillResult(
            success=True,
            name=name,
            path=str(skill_md),
            message=(
                f"Created skill {name!r} on disk. Invoke it this session via /{name} "
                "or start a /new session to include it in the system prompt index."
            ),
        )

    def edit(self, name: str, content: str) -> SkillResult:
        """Replace `SKILL.md` for an existing skill."""
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")

        skill_md = skill_dir / "SKILL.md"
        if not skill_dir.is_dir() or not skill_md.is_file() or skill_md.is_symlink():
            return self._fail(name, f"Skill {name!r} does not exist.")

        _, fm_err = _validate_frontmatter(name, content)
        if fm_err is not None:
            return self._fail(name, fm_err, path=skill_md)

        previous = skill_md.read_text(encoding="utf-8")
        try:
            _write_atomic(skill_md, content)
            if (threat := self._scan_if_guarded(content)) is not None:
                _write_atomic(skill_md, previous)
                return self._fail(
                    name,
                    f"Skill edit for {name!r} blocked by security guard and rolled back: {threat}",
                    path=skill_md,
                )
        except OSError as exc:
            with suppress(OSError):
                _write_atomic(skill_md, previous)
            return self._fail(name, f"Failed to edit skill {name!r}: {exc}", path=skill_md)

        return SkillResult(
            success=True,
            name=name,
            path=str(skill_md),
            message=f"Updated skill {name!r} SKILL.md on disk.",
        )

    def patch(
        self,
        name: str,
        old_text: str,
        new_text: str,
        *,
        rel_path: str = "SKILL.md",
    ) -> SkillResult:
        """Apply a targeted text replacement inside `SKILL.md` or a supporting file."""
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")
        if not skill_dir.is_dir():
            return self._fail(name, f"Skill {name!r} does not exist.")

        target, path_err = self._resolve_confined_file(skill_dir, rel_path, allow_skill_md=True)
        if path_err is not None or target is None:
            return self._fail(name, path_err or "Invalid relative path.")
        if not target.is_file():
            return self._fail(name, f"File {rel_path!r} not found in skill {name!r}.")
        if not old_text:
            return self._fail(name, "old_text must be non-empty.", path=target)

        current = target.read_text(encoding="utf-8")
        occurrences = current.count(old_text)
        if occurrences == 0:
            return self._fail(name, f"Text {old_text!r} not found in {rel_path!r}.", path=target)
        if occurrences > 1:
            return self._fail(
                name,
                f"Multiple ({occurrences}) matches for {old_text!r} in {rel_path!r}; provide more context.",
                path=target,
            )

        updated = current.replace(old_text, new_text, 1)
        if rel_path == "SKILL.md":
            _, fm_err = _validate_frontmatter(name, updated)
            if fm_err is not None:
                return self._fail(name, fm_err, path=target)

        try:
            _write_atomic(target, updated)
            if (threat := self._scan_if_guarded(updated)) is not None:
                _write_atomic(target, current)
                return self._fail(
                    name,
                    f"Patch to {rel_path!r} blocked by security guard and rolled back: {threat}",
                    path=target,
                )
        except OSError as exc:
            with suppress(OSError):
                _write_atomic(target, current)
            return self._fail(name, f"Failed to patch {rel_path!r}: {exc}", path=target)

        return SkillResult(
            success=True,
            name=name,
            path=str(target),
            message=f"Patched {rel_path} in skill {name!r}.",
        )

    def delete(self, name: str) -> SkillResult:
        """Delete an entire skill directory."""
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")
        if not skill_dir.is_dir():
            return self._fail(name, f"Skill {name!r} does not exist.")

        shutil.rmtree(skill_dir)
        return SkillResult(
            success=True,
            name=name,
            path=str(skill_dir),
            message=f"Deleted skill {name!r}.",
        )

    def write_file(self, name: str, rel_path: str, content: str) -> SkillResult:
        """Write a supporting file under an allowed subdirectory of an existing skill."""
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")
        if not skill_dir.is_dir():
            return self._fail(name, f"Skill {name!r} does not exist.")

        target, path_err = self._resolve_confined_file(skill_dir, rel_path, allow_skill_md=False)
        if path_err is not None or target is None:
            return self._fail(name, path_err or "Invalid relative path.")

        existed = target.exists()
        previous = target.read_text(encoding="utf-8") if existed and target.is_file() else None
        subdir = skill_dir / Path(rel_path).parts[0]
        subdir_existed = subdir.exists()

        try:
            _write_atomic(target, content)
            if (threat := self._scan_if_guarded(content)) is not None:
                if existed and previous is not None:
                    _write_atomic(target, previous)
                else:
                    target.unlink(missing_ok=True)
                    if not subdir_existed and subdir.is_dir():
                        shutil.rmtree(subdir, ignore_errors=True)
                return self._fail(
                    name,
                    f"Supporting file {rel_path!r} blocked by security guard and rolled back: {threat}",
                    path=target,
                )
        except OSError as exc:
            return self._fail(name, f"Failed to write {rel_path!r}: {exc}", path=target)

        return SkillResult(
            success=True,
            name=name,
            path=str(target),
            message=f"Wrote supporting file {rel_path} for skill {name!r}.",
        )

    def remove_file(self, name: str, rel_path: str) -> SkillResult:
        """Remove a supporting file from an existing skill."""
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return self._fail(name, dir_err or "Invalid skill directory.")
        if not skill_dir.is_dir():
            return self._fail(name, f"Skill {name!r} does not exist.")

        target, path_err = self._resolve_confined_file(skill_dir, rel_path, allow_skill_md=False)
        if path_err is not None or target is None:
            return self._fail(name, path_err or "Invalid relative path.")
        if not target.is_file():
            return self._fail(name, f"Supporting file {rel_path!r} does not exist.")

        target.unlink()
        return SkillResult(
            success=True,
            name=name,
            path=str(target),
            message=f"Removed supporting file {rel_path} from skill {name!r}.",
        )

    def list_skills(self) -> list[dict[str, str]]:
        """List valid skills in `skills_dir` with their name, description, and `SKILL.md` path."""
        if not self._skills_dir.is_dir():
            return []
        skills_root = self._skills_dir.resolve()
        results: list[dict[str, str]] = []
        for entry in sorted(self._skills_dir.iterdir(), key=lambda p: p.name):
            if entry.is_symlink() or not entry.is_dir():
                continue
            if not SKILL_NAME_RE.match(entry.name):
                continue
            skill_md = entry / "SKILL.md"
            if skill_md.is_symlink() or not skill_md.is_file():
                continue
            if not skill_md.resolve().is_relative_to(skills_root):
                continue
            try:
                content = skill_md.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            meta, err = _validate_frontmatter(entry.name, content)
            if err is not None or meta is None:
                continue
            results.append(
                {
                    "name": str(meta["name"]),
                    "description": str(meta["description"]).strip(),
                    "path": str(skill_md),
                }
            )
        return results

    def read_skill(self, name: str) -> str | None:
        """Read the `SKILL.md` contents of a named skill, or `None` if unavailable."""
        skill_dir, dir_err = self._resolve_skill_dir(name)
        if dir_err is not None or skill_dir is None:
            return None
        skill_md = skill_dir / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            return None
        if not skill_md.resolve().is_relative_to(self._skills_dir.resolve()):
            return None
        try:
            return skill_md.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None


DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent / "defaults"


def discover_all_skills(
    user_skills_dir: Path,
    *,
    builtin_dir: Path = DEFAULT_SKILLS_DIR,
    extra_dirs: Sequence[str | Path] = (),
    disabled: Sequence[str] = (),
) -> list[dict[str, str]]:
    """Discover enabled skills with `user > extra > builtin` precedence."""
    disabled_set = set(disabled)
    by_name: dict[str, dict[str, str]] = {}
    sources: list[tuple[str, Path]] = [("builtin", builtin_dir)]
    for raw_dir in extra_dirs:
        sources.append(("extra", Path(raw_dir).expanduser()))
    sources.append(("user", user_skills_dir))

    for source_label, directory in sources:
        if not directory.is_dir():
            continue
        for item in SkillManager(directory).list_skills():
            if item["name"] not in disabled_set:
                by_name[item["name"]] = {**item, "source": source_label}

    return [by_name[name] for name in sorted(by_name)]


def read_skill_across_dirs(
    name: str,
    user_skills_dir: Path,
    *,
    builtin_dir: Path = DEFAULT_SKILLS_DIR,
    extra_dirs: Sequence[str | Path] = (),
) -> tuple[str, str] | None:
    """Read `(source, content)` for `name` using `user > extra > builtin` precedence."""
    sources: list[tuple[str, Path]] = [("user", user_skills_dir)]
    for raw_dir in reversed(list(extra_dirs)):
        sources.append(("extra", Path(raw_dir).expanduser()))
    sources.append(("builtin", builtin_dir))

    for source_label, directory in sources:
        if not directory.is_dir():
            continue
        content = SkillManager(directory).read_skill(name)
        if content is not None:
            return source_label, content
    return None
