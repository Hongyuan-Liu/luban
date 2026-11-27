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

from luban.config import (
    ModelConfig,
    load_config,
    load_env_secrets,
    save_config,
    set_env_secret,
)
from luban.memory import ENTRY_DELIMITER
from luban.runtime import AgentSessionRuntime
from luban.runtime.input_expander import list_workspace_paths
from luban.skills import (
    DEFAULT_SKILLS_DIR,
    SkillManager,
    discover_all_skills,
    read_skill_across_dirs,
)
from luban.storage import SessionArchive
from luban.web.providers import (
    ProviderProtocol,
    ProviderStore,
    fetch_remote_models,
    split_model_spec,
)

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_ENV_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_STATIC_MIME: dict[str, str] = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}


class MemoryAddRequest(BaseModel):
    """Payload for `POST /v1/memory`."""

    target: Literal["memory", "user"]
    content: str = Field(min_length=1)


class SecurityModeUpdateRequest(BaseModel):
    """Payload for `PUT /v1/security`."""

    approval_mode: Literal["deny_dangerous", "auto_allow"]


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


def _apply_and_persist_model(
    runtime: AgentSessionRuntime,
    model_cfg: ModelConfig,
    *,
    env_var: str | None = None,
    raw_secret: str | None = None,
) -> ModelConfig:
    """Hot-reload `runtime` with `model_cfg`, persist `.env` secret (if given) and `config.yaml`."""
    prev_env_val: str | None = None
    env_existed = False
    if raw_secret and env_var:
        env_existed = env_var in os.environ
        prev_env_val = os.environ.get(env_var)
        os.environ[env_var] = raw_secret

    try:
        applied = runtime.update_model_config(model_cfg)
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
        paths = runtime.paths
        if raw_secret and env_var:
            set_env_secret(paths, env_var, raw_secret)
        persisted = load_config(paths).model_copy(update={"model": applied})
        save_config(paths, persisted)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"模型已热生效，但写入配置文件失败：{exc}",
        ) from exc

    return applied


def _memory_payload(runtime: AgentSessionRuntime) -> dict[str, Any]:
    paths = runtime.paths
    mem_cfg = runtime.config.memory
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


def _model_payload(runtime: AgentSessionRuntime) -> dict[str, Any]:
    paths = runtime.paths
    model_cfg = runtime.config.model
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


def _providers_payload(runtime: AgentSessionRuntime, store: ProviderStore) -> dict[str, Any]:
    paths = runtime.paths
    active_model = runtime.config.model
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
            **_model_payload(runtime),
        },
    }


def mount_web_ui(
    app: FastAPI,
    runtime: AgentSessionRuntime,
    archive: SessionArchive,
    *,
    verify_auth: Callable[..., Any],
) -> None:
    """Attach the Web Workbench SPA (`GET /`), static assets, and management routes to *app*."""
    index_path = _STATIC_DIR / "index.html"
    auth_dep = [Depends(verify_auth)]

    def _get_provider_store() -> ProviderStore:
        return ProviderStore(runtime.paths.home / "providers.json")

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

    @app.put("/v1/security", dependencies=auth_dep)
    async def update_security_mode(req: SecurityModeUpdateRequest) -> dict[str, Any]:
        active_mode = runtime.set_approval_mode(req.approval_mode)
        label = "高危拦截" if active_mode == "deny_dangerous" else "全部放行"
        return {
            "approval_mode": active_mode,
            "message": f"安全策略已切换为：{label}",
        }

    @app.get("/v1/workspace/files", dependencies=auth_dep)
    async def workspace_files(
        q: str = Query(default="", max_length=200),
        limit: int = Query(default=60, ge=1, le=200),
    ) -> dict[str, Any]:
        needle = q.strip().lower()
        entries = list_workspace_paths(runtime.workspace_dir, max_entries=600)
        matched = [
            {"path": rel, "is_dir": is_dir}
            for rel, is_dir in entries
            if not needle or needle in rel.lower()
        ][:limit]
        return {
            "workspace": str(runtime.workspace_dir),
            "entries": matched,
        }

    @app.get("/v1/status", dependencies=auth_dep)
    async def inspector_status() -> dict[str, Any]:
        cfg = runtime.config
        usage = archive.get_usage_totals()
        skills = discover_all_skills(
            runtime.paths.skills_dir,
            extra_dirs=cfg.skills.extra_dirs,
            disabled=cfg.skills.disabled,
        )
        return {
            "model": cfg.model.primary,
            "fallbacks": list(cfg.model.fallbacks),
            "base_url": cfg.model.base_url,
            "approval_mode": runtime.bundle.approval_policy.approval_mode,
            "enabled_toolsets": list(cfg.toolsets.enabled),
            "workspace": str(runtime.workspace_dir),
            "memory_enabled": cfg.memory.enabled,
            "skills_count": len(skills),
            "usage": asdict(usage),
        }

    @app.get("/v1/model", dependencies=auth_dep)
    async def get_model_config() -> dict[str, Any]:
        return _model_payload(runtime)

    @app.put("/v1/model", dependencies=auth_dep)
    async def update_model_config(req: ModelUpdateRequest) -> dict[str, Any]:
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

        new_model_cfg = ModelConfig(
            primary=req.primary.strip(),
            fallbacks=[fb.strip() for fb in req.fallbacks if fb.strip()],
            base_url=req.base_url.strip() if req.base_url else None,
            api_key_env=env_var,
            temperature=req.temperature,
            max_tokens=req.max_tokens,
            reasoning_effort=req.reasoning_effort.strip() if req.reasoning_effort else None,
        )
        applied = _apply_and_persist_model(
            runtime,
            new_model_cfg,
            env_var=env_var,
            raw_secret=raw_secret,
        )
        return {"message": f"模型配置已保存并热切换为 {applied.primary}", **_model_payload(runtime)}

    @app.get("/v1/providers", dependencies=auth_dep)
    async def list_providers_api() -> dict[str, Any]:
        return _providers_payload(runtime, _get_provider_store())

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
                set_env_secret(runtime.paths, entry.api_key_env, req.api_key.strip())
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        return {"provider_id": entry.id, **_providers_payload(runtime, store)}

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
                active_model=runtime.config.model,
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
                set_env_secret(runtime.paths, updated.api_key_env, req.api_key.strip())
            except ValueError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
                ) from exc
        return {"message": f"已保存服务商 {updated.name}", **_providers_payload(runtime, store)}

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
        return {"deleted": True, **_providers_payload(runtime, store)}

    @app.post("/v1/providers/{provider_id}/fetch-models", dependencies=auth_dep)
    async def fetch_provider_models_api(
        provider_id: str,
        req: ProviderFetchModelsRequest | None = None,
    ) -> dict[str, Any]:
        store = _get_provider_store()
        entry = store.get_provider(provider_id, runtime.config.model)
        if entry is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Provider '{provider_id}' not found.",
            )
        env_secrets = load_env_secrets(runtime.paths)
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
        entry = store.get_provider(provider_id, runtime.config.model)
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
        _apply_and_persist_model(runtime, new_model_cfg)
        if model_id not in entry.models:
            store.update_provider(
                provider_id,
                models=[*entry.models, model_id],
                active_model=runtime.config.model,
            )
        return {
            "message": f"已切换到 {entry.name} / {model_id}",
            **_providers_payload(runtime, store),
        }

    @app.get("/v1/memory", dependencies=auth_dep)
    async def inspector_memory() -> dict[str, Any]:
        return _memory_payload(runtime)

    @app.post("/v1/memory", dependencies=auth_dep)
    async def add_memory_entry(req: MemoryAddRequest) -> dict[str, Any]:
        store = runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.add(req.target, req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to add memory entry.",
            )
        return {"message": res.message, **_memory_payload(runtime)}

    @app.put("/v1/memory", dependencies=auth_dep)
    async def replace_memory_entry(req: MemoryReplaceRequest) -> dict[str, Any]:
        store = runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.replace(req.target, req.old_text, req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to replace memory entry.",
            )
        return {"message": res.message, **_memory_payload(runtime)}

    @app.delete("/v1/memory", dependencies=auth_dep)
    async def delete_memory_entry(req: MemoryDeleteRequest) -> dict[str, Any]:
        store = runtime.bundle.memory_store
        store.reset_turn_failures()
        res = store.remove(req.target, req.old_text)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to remove memory entry.",
            )
        return {"message": res.message, **_memory_payload(runtime)}

    @app.get("/v1/skills", dependencies=auth_dep)
    async def inspector_skills() -> dict[str, Any]:
        skills = discover_all_skills(
            runtime.paths.skills_dir,
            extra_dirs=runtime.config.skills.extra_dirs,
            disabled=runtime.config.skills.disabled,
        )
        return {"skills": skills}

    @app.get("/v1/skills/{name}", dependencies=auth_dep)
    async def inspector_skill_detail(name: str) -> dict[str, Any]:
        found = read_skill_across_dirs(
            name,
            runtime.paths.skills_dir,
            extra_dirs=runtime.config.skills.extra_dirs,
        )
        if found is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Skill '{name}' not found.",
            )
        source, content = found
        return {"name": name, "source": source, "content": content}

    @app.post("/v1/skills", dependencies=auth_dep)
    async def create_skill(req: SkillCreateRequest) -> dict[str, Any]:
        manager = runtime.bundle.skill_manager
        res = manager.create(req.name.strip(), req.content)
        if not res.success:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=res.error or "Failed to create skill.",
            )
        return {"name": res.name, "message": res.message, "source": "user"}

    @app.put("/v1/skills/{name}", dependencies=auth_dep)
    async def update_skill(name: str, req: SkillEditRequest) -> dict[str, Any]:
        manager = runtime.bundle.skill_manager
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
        manager = runtime.bundle.skill_manager
        if manager.read_skill(name) is None:
            if DEFAULT_SKILLS_DIR.is_dir() and SkillManager(DEFAULT_SKILLS_DIR).read_skill(name):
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
            sessions = archive.browse_sessions(limit=limit, include_cron=False)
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


__all__ = ["mount_web_ui"]
