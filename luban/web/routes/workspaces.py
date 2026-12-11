"""工作区（项目目录）增删切换与本机目录浏览路由模块。

背景与职责：
    在 Web 工作台中，用户经常需要在多个本地代码仓库之间切换，并且通过前端文件夹选择器
    浏览本机目录结构。本模块基于 `WorkspaceStore`、`browse_directory` 与 `AgentSessionRuntime`
    提供以下 HTTP 接口：
    - `GET /v1/workspaces`：列出已登记工作区及当前活跃目录；
    - `POST /v1/workspaces`：登记新工作区目录，并按需切换为当前活跃目录；
    - `PUT /v1/workspaces/active`：将指定目录登记并切换为运行时当前活跃工作区；
    - `DELETE /v1/workspaces`：仅从注册表移除指定路径（不删除磁盘文件）；
    - `GET /v1/fs/browse`：列出指定路径下的非隐藏子目录，供目录选择器使用。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel, Field

from luban.runtime import AgentSessionRuntime
from luban.web.workspaces import WorkspaceStore, browse_directory


class WorkspaceAddRequest(BaseModel):
    """`POST /v1/workspaces` 接口的请求体模型。

    Attributes:
        path: 待登记的本机项目目录路径，不能为空字符串。
        activate: 登记成功后是否立即切换为当前活跃工作区，默认 `True`。
    """

    path: str = Field(min_length=1)
    activate: bool = True


class WorkspaceActivateRequest(BaseModel):
    """`PUT /v1/workspaces/active` 接口的请求体模型。

    Attributes:
        path: 目标工作区的本机目录路径，不能为空字符串。
    """

    path: str = Field(min_length=1)


def build_workspaces_router(
    runtime: AgentSessionRuntime,
    *,
    auth_dep: Sequence[Any],
) -> APIRouter:
    """构建 `/v1/workspaces` 与 `/v1/fs/browse` 路由集合。

    Args:
        runtime: 当前会话运行时实例，用于读取或热切换 `workspace_dir`，并提供配置目录路径。
        auth_dep: 注入到整个路由器的 FastAPI 鉴权依赖列表。

    Returns:
        APIRouter: 已注册工作区管理与目录浏览接口的 FastAPI 路由器。
    """
    router = APIRouter(dependencies=list(auth_dep))
    store = WorkspaceStore(runtime.paths.home / "workspaces.json")

    @router.get("/v1/workspaces")
    async def list_workspaces() -> dict[str, Any]:
        """获取当前活跃工作区路径及所有已登记工作区列表。

        Returns:
            dict[str, Any]: 包含 `active`（当前绝对路径）和 `workspaces`（已登记工作区列表）。
        """
        active = str(runtime.workspace_dir.resolve())
        return {
            "active": active,
            "workspaces": store.list_workspaces(runtime.workspace_dir),
        }

    @router.post("/v1/workspaces")
    async def add_workspace(req: WorkspaceAddRequest) -> dict[str, Any]:
        """校验并登记一个项目目录，按 `req.activate` 决定是否立即切换为活跃工作区。

        Args:
            req: 包含目标目录 `path` 与 `activate` 标志的请求体。

        Returns:
            dict[str, Any]: 包含当前 `active` 路径、新登记的 `workspace` 信息与更新后的 `workspaces` 列表。

        Raises:
            HTTPException: 路径不存在、不是目录或切换失败时返回 400 错误。
        """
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
        """确保目标目录已登记并将其切换为当前活跃工作区。

        Args:
            req: 包含目标目录 `path` 的请求体。

        Returns:
            dict[str, Any]: 包含切换后的 `active` 路径、目标 `workspace` 信息及完整 `workspaces` 列表。

        Raises:
            HTTPException: 路径校验失败或运行时拒绝切换时返回 400 错误。
        """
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
        """从工作区注册表中移除指定路径，不删除本机磁盘上的任何文件。

        Args:
            path: 待移除的目录路径查询参数。

        Returns:
            dict[str, Any]: 包含是否成功移除（`removed`）、当前 `active` 路径与最新 `workspaces` 列表。
        """
        removed = store.remove_workspace(path)
        active = str(runtime.workspace_dir.resolve())
        return {
            "removed": removed,
            "active": active,
            "workspaces": store.list_workspaces(runtime.workspace_dir),
        }

    @router.get("/v1/fs/browse")
    async def fs_browse(path: str | None = Query(default=None)) -> dict[str, Any]:
        """浏览本机指定目录下的非隐藏子目录，供前端目录选择器使用。

        Args:
            path: 要浏览的目录路径；省略或为空时默认浏览当前用户主目录。

        Returns:
            dict[str, Any]: 包含 `current`、`parent`、`home` 路径以及子目录 `entries` 列表。

        Raises:
            HTTPException: 目录不存在、不是目录或无权限访问时返回 400 错误。
        """
        try:
            return browse_directory(path)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    return router


__all__ = ["WorkspaceActivateRequest", "WorkspaceAddRequest", "build_workspaces_router"]
