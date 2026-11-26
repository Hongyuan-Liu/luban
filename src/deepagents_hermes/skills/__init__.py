"""Self-evolving skill manager and built-in default skills."""

from deepagents_hermes.skills.installer import (
    SkillInstallReport,
    derive_pack_name,
    discover_skill_dirs,
    install_skills_from_source,
    list_installed_packs,
    remove_skill_or_pack,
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
    "derive_pack_name",
    "discover_skill_dirs",
    "install_skills_from_source",
    "list_installed_packs",
    "remove_skill_or_pack",
    "resolve_skill_source",
]
