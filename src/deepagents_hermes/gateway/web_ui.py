"""Zero-build Web Workbench UI and inspection/management API for the Gateway."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from deepagents_hermes.cron import CronStore
from deepagents_hermes.gateway.router import SessionRouter
from deepagents_hermes.memory import ENTRY_DELIMITER
from deepagents_hermes.skills import SkillManager
from deepagents_hermes.storage import SessionArchive

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills" / "defaults"
_STATIC_MIME: dict[str, str] = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
}


class MemoryAddRequest(BaseModel):
    """Payload for `POST /v1/memory`."""

    target: Literal["memory", "user"]
    content: str = Field(min_length=1)


class MemoryReplaceRequest(BaseModel):
    """Payload for `PUT /v1/memory`."""

    target: Literal["memory", "user"]
    old_text: str = Field(min_length=1)
    content: str = Field(min_length=1)


class MemoryDeleteRequest(BaseModel):
    """Payload for `DELETE /v1/memory`."""

    target: Literal["memory", "user"]
    old_text: str = Field(min_length=1)


class SkillCreateRequest(BaseModel):
    """Payload for `POST /v1/skills`."""

    name: str = Field(min_length=1, max_length=64)
    content: str = Field(min_length=1)


class SkillEditRequest(BaseModel):
    """Payload for `PUT /v1/skills/{name}`."""

    content: str = Field(min_length=1)


class CronCreateRequest(BaseModel):
    """Payload for `POST /v1/cron`."""

    name: str = Field(min_length=1)
    schedule: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    delivery_target: str = "local"
    enabled: bool = True


class CronUpdateRequest(BaseModel):
    """Payload for `PATCH /v1/cron/{job_id}`."""

    name: str | None = None
    schedule: str | None = None
    prompt: str | None = None
    delivery_target: str | None = None
    enabled: bool | None = None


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


def _memory_payload(router: SessionRouter) -> dict[str, Any]:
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


def mount_web_ui(
    app: FastAPI,
    router: SessionRouter,
    archive: SessionArchive,
    *,
    verify_auth: Callable[..., Any],
    cron_store: CronStore | None = None,
) -> None:
    """Attach the Web Workbench SPA (`GET /`), static assets, and management routes to *app*."""
    index_path = _STATIC_DIR / "index.html"
    auth_dep = [Depends(verify_auth)]

    def _get_cron_store() -> CronStore:
        paths = router.runtime.paths
        return cron_store or CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def web_index() -> HTMLResponse:
        if not index_path.is_file():
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Web UI asset not found.",
            )
        return HTMLResponse(
            content=index_path.read_text(encoding="utf-8"),
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/static/{asset_name}", include_in_schema=False)
    async def web_static_asset(asset_name: str) -> FileResponse:
        if "/" in asset_name or "\\" in asset_name or asset_name in (".", ".."):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found.")
        asset_path = (_STATIC_DIR / asset_name).resolve()
        if not asset_path.is_relative_to(_STATIC_DIR.resolve()) or not asset_path.is_file():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Asset not found.")
        media_type = _STATIC_MIME.get(asset_path.suffix.lower(), "application/octet-stream")
        return FileResponse(
            asset_path,
            media_type=media_type,
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/v1/status", dependencies=auth_dep)
    async def inspector_status() -> dict[str, Any]:
        cfg = router.runtime.config
        usage = archive.get_usage_totals()
        skills = _collect_skills(router.runtime.paths.skills_dir)
        jobs = _get_cron_store().list_jobs()
        return {
            "model": cfg.model.primary,
            "fallbacks": list(cfg.model.fallbacks),
            "base_url": cfg.model.base_url,
            "approval_mode": router.runtime.bundle.approval_policy.approval_mode,
            "enabled_toolsets": list(cfg.toolsets.enabled),
            "webhook_enabled": router.webhook_runtime is not None,
            "workspace": str(router.runtime.workspace_dir),
            "memory_enabled": cfg.memory.enabled,
            "skills_count": len(skills),
            "cron_count": len(jobs),
            "usage": asdict(usage),
        }

    @app.get("/v1/memory", dependencies=auth_dep)
    async def inspector_memory() -> dict[str, Any]:
        return _memory_payload(router)

    @app.post("/v1/memory", dependencies=auth_dep)
    async def add_memory_entry(req: MemoryAddRequest) -> dict[str, Any]:
        store = router.runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.add(req.target, req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to add memory entry.",
            )
        return {"message": res.message, **_memory_payload(router)}

    @app.put("/v1/memory", dependencies=auth_dep)
    async def replace_memory_entry(req: MemoryReplaceRequest) -> dict[str, Any]:
        store = router.runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.replace(req.target, req.old_text, req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to replace memory entry.",
            )
        return {"message": res.message, **_memory_payload(router)}

    @app.delete("/v1/memory", dependencies=auth_dep)
    async def delete_memory_entry(req: MemoryDeleteRequest) -> dict[str, Any]:
        store = router.runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.remove(req.target, req.old_text)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to remove memory entry.",
            )
        return {"message": res.message, **_memory_payload(router)}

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

    @app.post("/v1/skills", dependencies=auth_dep)
    async def create_skill(req: SkillCreateRequest) -> dict[str, Any]:
        manager = router.runtime.bundle.skill_manager
        res = manager.create(req.name.strip(), req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to create skill.",
            )
        return {"name": res.name, "message": res.message, "source": "user"}

    @app.put("/v1/skills/{name}", dependencies=auth_dep)
    async def update_skill(name: str, req: SkillEditRequest) -> dict[str, Any]:
        manager = router.runtime.bundle.skill_manager
        user_exists = manager.read_skill(name) is not None
        res = manager.edit(name, req.content) if user_exists else manager.create(name, req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to update skill.",
            )
        return {"name": res.name, "message": res.message, "source": "user"}

    @app.delete("/v1/skills/{name}", dependencies=auth_dep)
    async def delete_skill(name: str) -> dict[str, Any]:
        manager = router.runtime.bundle.skill_manager
        if manager.read_skill(name) is None:
            if _DEFAULT_SKILLS_DIR.is_dir() and SkillManager(_DEFAULT_SKILLS_DIR).read_skill(name):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Built-in skill '{name}' cannot be deleted.",
                )
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Skill '{name}' not found.",
            )
        res = manager.delete(name)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to delete skill.",
            )
        return {"name": res.name, "message": res.message}

    @app.get("/v1/sessions/search", dependencies=auth_dep)
    async def search_sessions(
        q: str = Query(default="", max_length=500),
        limit: int = Query(default=15, ge=1, le=50),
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
        jobs = _get_cron_store().list_jobs()
        return {"jobs": [job.model_dump(mode="json") for job in jobs]}

    @app.post("/v1/cron", dependencies=auth_dep)
    async def create_cron_job(req: CronCreateRequest) -> dict[str, Any]:
        try:
            job = _get_cron_store().create_job(
                req.name,
                req.schedule,
                req.prompt,
                delivery_target=req.delivery_target,
                enabled=req.enabled,
            )
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        return {"job": job.model_dump(mode="json")}

    @app.patch("/v1/cron/{job_id}", dependencies=auth_dep)
    async def update_cron_job(job_id: str, req: CronUpdateRequest) -> dict[str, Any]:
        updates = {k: v for k, v in req.model_dump().items() if v is not None}
        try:
            updated = _get_cron_store().update_job(job_id, **updates)
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Cron job '{job_id}' not found.",
            )
        return {"job": updated.model_dump(mode="json")}

    @app.delete("/v1/cron/{job_id}", dependencies=auth_dep)
    async def delete_cron_job(job_id: str) -> dict[str, Any]:
        removed = _get_cron_store().remove_job(job_id)
        if not removed:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Cron job '{job_id}' not found.",
            )
        return {"deleted": True, "job_id": job_id}


__all__ = ["mount_web_ui"]
