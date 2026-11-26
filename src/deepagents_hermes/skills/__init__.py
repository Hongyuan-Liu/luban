"""Self-evolving skill manager and built-in default skills."""

from deepagents_hermes.skills.installer import (
    SkillInstallReport,
    discover_skill_dirs,
    install_skills_from_source,
    resolve_skill_source,
)
from deepagents_hermes.skills.manager import (
    ALLOWED_SUBDIRS,
    MAX_SKILL_DESCRIPTION_LEN,
    MAX_SKILL_NAME_LEN,
    SKILL_NAME_RE,
    SkillManager,
    SkillResult,
)

__all__ = [
    "ALLOWED_SUBDIRS",
    "MAX_SKILL_DESCRIPTION_LEN",
    "MAX_SKILL_NAME_LEN",
    "SKILL_NAME_RE",
    "SkillInstallReport",
    "SkillManager",
    "SkillResult",
    "discover_skill_dirs",
    "install_skills_from_source",
    "resolve_skill_source",
]
