"""Profile-aware directory and file path resolution for DeepAgents-Hermes."""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

ENV_HOME_VAR = "DEEPAGENTS_HERMES_HOME"
DEFAULT_HOME_DIR = Path.home() / ".deepagents-hermes"
PROFILE_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")


@dataclass(frozen=True, slots=True)
class HermesPaths:
    """Resolved filesystem locations for a single Hermes profile."""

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
    cron_dir: Path
    cron_jobs_file: Path
    cron_lock_file: Path
    cron_outputs_dir: Path
    logs_dir: Path

    @classmethod
    def from_home(cls, home: Path) -> HermesPaths:
        """Build a `HermesPaths` instance rooted at `home`."""
        memories_dir = home / "memories"
        state_dir = home / "state"
        cron_dir = home / "cron"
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
            cron_dir=cron_dir,
            cron_jobs_file=cron_dir / "jobs.json",
            cron_lock_file=cron_dir / ".tick.lock",
            cron_outputs_dir=cron_dir / "outputs",
            logs_dir=home / "logs",
        )

    def ensure_dirs(self) -> None:
        """Create all profile directories if they do not already exist."""
        for directory in (
            self.home,
            self.memories_dir,
            self.skills_dir,
            self.state_dir,
            self.cron_dir,
            self.cron_outputs_dir,
            self.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def _resolve_base_dir(base_dir: Path | None = None) -> Path:
    if base_dir is not None:
        return Path(base_dir).expanduser()
    env_home = os.environ.get(ENV_HOME_VAR)
    if env_home:
        return Path(env_home).expanduser()
    return DEFAULT_HOME_DIR


def validate_profile_name(name: str, *, allow_default: bool = False) -> str:
    """Validate a profile name against the allowed identifier pattern."""
    if not allow_default and name == "default":
        raise ValueError("Profile name 'default' is reserved for the root home directory.")
    if not PROFILE_NAME_RE.match(name):
        raise ValueError(f"Invalid profile name {name!r}: must match {PROFILE_NAME_RE.pattern}.")
    return name


def resolve_paths(profile: str | None = None, base_dir: Path | None = None) -> HermesPaths:
    """Resolve `HermesPaths` for the default home or a named profile."""
    root = _resolve_base_dir(base_dir)
    if profile is None or profile == "" or profile == "default":
        return HermesPaths.from_home(root)
    validate_profile_name(profile, allow_default=False)
    return HermesPaths.from_home(root / "profiles" / profile)


def list_profiles(base_dir: Path | None = None) -> list[str]:
    """List available profiles, starting with 'default' followed by named profiles."""
    root = _resolve_base_dir(base_dir)
    profiles = ["default"]
    profiles_dir = root / "profiles"
    if profiles_dir.is_dir():
        named = sorted(
            entry.name
            for entry in profiles_dir.iterdir()
            if entry.is_dir() and PROFILE_NAME_RE.match(entry.name) and entry.name != "default"
        )
        profiles.extend(named)
    return profiles


def create_profile(
    name: str,
    *,
    clone_from: str | None = None,
    base_dir: Path | None = None,
) -> HermesPaths:
    """Create an isolated profile directory, optionally cloning config/SOUL/skills."""
    validate_profile_name(name, allow_default=False)
    target = resolve_paths(profile=name, base_dir=base_dir)
    if target.home.exists():
        raise FileExistsError(f"Profile {name!r} already exists at {target.home}.")

    src: HermesPaths | None = None
    if clone_from is not None:
        validate_profile_name(clone_from, allow_default=True)
        src = resolve_paths(
            profile=None if clone_from == "default" else clone_from, base_dir=base_dir
        )
        if not src.home.exists():
            raise FileNotFoundError(f"Source profile {clone_from!r} does not exist.")

    target.ensure_dirs()
    if src is not None:
        if src.config_file.is_file():
            shutil.copy2(src.config_file, target.config_file)
        if src.soul_file.is_file():
            shutil.copy2(src.soul_file, target.soul_file)
        if src.skills_dir.is_dir():
            shutil.copytree(src.skills_dir, target.skills_dir, dirs_exist_ok=True)
    return target


def delete_profile(name: str, *, base_dir: Path | None = None) -> None:
    """Delete a named profile directory tree. Rejects 'default'."""
    validate_profile_name(name, allow_default=False)
    target = resolve_paths(profile=name, base_dir=base_dir)
    if not target.home.exists():
        raise FileNotFoundError(f"Profile {name!r} does not exist.")
    shutil.rmtree(target.home)
