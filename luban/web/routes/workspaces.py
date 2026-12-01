"""Workspace (project directory) CRUD and local folder browser API routes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from luban.runtime import AgentSessionRuntime
from luban.web.workspaces import WorkspaceStore, browse_directory


class WorkspaceAddRequest(BaseModel):
    """Payload for `POST /v1/workspaces`."""

    path: str = Field(min_length=1)
    activate: bool = True


class WorkspaceActivateRequest(BaseModel):
    """Payload for `PUT /v1/workspaces/active`."""

    path: str = Field(min_length=1)


def build_workspaces_router(
    runtime: AgentSessionRuntime,
    *,
    auth_dep: Sequence[Any],
) -> APIRouter:
    """Create the `/v1/workspaces` and `/v1/fs/browse` FastAPI router."""
    router = APIRouter(dependencies=list(auth_dep))
    store = WorkspaceStore(runtime.paths.home / "workspaces.json")

    @router.get("/v1/workspaces")
    async def list_workspaces() -> dict[str, Any]:
        active = str(runtime.workspace_dir.resolve())
        return {
            "active": active,
            "workspaces": store.list_workspaces(runtime.workspace_dir),
        }

    @router.post("/v1/workspaces")
    async def add_workspace(req: WorkspaceAddRequest) -> dict[str, Any]:
        try:
            entry = store.add_workspace(req.path)
            if req.activate:
                runtime.set_workspace(entry["path"])
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        active = str(runtime.workspace_dir.resolve())
        return {
            "active": active,
            "workspace": entry,
            "workspaces": store.list_workspaces(runtime.workspace_dir),
        }

    @router.put("/v1/workspaces/active")
    async def activate_workspace(req: WorkspaceActivateRequest) -> dict[str, Any]:
        try:
            entry = store.add_workspace(req.path)
            runtime.set_workspace(entry["path"])
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        active = str(runtime.workspace_dir.resolve())
        return {
            "active": active,
            "workspace": entry,
            "workspaces": store.list_workspaces(runtime.workspace_dir),
        }

    @router.delete("/v1/workspaces")
    async def remove_workspace(path: str = Query(min_length=1)) -> dict[str, Any]:
        removed = store.remove_workspace(path)
        active = str(runtime.workspace_dir.resolve())
        return {
            "removed": removed,
            "active": active,
            "workspaces": store.list_workspaces(runtime.workspace_dir),
        }

    @router.get("/v1/fs/browse")
    async def fs_browse(path: str | None = Query(default=None)) -> dict[str, Any]:
        try:
            return browse_directory(path)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    return router


__all__ = ["WorkspaceActivateRequest", "WorkspaceAddRequest", "build_workspaces_router"]
