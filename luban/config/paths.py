"""Filesystem path resolution for DeepAgents-Hermes."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ENV_HOME_VAR = "LUBAN_HOME"
_LEGACY_ENV_HOME_VAR = "DEEPAGENTS_HERMES_HOME"
DEFAULT_HOME_DIR = Path.home() / ".luban"


@dataclass(frozen=True, slots=True)
class HermesPaths:
    """Resolved filesystem locations for DeepAgents-Hermes."""

    home: Path
    config_file: Path
    env_file: Path
    soul_file: Path
    memories_dir: Path
    memory_file: Path
    user_file: Path
    skills_dir: Path
    state_dir: Path
    checkpoints_db: Path
    archive_db: Path
    gateway_routes_file: Path
    logs_dir: Path

    @classmethod
    def from_home(cls, home: Path) -> HermesPaths:
        """Build a `HermesPaths` instance rooted at `home`."""
        memories_dir = home / "memories"
        state_dir = home / "state"
        return cls(
            home=home,
            config_file=home / "config.yaml",
            env_file=home / ".env",
            soul_file=home / "SOUL.md",
            memories_dir=memories_dir,
            memory_file=memories_dir / "MEMORY.md",
            user_file=memories_dir / "USER.md",
            skills_dir=home / "skills",
            state_dir=state_dir,
            checkpoints_db=state_dir / "checkpoints.sqlite",
            archive_db=state_dir / "archive.sqlite",
            gateway_routes_file=state_dir / "gateway_routes.json",
            logs_dir=home / "logs",
        )

    def ensure_dirs(self) -> None:
        """Create all runtime directories if they do not already exist."""
        for directory in (
            self.home,
            self.memories_dir,
            self.skills_dir,
            self.state_dir,
            self.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def _resolve_base_dir(base_dir: Path | None = None) -> Path:
    if base_dir is not None:
        return Path(base_dir).expanduser()
    env_home = os.environ.get(ENV_HOME_VAR) or os.environ.get(_LEGACY_ENV_HOME_VAR)
    if env_home:
        return Path(env_home).expanduser()
    return DEFAULT_HOME_DIR


def resolve_paths(base_dir: Path | None = None) -> HermesPaths:
    """Resolve `HermesPaths` for the active home directory."""
    return HermesPaths.from_home(_resolve_base_dir(base_dir))
