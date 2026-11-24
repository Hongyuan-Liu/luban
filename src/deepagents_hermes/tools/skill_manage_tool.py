"""Self-evolving skill management LangChain tool."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import BaseTool, tool

from deepagents_hermes.skills import SkillManager, SkillResult


def _serialize_skill_result(action: str, result: SkillResult) -> str:
    payload: dict[str, Any] = {
        "success": result.success,
        "action": action,
        "name": result.name,
        "path": result.path,
        "message": result.message,
        "error": result.error,
    }
    return json.dumps(payload, ensure_ascii=False)


def create_skill_manage_tool(manager: SkillManager) -> BaseTool:
    """Create the `skill_manage` tool bound to a `SkillManager` instance."""

    @tool("skill_manage")
    def skill_manage_tool(
        action: str,
        name: str = "",
        content: str = "",
        old_text: str = "",
        new_text: str = "",
        rel_path: str | None = None,
    ) -> str:
        """Create, edit, patch, read, list, delete, or attach supporting files to skills.

        Args:
            action: One of "create", "edit", "patch", "delete", "write_file",
                "remove_file", "list", or "read".
            name: Skill identifier in kebab-case (required for all actions except "list").
            content: Full SKILL.md or supporting file contents for "create", "edit", or "write_file".
            old_text: Exact substring to replace in "patch".
            new_text: Replacement text for "patch".
            rel_path: Relative path within the skill directory (defaults to "SKILL.md" for "patch";
                required under references/, templates/, scripts/, or assets/ for file actions).
        """
        if action == "list":
            return json.dumps(
                {"success": True, "action": action, "skills": manager.list_skills()},
                ensure_ascii=False,
            )

        if not name:
            return json.dumps(
                {"success": False, "action": action, "error": "Skill 'name' is required."},
                ensure_ascii=False,
            )

        if action == "read":
            skill_text = manager.read_skill(name)
            if skill_text is None:
                return json.dumps(
                    {
                        "success": False,
                        "action": action,
                        "name": name,
                        "error": f"Skill {name!r} not found.",
                    },
                    ensure_ascii=False,
                )
            return json.dumps(
                {"success": True, "action": action, "name": name, "content": skill_text},
                ensure_ascii=False,
            )

        if action == "create":
            return _serialize_skill_result(action, manager.create(name, content))
        if action == "edit":
            return _serialize_skill_result(action, manager.edit(name, content))
        if action == "patch":
            target_rel = rel_path or "SKILL.md"
            return _serialize_skill_result(
                action, manager.patch(name, old_text, new_text, rel_path=target_rel)
            )
        if action == "delete":
            return _serialize_skill_result(action, manager.delete(name))
        if action == "write_file":
            if not rel_path:
                return json.dumps(
                    {
                        "success": False,
                        "action": action,
                        "name": name,
                        "error": "rel_path is required for write_file.",
                    },
                    ensure_ascii=False,
                )
            return _serialize_skill_result(action, manager.write_file(name, rel_path, content))
        if action == "remove_file":
            if not rel_path:
                return json.dumps(
                    {
                        "success": False,
                        "action": action,
                        "name": name,
                        "error": "rel_path is required for remove_file.",
                    },
                    ensure_ascii=False,
                )
            return _serialize_skill_result(action, manager.remove_file(name, rel_path))

        return json.dumps(
            {
                "success": False,
                "action": action,
                "name": name,
                "error": (
                    f"Unsupported skill_manage action {action!r}. Expected one of "
                    "'create', 'edit', 'patch', 'delete', 'write_file', 'remove_file', 'list', 'read'."
                ),
            },
            ensure_ascii=False,
        )

    return skill_manage_tool
