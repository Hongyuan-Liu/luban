"""Luban 本地 Web 工作台包入口，统一导出服务端、页面挂载与模型服务商管理接口。

背景与职责：
    `luban web` 在本机启动基于 FastAPI 与 Uvicorn 的轻量工作台，提供浏览器对话、历史会话
    查看，以及模型、工作区、记忆、技能和 MCP 服务的管理能力。本模块将分散在 `server`、
    `web_ui` 与 `providers` 中的核心类和函数集中导出，供 CLI 启动命令与测试代码统一引用。

核心导出：
    - 服务端与会话管理：`ChatRequest`、`WebSessionManager`、`create_web_app`、
      `serve_web_workbench`；
    - 前端页面与管理接口挂载：`mount_web_ui`；
    - 模型服务商配置（兼容转发）：`ProviderEntry`、`ProviderProtocol`、`ProviderStore`、
      `fetch_remote_models`。
"""

from luban.web.providers import (
    ProviderEntry,
    ProviderProtocol,
    ProviderStore,
    fetch_remote_models,
)
from luban.web.server import (
    ChatRequest,
    WebSessionManager,
    create_web_app,
    serve_web_workbench,
)
from luban.web.web_ui import mount_web_ui

__all__ = [
    "ChatRequest",
    "ProviderEntry",
    "ProviderProtocol",
    "ProviderStore",
    "WebSessionManager",
    "create_web_app",
    "fetch_remote_models",
    "mount_web_ui",
    "serve_web_workbench",
]
