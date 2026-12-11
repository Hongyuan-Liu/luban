"""可复用技能管理（`skill_manage`）LangChain 工具实现。

本模块将 `SkillManager` 暴露的技能生命周期与附属文件管理接口封装为单个 `skill_manage` 工具，
支持 `list`、`read`、`create`、`edit`、`patch`、`delete`、`write_file` 和 `remove_file`
八种操作。工具对缺少必要参数（如 `name` 或 `rel_path`）及未知操作名均返回结构化错误 JSON，
避免直接抛错打断模型执行，并通过 `_serialize_skill_result` 统一输出操作结果格式。
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import BaseTool, tool

from luban.skills import SkillManager, SkillResult


def _serialize_skill_result(action: str, result: SkillResult) -> str:
    """将 `SkillResult` 序列化为统一的 JSON 字符串。

    Args:
        action: 本次执行的技能管理操作名（如 `"create"`、`"patch"`、`"write_file"`）。
        result: `SkillManager` 返回的结构化执行结果。

    Returns:
        包含 `success`、`action`、`name`、`path`、`message` 和 `error` 字段的 UTF-8 JSON 字符串。
    """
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
    """创建绑定到指定 `SkillManager` 实例的 `skill_manage` 工具。

    功能描述:
        将 `manager` 的列出、读取、创建、编辑、局部补丁、删除及附属文件读写方法统一分发到
        单个工具入口中；除 `list` 外均强制校验 `name` 非空，`write_file` 与 `remove_file`
        额外校验 `rel_path` 非空，`patch` 在未指定 `rel_path` 时默认修改 `SKILL.md`。

    Args:
        manager: 负责技能目录校验、文件读写与安全防护的 `SkillManager` 实例。

    Returns:
        可直接注册给 LangChain / DeepAgents 使用的 `BaseTool` 实例（工具名 `skill_manage`）。
    """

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
