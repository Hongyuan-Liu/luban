"""Lightweight zero-build Web Inspector UI and read-only inspection API for the Gateway."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.responses import HTMLResponse

from deepagents_hermes.cron import CronStore
from deepagents_hermes.gateway.router import SessionRouter
from deepagents_hermes.memory import ENTRY_DELIMITER
from deepagents_hermes.skills import SkillManager
from deepagents_hermes.storage import SessionArchive

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills" / "defaults"


def _read_memory_file(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    if not raw.strip():
        return []
    return [entry.strip() for entry in raw.split(ENTRY_DELIMITER) if entry.strip()]


def _serialized_len(entries: list[str]) -> int:
    if not entries:
        return 0
    return len(ENTRY_DELIMITER.join(entries))


def _collect_skills(user_skills_dir: Path) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    if _DEFAULT_SKILLS_DIR.is_dir():
        for item in SkillManager(_DEFAULT_SKILLS_DIR).list_skills():
            seen[item["name"]] = {**item, "source": "builtin"}
    if user_skills_dir.is_dir():
        for item in SkillManager(user_skills_dir).list_skills():
            seen[item["name"]] = {**item, "source": "user"}
    return [seen[name] for name in sorted(seen)]


def _read_skill_body(name: str, user_skills_dir: Path) -> tuple[str, str] | None:
    if user_skills_dir.is_dir():
        content = SkillManager(user_skills_dir).read_skill(name)
        if content is not None:
            return ("user", content)
    if _DEFAULT_SKILLS_DIR.is_dir():
        content = SkillManager(_DEFAULT_SKILLS_DIR).read_skill(name)
        if content is not None:
            return ("builtin", content)
    return None


def mount_web_ui(
    app: FastAPI,
    router: SessionRouter,
    archive: SessionArchive,
    *,
    verify_auth: Callable[..., Any],
    cron_store: CronStore | None = None,
) -> None:
    """Attach the Web Inspector SPA (`GET /`) and read-only inspection routes to *app*."""
    index_path = _STATIC_DIR / "index.html"
    auth_dep = [Depends(verify_auth)]

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def web_index() -> HTMLResponse:
        if not index_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Web UI asset not found.",
            )
        return HTMLResponse(content=index_path.read_text(encoding="utf-8"))

    @app.get("/v1/status", dependencies=auth_dep)
    async def inspector_status() -> dict[str, Any]:
        cfg = router.runtime.config
        usage = archive.get_usage_totals()
        return {
            "model": cfg.model.primary,
            "fallbacks": list(cfg.model.fallbacks),
            "base_url": cfg.model.base_url,
            "approval_mode": router.runtime.bundle.approval_policy.approval_mode,
            "enabled_toolsets": list(cfg.toolsets.enabled),
            "webhook_enabled": router.webhook_runtime is not None,
            "usage": asdict(usage),
        }

    @app.get("/v1/memory", dependencies=auth_dep)
    async def inspector_memory() -> dict[str, Any]:
        paths = router.runtime.paths
        mem_cfg = router.runtime.config.memory
        memory_entries = _read_memory_file(paths.memory_file)
        user_entries = _read_memory_file(paths.user_file)
        return {
            "enabled": mem_cfg.enabled,
            "memory": {
                "entries": memory_entries,
                "char_count": _serialized_len(memory_entries),
                "char_limit": mem_cfg.memory_char_limit,
                "path": str(paths.memory_file),
            },
            "user": {
                "entries": user_entries,
                "char_count": _serialized_len(user_entries),
                "char_limit": mem_cfg.user_char_limit,
                "path": str(paths.user_file),
            },
        }

    @app.get("/v1/skills", dependencies=auth_dep)
    async def inspector_skills() -> dict[str, Any]:
        skills = _collect_skills(router.runtime.paths.skills_dir)
        return {"skills": skills}

    @app.get("/v1/skills/{name}", dependencies=auth_dep)
    async def inspector_skill_detail(name: str) -> dict[str, Any]:
        found = _read_skill_body(name, router.runtime.paths.skills_dir)
        if found is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Skill '{name}' not found.",
            )
        source, content = found
        return {"name": name, "source": source, "content": content}

    @app.get("/v1/sessions/search", dependencies=auth_dep)
    async def search_sessions(
        q: str = Query(default="", max_length=500),
        limit: int = Query(default=10, ge=1, le=50),
    ) -> dict[str, Any]:
        query = q.strip()
        if not query:
            sessions = archive.browse_sessions(limit=limit, include_cron=True)
            return {"mode": "browse", "sessions": [asdict(item) for item in sessions]}
        hits = archive.search_discover(query, limit=limit, window=3)
        formatted_hits: list[dict[str, Any]] = []
        for hit in hits:
            anchor_msg = next(
                (m for m in hit.anchor_messages if m.id == hit.matched_message_id),
                hit.anchor_messages[0] if hit.anchor_messages else None,
            )
            snippet = anchor_msg.content[:240] if anchor_msg is not None else ""
            formatted_hits.append(
                {
                    "session_id": hit.session_id,
                    "thread_id": hit.thread_id,
                    "source": hit.source,
                    "title": hit.title,
                    "snippet": snippet,
                    "matched_message_id": hit.matched_message_id,
                    "anchor_messages": [asdict(m) for m in hit.anchor_messages],
                }
            )
        return {
            "mode": "discover",
            "query": query,
            "hits": formatted_hits,
        }

    @app.get("/v1/sessions/{session_id}", dependencies=auth_dep)
    async def session_transcript(session_id: str) -> dict[str, Any]:
        result = archive.get_session_transcript(session_id)
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Session '{session_id}' not found.",
            )
        session, messages = result
        return {
            "session": asdict(session),
            "messages": [asdict(m) for m in messages],
        }

    @app.get("/v1/cron", dependencies=auth_dep)
    async def inspector_cron() -> dict[str, Any]:
        paths = router.runtime.paths
        active_store = cron_store or CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)
        jobs = active_store.list_jobs()
        return {"jobs": [job.model_dump(mode="json") for job in jobs]}


__all__ = ["mount_web_ui"]
