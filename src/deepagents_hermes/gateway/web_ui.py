"""Zero-build Web Workbench UI and inspection/management API for the Gateway."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, status
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from deepagents_hermes.config import (
    ModelConfig,
    load_config,
    load_env_secrets,
    save_config,
    set_env_secret,
)
from deepagents_hermes.cron import CronStore
from deepagents_hermes.gateway.providers import (
    ProviderProtocol,
    ProviderStore,
    fetch_remote_models,
    split_model_spec,
)
from deepagents_hermes.gateway.router import SessionRouter
from deepagents_hermes.memory import ENTRY_DELIMITER
from deepagents_hermes.skills import SkillManager
from deepagents_hermes.storage import SessionArchive

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills" / "defaults"
_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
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


class ModelUpdateRequest(BaseModel):
    """Payload for `PUT /v1/model` (write-only `api_key_value` saved to `.env`)."""

    primary: str = Field(min_length=1)
    fallbacks: list[str] = Field(default_factory=list)
    base_url: str | None = None
    api_key_env: str | None = None
    api_key_value: str | None = None
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    reasoning_effort: str | None = None


class ProviderCreateRequest(BaseModel):
    """Payload for `POST /v1/providers`."""

    name: str = Field(min_length=1)
    protocol: ProviderProtocol = "openai"
    base_url: str = ""
    api_key: str | None = None
    models: list[str] = Field(default_factory=list)


class ProviderUpdateRequest(BaseModel):
    """Payload for `PUT /v1/providers/{provider_id}`."""

    name: str | None = None
    protocol: ProviderProtocol | None = None
    base_url: str | None = None
    api_key: str | None = None
    models: list[str] | None = None


class ProviderFetchModelsRequest(BaseModel):
    """Optional override credentials for testing/fetching models before saving."""

    base_url: str | None = None
    api_key: str | None = None
    protocol: ProviderProtocol | None = None


class ProviderActivateRequest(BaseModel):
    """Payload for `POST /v1/providers/{provider_id}/activate`."""

    model_id: str = Field(min_length=1)
    fallbacks: list[str] = Field(default_factory=list)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    reasoning_effort: str | None = None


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


def _model_payload(router: SessionRouter) -> dict[str, Any]:
    paths = router.runtime.paths
    model_cfg = router.runtime.config.model
    env_secrets = load_env_secrets(paths)
    env_var = model_cfg.api_key_env
    key_configured = bool(env_var and (os.environ.get(env_var) or env_secrets.get(env_var)))
    return {
        "primary": model_cfg.primary,
        "fallbacks": list(model_cfg.fallbacks),
        "base_url": model_cfg.base_url,
        "api_key_env": env_var,
        "temperature": model_cfg.temperature,
        "max_tokens": model_cfg.max_tokens,
        "reasoning_effort": model_cfg.reasoning_effort,
        "api_key_configured": key_configured,
        "env_key_names": sorted(env_secrets.keys()),
    }


def _providers_payload(router: SessionRouter, store: ProviderStore) -> dict[str, Any]:
    paths = router.runtime.paths
    active_model = router.runtime.config.model
    env_secrets = load_env_secrets(paths)
    entries = store.list_providers(active_model)
    matched = store.match_provider(entries, active_model)
    active_provider_id = matched.id if matched is not None else None
    _, active_model_id = split_model_spec(active_model.primary)

    items: list[dict[str, Any]] = []
    for entry in entries:
        key_configured = bool(
            os.environ.get(entry.api_key_env) or env_secrets.get(entry.api_key_env)
        )
        items.append(
            {
                **entry.model_dump(mode="json"),
                "api_key_configured": key_configured,
                "is_active": entry.id == active_provider_id,
            }
        )
    return {
        "providers": items,
        "active": {
            "provider_id": active_provider_id,
            "model_id": active_model_id,
            **_model_payload(router),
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

    def _get_provider_store() -> ProviderStore:
        return ProviderStore(router.runtime.paths.home / "providers.json")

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

    @app.get("/v1/model", dependencies=auth_dep)
    async def get_model_config() -> dict[str, Any]:
        return _model_payload(router)

    @app.put("/v1/model", dependencies=auth_dep)
    async def update_model_config(req: ModelUpdateRequest) -> dict[str, Any]:
        paths = router.runtime.paths
        env_var = req.api_key_env.strip() if req.api_key_env else None
        raw_secret = req.api_key_value.strip() if req.api_key_value else None
        if env_var and not _ENV_KEY_RE.match(env_var):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="API Key 环境变量名格式无效（仅支持大写字母、数字和下划线，且以字母开头）。",
            )
        if raw_secret and not env_var:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="请先填写 API Key 环境变量名（例如 MIMO_API_KEY 或 OPENAI_API_KEY）。",
            )
        if raw_secret and ("\n" in raw_secret or "\r" in raw_secret):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="API Key 不能包含换行符。",
            )

        prev_env_val: str | None = None
        env_existed = False
        if raw_secret and env_var:
            env_existed = env_var in os.environ
            prev_env_val = os.environ.get(env_var)
            os.environ[env_var] = raw_secret

        new_model_cfg = ModelConfig(
            primary=req.primary.strip(),
            fallbacks=[fb.strip() for fb in req.fallbacks if fb.strip()],
            base_url=req.base_url.strip() if req.base_url else None,
            api_key_env=env_var,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            reasoning_effort=req.reasoning_effort.strip() if req.reasoning_effort else None,
        )
        try:
            applied = router.runtime.update_model_config(new_model_cfg)
            if router.webhook_runtime is not None:
                router.webhook_runtime.update_model_config(applied)
        except Exception as exc:
            if raw_secret and env_var:
                if env_existed and prev_env_val is not None:
                    os.environ[env_var] = prev_env_val
                else:
                    os.environ.pop(env_var, None)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"模型热切换失败：{exc}",
            ) from exc

        try:
            if raw_secret and env_var:
                set_env_secret(paths, env_var, raw_secret)
            persisted = load_config(paths).model_copy(update={"model": applied})
            save_config(paths, persisted)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"模型已热生效，但写入配置文件失败：{exc}",
            ) from exc

        return {"message": f"模型配置已保存并热切换为 {applied.primary}", **_model_payload(router)}

    @app.get("/v1/providers", dependencies=auth_dep)
    async def list_providers_api() -> dict[str, Any]:
        return _providers_payload(router, _get_provider_store())

    @app.post("/v1/providers", dependencies=auth_dep)
    async def create_provider_api(req: ProviderCreateRequest) -> dict[str, Any]:
        store = _get_provider_store()
        try:
            entry = store.create_provider(
                name=req.name,
                protocol=req.protocol,
                base_url=req.base_url,
                models=req.models,
            )
            if req.api_key and req.api_key.strip():
                set_env_secret(router.runtime.paths, entry.api_key_env, req.api_key.strip())
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        return {"provider_id": entry.id, **_providers_payload(router, store)}

    @app.put("/v1/providers/{provider_id}", dependencies=auth_dep)
    async def update_provider_api(provider_id: str, req: ProviderUpdateRequest) -> dict[str, Any]:
        store = _get_provider_store()
        try:
            updated = store.update_provider(
                provider_id,
                name=req.name,
                protocol=req.protocol,
                base_url=req.base_url,
                models=req.models,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        if req.api_key and req.api_key.strip():
            try:
                set_env_secret(router.runtime.paths, updated.api_key_env, req.api_key.strip())
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
        return {"message": f"已保存服务商 {updated.name}", **_providers_payload(router, store)}

    @app.delete("/v1/providers/{provider_id}", dependencies=auth_dep)
    async def delete_provider_api(provider_id: str) -> dict[str, Any]:
        store = _get_provider_store()
        try:
            removed = store.delete_provider(provider_id)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        if not removed:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        return {"deleted": True, **_providers_payload(router, store)}

    @app.post("/v1/providers/{provider_id}/fetch-models", dependencies=auth_dep)
    async def fetch_provider_models_api(
        provider_id: str,
        req: ProviderFetchModelsRequest | None = None,
    ) -> dict[str, Any]:
        store = _get_provider_store()
        entry = store.get_provider(provider_id, router.runtime.config.model)
        if entry is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        env_secrets = load_env_secrets(router.runtime.paths)
        api_key = (
            (req.api_key.strip() if req and req.api_key else None)
            or os.environ.get(entry.api_key_env)
            or env_secrets.get(entry.api_key_env)
        )
        base_url = req.base_url.strip() if req and req.base_url is not None else entry.base_url
        protocol = req.protocol if req and req.protocol is not None else entry.protocol
        try:
            models, latency_ms = await fetch_remote_models(
                protocol=protocol,
                base_url=base_url,
                api_key=api_key,
            )
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"拉取模型列表失败：{exc}",
            ) from exc
        return {"models": models, "latency_ms": latency_ms, "count": len(models)}

    @app.post("/v1/providers/{provider_id}/activate", dependencies=auth_dep)
    async def activate_provider_model_api(
        provider_id: str,
        req: ProviderActivateRequest,
    ) -> dict[str, Any]:
        store = _get_provider_store()
        entry = store.get_provider(provider_id, router.runtime.config.model)
        if entry is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        model_id = req.model_id.strip()
        if not model_id:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="模型 ID 不能为空。"
            )
        primary = f"{entry.protocol}:{model_id}"
        new_model_cfg = ModelConfig(
            primary=primary,
            fallbacks=[fb.strip() for fb in req.fallbacks if fb.strip()],
            base_url=entry.base_url.strip() or None,
            api_key_env=entry.api_key_env,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            reasoning_effort=req.reasoning_effort.strip() if req.reasoning_effort else None,
        )
        try:
            applied = router.runtime.update_model_config(new_model_cfg)
            if router.webhook_runtime is not None:
                router.webhook_runtime.update_model_config(applied)
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"模型热切换失败：{exc}",
            ) from exc

        if model_id not in entry.models:
            store.update_provider(provider_id, models=[*entry.models, model_id])
        paths = router.runtime.paths
        persisted = load_config(paths).model_copy(update={"model": applied})
        save_config(paths, persisted)
        return {
            "message": f"已切换到 {entry.name} / {model_id}",
            **_providers_payload(router, store),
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
