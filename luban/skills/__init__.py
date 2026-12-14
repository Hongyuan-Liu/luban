"""Luban 技能管理包：提供技能目录读写、格式校验、多目录发现与技能包安装能力。

各模块职责一览：
- `manager.py`: 管理单个技能目录下的 `SKILL.md` 与附属文件，封装 YAML frontmatter 校验、
  路径限制、可选安全扫描，以及按 `user > extra > builtin` 优先级跨目录发现与读取技能；
- `installer.py`: 支持从本地目录、GitHub `owner/repo` 简写或 Git URL 批量安装、列举和卸载
  技能包，并通过 `.packs.json` 记录来源与成员清单。
"""

from luban.skills.installer import (
    SkillInstallReport,
    derive_pack_name,
    discover_skill_dirs,
    install_skills_from_source,
    list_installed_packs,
    remove_skill_or_pack,
    resolve_skill_source,
)
from luban.skills.manager import (
    ALLOWED_SUBDIRS,
    DEFAULT_SKILLS_DIR,
    MAX_SKILL_DESCRIPTION_LEN,
    MAX_SKILL_NAME_LEN,
    SKILL_NAME_RE,
    SkillManager,
    SkillResult,
    discover_all_skills,
    read_skill_across_dirs,
)

__all__ = [
    "ALLOWED_SUBDIRS",
    "DEFAULT_SKILLS_DIR",
    "MAX_SKILL_DESCRIPTION_LEN",
    "MAX_SKILL_NAME_LEN",
    "SKILL_NAME_RE",
    "SkillInstallReport",
    "SkillManager",
    "SkillResult",
    "derive_pack_name",
    "discover_all_skills",
    "discover_skill_dirs",
    "install_skills_from_source",
    "list_installed_packs",
    "read_skill_across_dirs",
    "remove_skill_or_pack",
    "resolve_skill_source",
]
