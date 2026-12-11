"""Luban Web 工作台模块化 FastAPI 路由构建器包入口。

背景与设计：
    为避免把所有 HTTP 接口都堆积在 `luban.web.web_ui` 单文件里，历史会话检索与工作区管理
    等独立子功能拆分到了 `luban.web.routes` 下的子模块中，通过返回 `APIRouter` 的工厂函数
    挂接到主 FastAPI 应用。本模块统一导出 `build_sessions_router` 与 `build_workspaces_router`。
"""

from luban.web.routes.sessions import build_sessions_router
from luban.web.routes.workspaces import build_workspaces_router

__all__ = ["build_sessions_router", "build_workspaces_router"]
