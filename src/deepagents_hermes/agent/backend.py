"""CompositeBackend assembly and virtual-path permission rules for DeepAgents-Hermes."""

from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

from deepagents import FilesystemPermission
from deepagents.backends.composite import CompositeBackend
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.local_shell import LocalShellBackend
from deepagents.backends.protocol import BackendProtocol, GrepMatch, GrepResult

from deepagents_hermes import skills as skills_pkg
from deepagents_hermes.config import HermesPaths

BUILTIN_SKILLS_DIR = Path(skills_pkg.__file__).resolve().parent / "defaults"
_DEFAULT_MAX_GREP_MATCHES = 200


def _normalize_search_root(cwd: Path, raw_path: str | None) -> tuple[Path | None, str | None]:
    root = cwd.resolve()
    if not raw_path or raw_path in (".", "/"):
        return root, None
    cleaned = raw_path.strip()
    candidate_raw = Path(cleaned)
    if candidate_raw.is_absolute():
        resolved_abs = candidate_raw.resolve()
        if resolved_abs == root or resolved_abs.is_relative_to(root):
            target = resolved_abs
        else:
            target = (root / cleaned.lstrip("/")).resolve()
    else:
        target = (root / cleaned).resolve()
    if target != root and not target.is_relative_to(root):
        return None, f"Path {raw_path!r} escapes workspace root."
    if not target.exists():
        return None, f"Path {raw_path!r} does not exist."
    return target, None


def _grep_with_ripgrep(
    rg_bin: str,
    root: Path,
    target: Path,
    pattern: str,
    glob: str | None,
    cap: int,
) -> GrepResult | None:
    cmd = [
        rg_bin,
        "--no-heading",
        "--with-filename",
        "--line-number",
        "--color=never",
        "--max-filesize=2M",
    ]
    if glob:
        cmd.extend(["--glob", glob])
    cmd.extend(["-e", pattern, str(target)])
    proc = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=30)
    if proc.returncode == 2:
        # Invalid regex syntax: fall back to literal fixed-string search
        fixed_cmd = [
            rg_bin,
            "--fixed-strings",
            "--no-heading",
            "--with-filename",
            "--line-number",
            "--color=never",
            "--max-filesize=2M",
        ]
        if glob:
            fixed_cmd.extend(["--glob", glob])
        fixed_cmd.extend(["-e", pattern, str(target)])
        proc = subprocess.run(fixed_cmd, check=False, capture_output=True, text=True, timeout=30)
        if proc.returncode == 2:
            return None
    matches: list[GrepMatch] = []
    truncated = False
    for raw_line in proc.stdout.splitlines():
        parts = raw_line.split(":", 2)
        if len(parts) < 3:
            continue
        file_str, line_str, text = parts
        if not line_str.isdigit():
            continue
        try:
            rel = Path(file_str).resolve().relative_to(root).as_posix()
        except ValueError:
            rel = file_str
        matches.append(GrepMatch(path=f"/{rel}", line=int(line_str), text=text))
        if len(matches) >= cap:
            truncated = True
            break
    return GrepResult(matches=matches, truncated=truncated)


def _grep_with_python(
    root: Path,
    target: Path,
    pattern: str,
    glob: str | None,
    cap: int,
) -> GrepResult:
    try:
        regex = re.compile(pattern)
    except re.error:
        regex = re.compile(re.escape(pattern))

    files = [target] if target.is_file() else sorted(p for p in target.rglob("*") if p.is_file())
    matches: list[GrepMatch] = []
    truncated = False
    for file_path in files:
        if ".git" in file_path.parts:
            continue
        try:
            rel = file_path.relative_to(root).as_posix()
        except ValueError:
            continue
        if glob and not (fnmatch.fnmatch(rel, glob) or fnmatch.fnmatch(file_path.name, glob)):
            continue
        try:
            if file_path.stat().st_size > 2 * 1024 * 1024:
                continue
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for lineno, line in enumerate(content.splitlines(), 1):
            if regex.search(line):
                matches.append(GrepMatch(path=f"/{rel}", line=lineno, text=line))
                if len(matches) >= cap:
                    return GrepResult(matches=matches, truncated=True)
    return GrepResult(matches=matches, truncated=truncated)


class _RegexGrepMixin:
    """Mixin upgrading DeepAgents literal-only `grep` to native regex search (ripgrep / Python)."""

    cwd: Path

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        context_lines: int = 0,
    ) -> GrepResult:
        del context_lines
        root = self.cwd.resolve()
        target, err = _normalize_search_root(root, path)
        if err is not None or target is None:
            return GrepResult(error=err or "Invalid search path.")
        cap = max_count if (max_count is not None and max_count > 0) else _DEFAULT_MAX_GREP_MATCHES
        rg_bin = shutil.which("rg")
        if rg_bin:
            rg_res = _grep_with_ripgrep(rg_bin, root, target, pattern, glob, cap)
            if rg_res is not None:
                return rg_res
        return _grep_with_python(root, target, pattern, glob, cap)


class _RegexLocalShellBackend(_RegexGrepMixin, LocalShellBackend):
    """`LocalShellBackend` with regex-capable `grep` and host-path normalization."""


class _RegexFilesystemBackend(_RegexGrepMixin, FilesystemBackend):
    """Read-only `FilesystemBackend` with regex-capable `grep` and host-path normalization."""


def build_hermes_backend(
    workspace_dir: Path,
    paths: HermesPaths,
    *,
    shell_timeout: int = 120,
    read_only: bool = False,
) -> tuple[CompositeBackend, list[FilesystemPermission]]:
    """Build `CompositeBackend` and `FilesystemPermission` rules for workspace/memory/skills."""
    workspace = Path(workspace_dir).resolve()
    default_backend: BackendProtocol
    if read_only:
        default_backend = _RegexFilesystemBackend(root_dir=workspace, virtual_mode=True)
    else:
        default_backend = _RegexLocalShellBackend(
            root_dir=workspace,
            virtual_mode=True,
            timeout=shell_timeout,
            inherit_env=False,
        )

    routes: dict[str, BackendProtocol] = {
        "/memories/": FilesystemBackend(root_dir=paths.memories_dir, virtual_mode=True),
        "/skills/": FilesystemBackend(root_dir=paths.skills_dir, virtual_mode=True),
        "/builtin-skills/": FilesystemBackend(root_dir=BUILTIN_SKILLS_DIR, virtual_mode=True),
    }

    protected_paths = ["/memories/**", "/skills/**", "/builtin-skills/**"]
    if read_only:
        # Only valid when default backend does not implement SandboxBackendProtocol.
        protected_paths.append("/**")

    permissions = [
        FilesystemPermission(
            operations=["write"],
            paths=protected_paths,
            mode="deny",
        )
    ]
    return CompositeBackend(default=default_backend, routes=routes), permissions


def mount_extra_skill_dirs(
    backend: CompositeBackend,
    permissions: list[FilesystemPermission],
    extra_dirs: Sequence[str],
) -> list[str]:
    """Mount configured read-only extra skill directories onto `backend` and return sources."""
    sources: list[str] = ["/builtin-skills/"]
    extra_denied_paths: list[str] = []

    for idx, raw_dir in enumerate(extra_dirs):
        resolved = Path(raw_dir).expanduser().resolve()
        if not resolved.is_dir():
            continue
        route = f"/extra-skills-{idx}/"
        backend.routes[route] = FilesystemBackend(root_dir=resolved, virtual_mode=True)
        sources.append(route)
        extra_denied_paths.append(f"/extra-skills-{idx}/**")

    if extra_denied_paths:
        backend.sorted_routes = sorted(
            backend.routes.items(), key=lambda item: len(item[0]), reverse=True
        )
        permissions.append(
            FilesystemPermission(
                operations=["write"],
                paths=extra_denied_paths,
                mode="deny",
            )
        )

    sources.append("/skills/")
    return sources
