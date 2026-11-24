"""CompositeBackend assembly and virtual-path permission rules for DeepAgents-Hermes."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from deepagents import FilesystemPermission
from deepagents.backends.composite import CompositeBackend
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.local_shell import LocalShellBackend
from deepagents.backends.protocol import BackendProtocol

from deepagents_hermes import skills as skills_pkg
from deepagents_hermes.config import HermesPaths

BUILTIN_SKILLS_DIR = Path(skills_pkg.__file__).resolve().parent / "defaults"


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
        default_backend = FilesystemBackend(root_dir=workspace, virtual_mode=True)
    else:
        default_backend = LocalShellBackend(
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
