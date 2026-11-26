"""Hermes skills middleware preserving Prompt Cache invariance and same-session pinning."""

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
    if not name or "/" in name or "\\" in name or ".." in name:
        return False
    return not name.startswith(".")


class HermesSkillsMiddleware(SkillsMiddleware[ContextT, ResponseT]):
    """Drop-in replacement for `SkillsMiddleware` keeping `skills_metadata` frozen per session.

    When `pinned_skills` contains a skill created mid-session (not yet in the frozen
    `skills_metadata` index), probes `self._backend` directly across configured
    `self.sources` without mutating `skills_metadata` or the System Prompt.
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
        super().__init__(
            backend=backend,
            sources=sources,
            system_prompt=system_prompt,
            tools=tools,
        )
        self._disabled_skills: frozenset[str] = frozenset(disabled_skills)

    @property
    def name(self) -> str:
        """Match stock `SkillsMiddleware` slot name so `create_deep_agent` replaces it in-place."""
        return "SkillsMiddleware"

    def _filter_disabled(self, update: SkillsStateUpdate | None) -> SkillsStateUpdate | None:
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
        # LangGraph RunnableCallable accepts 'Optional[RunnableConfig]', not 'RunnableConfig | None'.
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> SkillsStateUpdate | None:
        """Load skills metadata once per thread (filtering disabled skills if configured)."""
        result = super().before_agent(state, runtime, config or {})  # type: ignore[arg-type]
        return self._filter_disabled(result)

    async def abefore_agent(
        self,
        state: SkillsState,
        runtime: Runtime | None = None,
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> SkillsStateUpdate | None:
        """Async load skills metadata once per thread (filtering disabled skills if configured)."""
        result = await super().abefore_agent(state, runtime, config or {})  # type: ignore[arg-type]
        return self._filter_disabled(result)

    def _prepare_pin_targets(
        self,
        names: Sequence[str],
        metadata_list: Sequence[SkillMetadata],
    ) -> tuple[list[str], dict[str, SkillMetadata], dict[str, list[tuple[str, str]]], list[str]]:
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
        """Pin requested skills, probing backend sources for mid-session creations."""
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
        """Async pin requested skills, probing backend sources for mid-session creations."""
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
