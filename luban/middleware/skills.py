"""Luban 技能中间件：原地替换 DeepAgents 内置的 `SkillsMiddleware`，补齐两个原生缺口。

背景（DeepAgents 原生已经做了什么）：
    DeepAgents 内置的 `SkillsMiddleware` 本身已经支持两项核心机制：
    1. 首轮冻结：会话第 1 轮扫描技能目录，把“技能名 + 简介 + 文件路径”存进 `state["skills_metadata"]`
       并拼入系统提示词；后续轮次不再重扫目录、不改系统提示词，保证 Prompt Cache 持续命中。
    2. 点名置顶（`pinned_skills`）：用户输入 `/技能名` 后，把技能名放进 `state["pinned_skills"]`，
       中间件在调模型前直接把该技能的 `SKILL.md` 全文作为一条消息插进对话，强制模型看到，
       然后清空 `pinned_skills`（一次性生效）。

为什么 Luban 还要重写 `LubanSkillsMiddleware`？（DeepAgents 原生的 2 个缺口）：
    1. 不支持禁用单个技能：原生实现会把目录下的技能全扫进去，无法按配置跳过 `disabled_skills`。
    2. 置顶找不到“本会话中途刚新建的技能”：原生 `before_model` 处理 `pinned_skills` 时，只会去
       第 1 轮冻结的 `state["skills_metadata"]` 里按名字查找，查不到就直接跳过。如果用户在当前
       对话里刚新建了一个技能（比如 `my-deploy`）并紧接着输入 `/my-deploy`，原生实现会直接忽略；
       而如果为了找到它就清空 `skills_metadata` 重扫，又会改写系统提示词导致整段 Prompt Cache 失效。

解决思路：
    继承 `SkillsMiddleware` 并把 `name` 固定返回 `"SkillsMiddleware"`，让 `create_deep_agent()`
    原地替换掉内置版本：
    - `before_agent` / `abefore_agent`：在父类首轮扫描结果上过滤掉 `disabled_skills`；
    - `before_model` / `abefore_model`：处理 `state["pinned_skills"]` 时，冻结名单里有的直接按
      已知路径读；找不到的则按高优先级到低优先级现找 `<目录>/<技能名>/SKILL.md` 并把正文插进消息，
      全程不动 `skills_metadata` 和系统提示词，既能马上用上新技能，又不破坏缓存。
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import PurePosixPath
from typing import Any, Optional

from deepagents.backends.protocol import BackendProtocol, FileDownloadResponse
from deepagents.backends.utils import to_posix_path
from deepagents.middleware.skills import (
    SKILLS_SYSTEM_PROMPT,
    SkillMetadata,
    SkillsMiddleware,
    SkillSource,
    SkillsState,
    SkillsStateUpdate,
    SkillToolResolver,
    _pin_update,
    _skill_metadata_from_response,
)
from langchain.agents.middleware.types import ContextT, ResponseT
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime


def _is_safe_skill_name(name: str) -> bool:
    """校验技能名是否为合法的单层目录名，防止拼接路径读文件时发生路径穿越。

    功能描述：
        因为 `before_model` 会拿 `state["pinned_skills"]` 里的名字直接拼出
        `<source>/<name>/SKILL.md` 去读文件，必须先拦住 `"../secret"`、`"/etc/passwd"`、
        `".hidden"` 这类非法名称。

    Args:
        name: 来自 `state["pinned_skills"]` 的技能名称字符串。

    Returns:
        bool: 非空、不含 `/`、`\\`、`..` 且不以 `.` 开头时返回 `True`，否则返回 `False`。
    """
    if not name or "/" in name or "\\" in name or ".." in name:
        return False
    return not name.startswith(".")


class LubanSkillsMiddleware(SkillsMiddleware[ContextT, ResponseT]):
    """继承并原地替换 DeepAgents `SkillsMiddleware` 的 Luban 技能中间件。

    功能描述：
        - `name`：固定返回 `"SkillsMiddleware"`，触发 `create_deep_agent()` 用本类替换内置实现；
        - `before_agent` / `abefore_agent`：复用父类第 1 轮扫描并冻结 `state["skills_metadata"]`
          的逻辑，再剔除 `disabled_skills` 中配置的禁用技能；
        - `before_model` / `abefore_model`：消费用户通过 `/技能名` 写入的 `state["pinned_skills"]`——
          冻结名单里有的按记录路径读，不在名单里（如本会话刚新建）的按高优先级到低优先级现找磁盘上的
          `SKILL.md` 读取，然后把正文插进对话消息并清空 `pinned_skills`，不改动已冻结的
          `skills_metadata` 和系统提示词。
    """

    def __init__(
        self,
        *,
        backend: BackendProtocol,
        sources: Sequence[SkillSource],
        system_prompt: str | None = SKILLS_SYSTEM_PROMPT,
        tools: Sequence[BaseTool | Callable[..., Any]] | SkillToolResolver | None = None,
        disabled_skills: Sequence[str] = (),
    ) -> None:
        """初始化 Luban 技能中间件。

        Args:
            backend: 文件系统后端，负责扫描技能目录和批量读取 `SKILL.md`。
            sources: 按“低优先级 → 高优先级”排列的技能目录路径列表（如
                `["/builtin-skills/", "/extra-skills-0/", "/skills/"]`），后面的目录同名覆盖前面的。
            system_prompt: 拼进系统提示词的技能目录模板；传 `None` 时不追加技能提示。
            tools: 可选的技能专属工具定义或解析器，原样透传给父类。
            disabled_skills: 要屏蔽的技能名集合（首轮扫描和 `/技能名` 置顶都会跳过它们）。
        """
        super().__init__(
            backend=backend,
            sources=sources,
            system_prompt=system_prompt,
            tools=tools,
        )
        self._disabled_skills: frozenset[str] = frozenset(disabled_skills)

    @property
    def name(self) -> str:
        """返回与内置类一致的名称 `"SkillsMiddleware"`，让 `create_deep_agent()` 原地替换它。"""
        return "SkillsMiddleware"

    def _filter_disabled(self, update: SkillsStateUpdate | None) -> SkillsStateUpdate | None:
        """把 `disabled_skills` 里的禁用技能从父类首轮扫描结果中剔除。

        Args:
            update: 父类 `before_agent` 返回的状态更新字典；第 2 轮起父类跳过扫描，这里为 `None`。

        Returns:
            SkillsStateUpdate | None: 过滤后的状态更新字典；无更新或未配置禁用技能时原样返回。
        """
        if update is None or not self._disabled_skills:
            return update
        filtered = [
            skill
            for skill in update["skills_metadata"]
            if skill["name"] not in self._disabled_skills
        ]
        return SkillsStateUpdate(
            skills_metadata=filtered,
            skills_load_errors=update.get("skills_load_errors", []),
        )

    def before_agent(
        self,
        state: SkillsState,
        runtime: Runtime | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> SkillsStateUpdate | None:
        """同步前置钩子：首轮扫描并冻结 `skills_metadata`，同时剔除禁用技能。

        Args:
            state: 当前图状态（第 2 轮起 `skills_metadata` 已非 `None`，父类会自动跳过重扫）。
            runtime: LangGraph 运行时上下文。
            config: 可选的 Runnable 运行配置。

        Returns:
            SkillsStateUpdate | None: 首轮返回过滤后的技能清单写入 `state`；后续轮次返回 `None`。
        """
        result = super().before_agent(state, runtime, config or {})  # type: ignore[arg-type]
        return self._filter_disabled(result)

    async def abefore_agent(
        self,
        state: SkillsState,
        runtime: Runtime | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> SkillsStateUpdate | None:
        """异步前置钩子：首轮异步扫描冻结 `skills_metadata`，同时剔除禁用技能。"""
        result = await super().abefore_agent(state, runtime, config or {})  # type: ignore[arg-type]
        return self._filter_disabled(result)

    def _prepare_pin_targets(
        self,
        names: Sequence[str],
        metadata_list: Sequence[SkillMetadata],
    ) -> tuple[list[str], dict[str, SkillMetadata], dict[str, list[tuple[str, str]]], list[str]]:
        """根据待置顶技能名和首轮冻结清单，整理出所有需要一次性读取的 `SKILL.md` 路径。

        功能描述：
            例如本轮 `names = ["skill-creator", "my-deploy"]`：
            1. 先对 `names` 保序去重，并剔除禁用技能名和非法路径名；
            2. 如果 `"skill-creator"` 已在首轮冻结的 `metadata_list` 里，直接取它记录好的路径；
            3. 如果 `"my-deploy"` 不在冻结清单里（比如聊到一半刚新建的），按 `reversed(self.sources)`
               （高优先级到低优先级，确保用户目录 `/skills/` 优先于 `/builtin-skills/`）生成全部
               候选 `<source>/my-deploy/SKILL.md` 路径，汇总进 `download_paths` 供后续一次性批量读取。

        Args:
            names: 用户本轮点名要立即加载的技能名列表（来自 `state["pinned_skills"]`）。
            metadata_list: 第 1 轮冻结在 `state["skills_metadata"]` 里的已知技能列表。

        Returns:
            tuple: 四元组 `(ordered_names, known, missing_candidates, download_paths)`：
                - `ordered_names`: 去重且通过安全/禁用校验后的有效技能名列表；
                - `known`: 在冻结清单中直接命中的 `{技能名: SkillMetadata}`；
                - `missing_candidates`: 不在冻结清单中的 `{技能名: [(技能目录, SKILL.md 路径), ...]}`；
                - `download_paths`: 汇总后的所有待批量读取的 `SKILL.md` 路径列表。
        """
        by_name = {skill["name"]: skill for skill in metadata_list}
        ordered_names = [
            name
            for name in dict.fromkeys(names)
            if name not in self._disabled_skills and _is_safe_skill_name(name)
        ]

        known: dict[str, SkillMetadata] = {}
        missing_candidates: dict[str, list[tuple[str, str]]] = {}
        download_paths: list[str] = []

        for name in ordered_names:
            if name in by_name:
                skill = by_name[name]
                known[name] = skill
                download_paths.append(skill["path"])
            else:
                candidates: list[tuple[str, str]] = []
                for source_path in reversed(self.sources):
                    skill_dir = str(PurePosixPath(to_posix_path(source_path)) / name)
                    skill_md = str(PurePosixPath(skill_dir) / "SKILL.md")
                    candidates.append((skill_dir, skill_md))
                    download_paths.append(skill_md)
                missing_candidates[name] = candidates

        return ordered_names, known, missing_candidates, download_paths

    def _resolve_pin_responses(
        self,
        ordered_names: list[str],
        known: dict[str, SkillMetadata],
        missing_candidates: dict[str, list[tuple[str, str]]],
        download_paths: list[str],
        responses: list[FileDownloadResponse],
    ) -> dict[str, Any]:
        """解析批量读取到的 `SKILL.md` 内容，生成“插入技能正文消息 + 清空 `pinned_skills`”的状态更新。

        Args:
            ordered_names: 过滤去重后的有效置顶技能名顺序。
            known: 在冻结清单里命中的已知技能元数据。
            missing_candidates: 本会话新建技能的候选路径列表（按高优先级到低优先级排列）。
            download_paths: 发起批量读取时传入的路径列表（与 `responses` 一一对应）。
            responses: `backend` 返回的文件读取结果列表。

        Returns:
            dict[str, Any]: 父类 `_pin_update()` 返回的状态更新字典：
                - 向 `messages` 追加带 `lc_source="pinned_skill"` 的技能正文消息；
                - 将 `pinned_skills` 重置清空为 `[]`；
                - 不修改 `skills_metadata` 和系统提示词，避免破坏 Prompt Cache。
        """
        by_path = dict(zip(download_paths, responses, strict=True))
        resolved_skills: list[SkillMetadata] = []
        resolved_responses: list[FileDownloadResponse] = []

        for name in ordered_names:
            if name in known:
                skill = known[name]
                resolved_skills.append(skill)
                resolved_responses.append(by_path[skill["path"]])
                continue
            for skill_dir, skill_md in missing_candidates.get(name, ()):
                resp = by_path[skill_md]
                meta = _skill_metadata_from_response(resp, skill_dir, skill_md)
                if meta is not None and meta["name"] == name:
                    resolved_skills.append(meta)
                    resolved_responses.append(resp)
                    break

        return _pin_update(resolved_skills, resolved_responses)

    def before_model(
        self,
        state: SkillsState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """同步模型前置钩子：读取用户本轮点名置顶的技能正文插进对话，然后清空 `pinned_skills`。

        功能描述：
            当用户在聊天里输入 `/技能名` 时，外层命令解析会把该技能名写入 `state["pinned_skills"]`。
            本钩子在发请求给大模型前消费它（平时没有点名则直接返回 `None` 跳过），既支持首轮已冻结
            的技能，也支持本会话中途刚新建的技能。

        Args:
            state: 当前图状态（读取 `pinned_skills` 与首轮冻结的 `skills_metadata`）。
            runtime: LangGraph 运行时上下文（本钩子未使用）。

        Returns:
            dict[str, Any] | None: 没有待置顶技能时返回 `None`；有则返回 `_pin_update()` 状态更新。
        """
        del runtime
        names = state.get("pinned_skills")
        if not names:
            return None
        ordered_names, known, missing_candidates, download_paths = self._prepare_pin_targets(
            names, state.get("skills_metadata") or []
        )
        responses = self._backend.download_files(download_paths) if download_paths else []
        return self._resolve_pin_responses(
            ordered_names, known, missing_candidates, download_paths, responses
        )

    async def abefore_model(
        self,
        state: SkillsState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """异步模型前置钩子：异步读取 `pinned_skills` 对应技能正文插进对话，然后清空 `pinned_skills`。

        Args:
            state: 当前图状态（读取 `pinned_skills` 与首轮冻结的 `skills_metadata`）。
            runtime: LangGraph 运行时上下文（本钩子未使用）。

        Returns:
            dict[str, Any] | None: 没有待置顶技能时返回 `None`；有则返回 `_pin_update()` 状态更新。
        """
        del runtime
        names = state.get("pinned_skills")
        if not names:
            return None
        ordered_names, known, missing_candidates, download_paths = self._prepare_pin_targets(
            names, state.get("skills_metadata") or []
        )
        responses = await self._backend.adownload_files(download_paths) if download_paths else []
        return self._resolve_pin_responses(
            ordered_names, known, missing_candidates, download_paths, responses
        )
