"""`luban web` 本地工作台的 FastAPI + Uvicorn HTTP 服务端模块。

背景与核心设计：
    浏览器端需要一个轻量的本地 HTTP 服务来驱动 `AgentSessionRuntime` 执行对话轮次、通过
    Server-Sent Events（SSE）实时流式推送文本增量与工具调用事件，并支持对历史线程进行
    列表展示、重命名、归档、删除与运行指标查询。

    本模块的核心组成包括：
    1. `WebSessionManager`：维护 `chat_id` 到 `thread_id` 的持久化映射，并为每个 `chat_id`
       维护一把异步串行锁（`/stop` 命令特意绕过锁以立即打断运行中的轮次）；
    2. `_build_chat_prompt` 与 `_serialize_event`：负责展开请求附带的工作区路径引用与上传文件，
       并将运行时事件转换为标准 SSE 事件名与数据字典；
    3. `create_web_app` 与 `serve_web_workbench`：装配可选 Bearer Token 鉴权、核心对话/线程接口
       以及 `mount_web_ui` 挂载的管理页面路由，并通过 Uvicorn 启动与优雅关闭本地服务。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.responses import StreamingResponse
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field

from luban.config import LubanConfig, LubanPaths
from luban.runtime import (
    AgentSessionRuntime,
    RuntimeEvent,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from luban.runtime.input_expander import expand_at_references
from luban.storage import SessionArchive, open_checkpointer
from luban.tools import MCPLoader, open_mcp_tools
from luban.utils import atomic_write_text
from luban.web.web_ui import mount_web_ui

logger = logging.getLogger(__name__)


class AttachedFilePayload(BaseModel):
    """浏览器在对话轮次中上传的单个文本或代码附件模型。

    Attributes:
        name: 上传文件的文件名，长度限制为 1 到 256 个字符。
        content: 上传文件的文本内容，默认为空字符串，单文件上限 100,000 个字符。
    """

    name: str = Field(min_length=1, max_length=256)
    content: str = Field(default="", max_length=100_000)


class ChatRequest(BaseModel):
    """`POST /v1/chat` 对话接口的 JSON 请求体模型。

    Attributes:
        chat_id: 前端会话标识，默认 `"web-default"`，由 `WebSessionManager` 映射到 `thread_id`。
        text: 用户输入的提问或斜杠命令文本，不能为空。
        stream: 是否以 SSE（`text/event-stream`）流式返回事件，默认 `False`。
        context_paths: 随本轮消息显式附加的工作区相对路径列表，最多 20 项。
        attached_files: 随本轮消息上传的文本附件列表，最多 10 个文件。
        workspace_dir: 可选的目标工作区目录路径；传入且与当前不同时会在对话前切换工作区。
    """

    chat_id: str = Field(default="web-default", min_length=1, max_length=256)
    text: str = Field(min_length=1)
    stream: bool = False
    context_paths: list[str] = Field(default_factory=list, max_length=20)
    attached_files: list[AttachedFilePayload] = Field(default_factory=list, max_length=10)
    workspace_dir: str | None = None


class ThreadUpdateRequest(BaseModel):
    """`PATCH /v1/threads/{thread_id}` 线程更新接口的 JSON 请求体模型。

    Attributes:
        title: 要更新的线程标题；为 `None` 时表示不修改标题，最大长度 200。
        archived: 要更新的归档状态；为 `None` 时表示不修改归档状态。
    """

    title: str | None = Field(default=None, max_length=200)
    archived: bool | None = None


class WebSessionManager:
    """本地 Web 工作台的 `chat_id` 到 `thread_id` 路由映射与按会话串行锁管理器。

    功能描述：
        将前端传入的 `chat_id` 稳定映射到 `AgentSessionRuntime` 使用的 `thread_id` 并持久化
        到 `gateway_routes_file`，同时按 `chat_id` 维护 `asyncio.Lock` 防止同一会话并发重入；
        对 `/stop` 取消指令特殊放行，不等待正在执行轮次的锁即可立即触发中断。

    Attributes:
        runtime: 底层 `AgentSessionRuntime` 实例，用于执行斜杠命令与对话轮次。
        _routes_file: 持久化 `chat_id -> thread_id` 映射的 JSON 文件路径。
        _routes: 内存中的 `chat_id -> thread_id` 映射字典。
        _locks: 按 `chat_id` 索引的 `asyncio.Lock` 字典，确保同一会话串行执行。
    """

    def __init__(self, runtime: AgentSessionRuntime, routes_file: Path) -> None:
        """初始化 Web 会话管理器并从磁盘加载既有路由映射。

        Args:
            runtime: 用于处理斜杠命令与对话轮次的运行时实例。
            routes_file: 保存 `chat_id -> thread_id` 映射关系的 JSON 文件路径。
        """
        self.runtime = runtime
        self._routes_file = routes_file
        self._routes: dict[str, str] = self._load_routes()
        self._locks: dict[str, asyncio.Lock] = {}

    def _load_routes(self) -> dict[str, str]:
        """从 `self._routes_file` 加载 `chat_id -> thread_id` 映射字典。

        Returns:
            dict[str, str]: 仅保留键值均为字符串的映射字典；文件不存在或解析失败时返回空字典。
        """
        if not self._routes_file.is_file():
            return {}
        try:
            raw = json.loads(self._routes_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        return {str(k): str(v) for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}

    def _save_routes(self) -> None:
        """将当前 `self._routes` 映射字典以原子方式写入 `self._routes_file`。"""
        atomic_write_text(
            self._routes_file,
            json.dumps(self._routes, indent=2, sort_keys=True),
            prefix=".routes-",
        )

    def resolve_thread_id(self, chat_id: str) -> str:
        """解析 `chat_id` 对应的 `thread_id`，若尚无映射则按规则分配并持久化。

        功能描述：
            优先返回 `self._routes` 中已有记录；首次遇到某个 `chat_id` 时，如果它本身以
            `"web-"` / `"thread-"` 开头或已在 `session_archive` 中存在历史记录，则直接复用
            该 ID，否则生成新的 `web-<12位hex>` 线程 ID 并写入路由文件。

        Args:
            chat_id: 前端传入的会话标识。

        Returns:
            str: 对应的运行时 `thread_id`。
        """
        tid = self._routes.get(chat_id)
        if tid is None:
            if chat_id.startswith(("web-", "thread-")) or (
                self.runtime.session_archive.get_thread_transcript(chat_id) is not None
            ):
                tid = chat_id
            else:
                tid = f"web-{uuid.uuid4().hex[:12]}"
            self._routes[chat_id] = tid
            self._save_routes()
        return tid

    def set_thread_id(self, chat_id: str, thread_id: str) -> None:
        """显式更新 `chat_id` 指向的 `thread_id` 并持久化到路由文件。

        Args:
            chat_id: 前端会话标识。
            thread_id: 新的目标 `thread_id`（例如 `/new` 或 `/resume` 命令切换后的线程 ID）。
        """
        self._routes[chat_id] = thread_id
        self._save_routes()

    def remove_routes_for_thread(self, thread_id: str) -> None:
        """清除所有键或值等于 `thread_id` 的路由记录，并在发生变更时保存文件。

        Args:
            thread_id: 已被删除的目标线程 ID。
        """
        removed = [k for k, v in self._routes.items() if k == thread_id or v == thread_id]
        if removed:
            for k in removed:
                self._routes.pop(k, None)
            self._save_routes()

    def _lock_for(self, chat_id: str) -> asyncio.Lock:
        """获取或延迟创建指定 `chat_id` 对应的异步串行锁。

        Args:
            chat_id: 前端会话标识。

        Returns:
            asyncio.Lock: 该会话专属的异步锁实例。
        """
        lock = self._locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[chat_id] = lock
        return lock

    async def handle_chat(
        self,
        chat_id: str,
        text: str,
        *,
        on_event: Any | None = None,
    ) -> tuple[str, str]:
        """为指定 `chat_id` 执行斜杠命令或一轮 Agent 对话，并返回 `(thread_id, reply_text)`。

        功能描述：
            1. 若输入为 `/stop`（不区分大小写），直接不加锁调用 `runtime.handle_slash_command`，
               保证正在运行的长轮次可以被立即打断；
            2. 其他请求先获取该 `chat_id` 的异步锁串行执行；以 `/` 开头的输入先交由斜杠命令
               处理器解析，若返回了 `new_thread_id` 则更新路由映射，若 `forwarded_prompt` 为
               `None` 则直接返回命令输出，否则把改写后的提示词和 `pinned_skills` 交给
               `runtime.run_turn` 继续执行。

        Args:
            chat_id: 前端会话标识。
            text: 待处理的输入文本（已展开附件或原始斜杠命令）。
            on_event: 可选的运行时事件回调，流式模式下用于接收增量文本与工具事件。

        Returns:
            tuple[str, str]: 实际执行的 `(thread_id, reply_text)` 二元组。
        """
        stripped = text.strip()
        thread_id = self.resolve_thread_id(chat_id)

        if stripped.lower() == "/stop":
            res = await self.runtime.handle_slash_command(thread_id, stripped)
            return thread_id, res.output

        async with self._lock_for(chat_id):
            thread_id = self.resolve_thread_id(chat_id)
            prompt_to_run: str | None = stripped
            pinned_skills: list[str] | None = None

            if stripped.startswith("/"):
                cmd_res = await self.runtime.handle_slash_command(thread_id, stripped)
                if cmd_res.handled:
                    if cmd_res.new_thread_id is not None:
                        self.set_thread_id(chat_id, cmd_res.new_thread_id)
                        thread_id = cmd_res.new_thread_id
                    if cmd_res.pinned_skills:
                        pinned_skills = list(cmd_res.pinned_skills)
                    if cmd_res.forwarded_prompt is None:
                        return thread_id, cmd_res.output
                    prompt_to_run = cmd_res.forwarded_prompt

            completed = await self.runtime.run_turn(
                thread_id,
                prompt_to_run or "",
                on_event=on_event,
                pinned_skills=pinned_skills,
            )
            return thread_id, completed.final_text


def _build_chat_prompt(req: ChatRequest, workspace_dir: Path) -> str:
    """将对话请求中的 `context_paths`、行内 `@` 引用与 `attached_files` 组装为完整提示词。

    功能描述：
        - 斜杠命令（去除首尾空白后以 `/` 开头）原样返回，不做路径展开或附件拼接；
        - 普通消息先把 `req.context_paths` 拼成 `@path` 前缀并调用 `expand_at_references`，
          在 `workspace_dir` 边界内安全展开显式路径与正文中的行内 `@` 引用；
        - 若包含 `req.attached_files`，逐个用 `<uploaded_file>` 标签包装并追加到
          `<uploaded_attachments>` 区块中，单个文件最多保留 12,000 字符、所有附件总预算为
          36,000 字符（按包装后的区块长度累计），超长时自动截断并注明截断字符数。

    Args:
        req: 本轮对话的 `ChatRequest` 请求对象。
        workspace_dir: 用于解析相对路径引用的当前工作区根目录。

    Returns:
        str: 组装完成、可直接交给 `WebSessionManager.handle_chat` 执行的提示词字符串。
    """
    text = req.text
    if text.strip().startswith("/"):
        return text

    ref_tokens = [f"@{p.strip()}" for p in req.context_paths if p and p.strip()]
    synthetic = f"{' '.join(ref_tokens)}\n{text}" if ref_tokens else text
    expanded, _ = expand_at_references(synthetic, workspace_dir)
    if ref_tokens and expanded.startswith(" ".join(ref_tokens) + "\n"):
        expanded = expanded[len(" ".join(ref_tokens)) + 1 :]

    if req.attached_files:
        blocks: list[str] = []
        used = 0
        for item in req.attached_files:
            remaining = 36_000 - used
            if remaining <= 0:
                break
            body = item.content[: min(12_000, remaining)]
            if len(item.content) > len(body):
                body += f"\n... [truncated {len(item.content) - len(body)} chars] ..."
            block = f'<uploaded_file name="{item.name}">\n{body}\n</uploaded_file>'
            blocks.append(block)
            used += len(block)
        if blocks:
            expanded = (
                f"{expanded}\n\n<uploaded_attachments>\n"
                + "\n\n".join(blocks)
                + "\n</uploaded_attachments>"
            )
    return expanded


def _serialize_event(event: RuntimeEvent) -> tuple[str, dict[str, Any]]:
    """将 `AgentSessionRuntime` 发出的事件对象转换为 `(sse_event_name, data_dict)`。

    Args:
        event: 运行时回调发出的 `RuntimeEvent` 实例（如 `TextDelta`、`ToolCallStart`、
            `ToolCallResult`、`StatusNotice`、`TurnCompleted`、`TurnError`）。

    Returns:
        tuple[str, dict[str, Any]]: SSE 的 `event:` 名称与可序列化为 JSON 的数据字典。
    """
    if isinstance(event, TextDelta):
        return "delta", {"text": event.text}
    if isinstance(event, ToolCallStart):
        return "tool_start", {"name": event.name, "args": event.args, "call_id": event.call_id}
    if isinstance(event, ToolCallResult):
        return "tool_result", {
            "name": event.name,
            "content": event.content,
            "call_id": event.call_id,
        }
    if isinstance(event, StatusNotice):
        return "status", {"message": event.message}
    if isinstance(event, TurnCompleted):
        return "done", {
            "thread_id": event.thread_id,
            "text": event.final_text,
            "run_id": event.run_id,
            "latency_ms": event.latency_ms,
            "stop_reason": event.stop_reason,
            "tool_calls": event.tool_calls,
        }
    if isinstance(event, TurnError):
        return "error", {"error": event.error}
    return "status", {"message": str(event)}


def _serialize_thread(session: Any, *, message_count: int | None = None) -> dict[str, Any]:
    """将 `ArchivedSession` 对象序列化为 `/v1/threads` 系列接口统一使用的字典结构。

    Args:
        session: 来自 `SessionArchive` 的会话元数据对象。
        message_count: 可选的显式消息条数；传入时优先使用该值覆盖 `session.message_count`。

    Returns:
        dict[str, Any]: 包含 `thread_id`、`session_id`、`source`、`model`、`title`、
        `started_at`、`message_count`、`archived` 与 `workspace_dir` 字段的字典。
    """
    return {
        "thread_id": session.thread_id,
        "session_id": session.session_id,
        "source": session.source,
        "model": session.model,
        "title": session.title,
        "started_at": session.started_at,
        "message_count": session.message_count if message_count is None else message_count,
        "archived": session.end_reason == "archived",
        "workspace_dir": getattr(session, "workspace_dir", "") or "",
    }


def create_web_app(
    runtime: AgentSessionRuntime,
    archive: SessionArchive,
    *,
    bearer_token: str | None = None,
) -> FastAPI:
    """创建并装配本地 Web 工作台的 FastAPI 应用实例。

    功能描述：
        注册健康检查、同步/SSE 流式对话（`/v1/chat`）、历史会话列表（`/v1/sessions`）、
        线程增删改查与运行记录（`/v1/threads`）等核心路由，并调用 `mount_web_ui` 挂载
        单页前端及设置/记忆/技能/服务商/MCP/工作区管理接口。当 `bearer_token` 非空时，
        除 `/health` 与静态前端资源外的全部 API 均要求携带匹配的 `Authorization: Bearer ...`。

    Args:
        runtime: 已初始化的 `AgentSessionRuntime` 实例。
        archive: 用于查询与维护历史会话及运行记录的 `SessionArchive` 实例。
        bearer_token: 可选的接口鉴权令牌；为 `None` 或空字符串时不启用鉴权。

    Returns:
        FastAPI: 可直接交给 Uvicorn 或测试客户端运行的 FastAPI 应用对象。
    """
    app = FastAPI(title="Luban Workbench", version="0.1.0")
    sessions = WebSessionManager(runtime, runtime.paths.gateway_routes_file)
    expected_token = bearer_token

    async def _verify_auth(authorization: str | None = Header(default=None)) -> None:
        """校验请求头中的 `Authorization: Bearer <token>`（未配置令牌时直接放行）。

        Args:
            authorization: HTTP 请求的 `Authorization` 头内容。

        Raises:
            HTTPException: 配置了 `expected_token` 但请求缺少有效令牌或比对失败时返回 401。
        """
        if not expected_token:
            return
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Missing or invalid Bearer token.",
            )
        provided = authorization.removeprefix("Bearer ").strip()
        if not secrets.compare_digest(provided, expected_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Bearer token.",
            )

    @app.get("/health")
    async def health() -> dict[str, str]:
        """健康检查接口，用于探活确认本地服务已就绪。

        Returns:
            dict[str, str]: 固定返回 `{"status": "ok"}`。
        """
        return {"status": "ok"}

    @app.post("/v1/chat", dependencies=[Depends(_verify_auth)])
    async def chat_endpoint(req: ChatRequest) -> Any:
        """处理前端对话请求，支持一次性 JSON 返回与 SSE 实时流式推送两种模式。

        功能描述：
            1. 若请求携带 `workspace_dir` 且与当前运行时工作区不同，先热切换工作区；
            2. 调用 `_build_chat_prompt` 展开路径引用与上传附件；
            3. `req.stream=False` 时等待整轮结束后返回 `{"thread_id", "text"}`；
               `req.stream=True` 时通过 `asyncio.Queue` 将后台 `_producer` 产出的运行时事件
               按标准 SSE 帧流式输出，确保斜杠命令也能补发 `done` 事件并在异常时推送 `error`。

        Args:
            req: 包含会话 ID、输入文本、流式开关及上下文附件的 `ChatRequest`。

        Returns:
            Any: 非流式模式返回 `dict[str, str]`；流式模式返回 `StreamingResponse`。

        Raises:
            HTTPException: 工作区切换无效时返回 400；非流式模式执行出错时返回 500。
        """
        if req.workspace_dir and req.workspace_dir.strip():
            requested_ws = str(Path(req.workspace_dir.strip()).expanduser().resolve())
            if requested_ws != str(runtime.workspace_dir.resolve()):
                try:
                    runtime.set_workspace(requested_ws)
                except ValueError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=str(exc),
                    ) from exc
        prompt_text = _build_chat_prompt(req, runtime.workspace_dir)
        if not req.stream:
            try:
                thread_id, reply = await sessions.handle_chat(req.chat_id, prompt_text)
            except Exception as exc:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=str(exc),
                ) from exc
            return {"thread_id": thread_id, "text": reply}

        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        done_emitted = False

        async def _on_event(ev: RuntimeEvent) -> None:
            """将单个运行时事件序列化后推入 SSE 异步队列，并记录是否已发送 `done` 事件。

            Args:
                ev: `AgentSessionRuntime.run_turn` 回调传入的运行时事件。
            """
            nonlocal done_emitted
            ev_name, payload = _serialize_event(ev)
            if ev_name == "done":
                done_emitted = True
            await queue.put((ev_name, payload))

        async def _producer() -> None:
            """在后台任务中驱动本轮对话执行，并将未捕获的异常转为 `error` 事件写入队列。

            功能描述：
                执行完 `sessions.handle_chat` 后，若期间未收到 `done` 事件（例如直接返回的
                斜杠命令），则补发一条包含 `thread_id` 与 `text` 的 `done` 事件；若执行过程中
                发生任何异常，捕获后作为 `error` SSE 事件转发给前端；最终必定投递 `None` 哨兵
                结束流式循环。
            """
            try:
                thread_id, reply = await sessions.handle_chat(
                    req.chat_id, prompt_text, on_event=_on_event
                )
                if not done_emitted:
                    await queue.put(("done", {"thread_id": thread_id, "text": reply}))
            except Exception as exc:  # noqa: BLE001
                await queue.put(("error", {"error": str(exc)}))
            finally:
                await queue.put(None)

        async def _sse_stream() -> AsyncIterator[str]:
            """消费事件队列并按 `event: <name>\\ndata: <json>\\n\\n` 格式逐帧产出 SSE 文本。

            功能描述：
                启动 `_producer` 后台任务后持续从 `queue` 读取事件直到收到 `None` 哨兵；
                若客户端提前断开连接，在 `finally` 块中取消尚未结束的 `_producer` 任务。

            Yields:
                str: 符合 Server-Sent Events 协议格式的单条事件文本帧。
            """
            task = asyncio.create_task(_producer())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    ev_name, payload = item
                    yield f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            finally:
                if not task.done():
                    task.cancel()

        return StreamingResponse(_sse_stream(), media_type="text/event-stream")

    @app.get("/v1/sessions", dependencies=[Depends(_verify_auth)])
    async def list_sessions(
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        """按时间倒序列出最近的非定时任务归档会话摘要。

        Args:
            limit: 返回条数上限，范围 1 到 100，默认 20。

        Returns:
            dict[str, Any]: 包含 `sessions` 摘要字典列表的响应对象。
        """
        items = archive.browse_sessions(limit=limit, include_cron=False)
        return {
            "sessions": [
                {
                    "session_id": s.session_id,
                    "thread_id": s.thread_id,
                    "source": s.source,
                    "model": s.model,
                    "title": s.title,
                    "started_at": s.started_at,
                    "message_count": s.message_count,
                }
                for s in items
            ]
        }

    @app.get("/v1/threads", dependencies=[Depends(_verify_auth)])
    async def list_threads(
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        """列出最近的非定时任务对话线程，供左侧会话栏展示。

        Args:
            limit: 返回线程数量上限，范围 1 到 200，默认 50。

        Returns:
            dict[str, Any]: 包含规范化线程字典列表的 `{"threads": [...]}`。
        """
        items = archive.list_threads(limit=limit, include_cron=False)
        return {"threads": [_serialize_thread(s) for s in items]}

    @app.patch("/v1/threads/{thread_id}", dependencies=[Depends(_verify_auth)])
    async def update_thread_endpoint(thread_id: str, req: ThreadUpdateRequest) -> dict[str, Any]:
        """局部更新指定线程的标题或归档状态。

        Args:
            thread_id: 待更新的目标线程 ID。
            req: 至少包含 `title` 或 `archived` 之一的更新请求体。

        Returns:
            dict[str, Any]: 包含更新后线程最新信息的 `{"thread": ...}`。

        Raises:
            HTTPException: 两个字段均未提供或标题为空白时返回 400；线程不存在时返回 404。
        """
        if req.title is None and req.archived is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Must provide 'title' or 'archived'.",
            )
        updated = False
        if req.title is not None:
            cleaned_title = req.title.strip()
            if not cleaned_title:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Title must not be empty.",
                )
            updated = archive.rename_thread(thread_id, cleaned_title) or updated
        if req.archived is not None:
            updated = archive.set_thread_archived(thread_id, archived=req.archived) or updated
        if not updated:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Thread '{thread_id}' not found.",
            )
        result = archive.get_thread_transcript(thread_id)
        assert result is not None
        sess, msgs = result
        return {"thread": _serialize_thread(sess, message_count=len(msgs))}

    @app.get("/v1/threads/{thread_id}", dependencies=[Depends(_verify_auth)])
    async def get_thread_detail(thread_id: str) -> dict[str, Any]:
        """获取指定线程的元数据与按时间排列的完整消息列表。

        Args:
            thread_id: 目标线程 ID。

        Returns:
            dict[str, Any]: 包含 `thread` 元数据与 `messages` 消息数组。

        Raises:
            HTTPException: 线程不存在时返回 404。
        """
        result = archive.get_thread_transcript(thread_id)
        if result is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Thread '{thread_id}' not found.",
            )
        session, messages = result
        return {
            "thread": _serialize_thread(session, message_count=len(messages)),
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "tool_name": m.tool_name,
                    "created_at": m.created_at,
                }
                for m in messages
            ],
        }

    @app.delete("/v1/threads/{thread_id}", dependencies=[Depends(_verify_auth)])
    async def delete_thread_endpoint(thread_id: str) -> dict[str, Any]:
        """删除指定线程及其归档记录，并同步清理关联的 `chat_id` 路由映射。

        Args:
            thread_id: 待删除的线程 ID。

        Returns:
            dict[str, Any]: 包含 `thread_id` 与被删除记录数 `deleted` 的字典。

        Raises:
            HTTPException: 归档库中不存在该线程时返回 404。
        """
        deleted = archive.delete_thread(thread_id)
        sessions.remove_routes_for_thread(thread_id)
        if deleted == 0:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Thread '{thread_id}' not found.",
            )
        return {"thread_id": thread_id, "deleted": deleted}

    @app.get("/v1/threads/{thread_id}/runs", dependencies=[Depends(_verify_auth)])
    async def list_thread_runs(
        thread_id: str,
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        """查询指定线程的历史轮次运行指标（耗时、Token 消耗、工具调用次数与错误信息）。

        Args:
            thread_id: 目标线程 ID。
            limit: 返回运行记录条数上限，范围 1 到 100，默认 20。

        Returns:
            dict[str, Any]: 包含 `runs` 运行记录字典列表的响应对象。
        """
        runs = archive.list_runs(thread_id=thread_id, limit=limit)
        return {
            "runs": [
                {
                    "run_id": r.run_id,
                    "thread_id": r.thread_id,
                    "session_id": r.session_id,
                    "source": r.source,
                    "model": r.model,
                    "started_at": r.started_at,
                    "ended_at": r.ended_at,
                    "latency_ms": r.latency_ms,
                    "stop_reason": r.stop_reason,
                    "input_tokens": r.input_tokens,
                    "output_tokens": r.output_tokens,
                    "cache_read_tokens": r.cache_read_tokens,
                    "tool_calls": r.tool_calls,
                    "error_message": r.error_message,
                }
                for r in runs
            ]
        }

    mount_web_ui(app, runtime, archive, verify_auth=_verify_auth)
    return app


async def serve_web_workbench(
    config: LubanConfig,
    paths: LubanPaths,
    workspace_dir: Path,
    *,
    host: str | None = None,
    port: int | None = None,
    model_override: BaseChatModel | None = None,
) -> None:
    """启动本地 `luban web` Uvicorn 服务，并在收到退出信号时清理所有底层资源。

    功能描述：
        1. 确保配置与数据目录就绪，解析监听地址、端口以及可选的 Bearer Token（优先取
           `config.gateway.bearer_token_env` 对应的环境变量，其次回退到 `LUBAN_WEB_TOKEN`）；
        2. 通过异步上下文管理器打开 SQLite checkpointer 与已启用的 MCP 工具，构造
           `SessionArchive` 和 `AgentSessionRuntime`（Web 端默认 `source="web"` 且安全策略
           覆写为 `"deny_dangerous"`）；
        3. 若尚未配置任何模型 API Key，输出告警提示用户打开页面前往设置页配置服务商；
        4. 构建 FastAPI 应用并启动 Uvicorn，退出时在 `finally` 块中可靠关闭 `runtime` 与
           `archive`。

    Args:
        config: 已加载的 `LubanConfig` 全局配置对象。
        paths: Luban 本地目录与文件路径集合。
        workspace_dir: 启动时默认的初始工作区目录。
        host: 可选的监听主机覆盖值；省略时使用 `config.gateway.host`。
        port: 可选的监听端口覆盖值；省略时使用 `config.gateway.port`。
        model_override: 可选的自定义聊天模型实例（常用于测试或外部注入）。
    """
    paths.ensure_dirs()
    bind_host = host or config.gateway.host
    bind_port = port if port is not None else config.gateway.port
    bearer_token = (
        os.environ.get(config.gateway.bearer_token_env) or os.environ.get("LUBAN_WEB_TOKEN") or None
    )

    async with (
        open_checkpointer(paths.checkpoints_db) as checkpointer,
        open_mcp_tools(config, loader_cls=MCPLoader) as mcp_tools,
    ):
        archive = SessionArchive(paths.archive_db)
        runtime = AgentSessionRuntime(
            config,
            paths,
            workspace_dir,
            checkpointer,
            model_override=model_override,
            session_archive=archive,
            source="web",
            approval_mode_override="deny_dangerous",
            extra_tools=mcp_tools,
        )
        try:
            if not runtime.is_model_configured:
                logger.warning(
                    "No model API key configured yet. Open http://%s:%s and configure a provider in Settings.",
                    bind_host,
                    bind_port,
                )
            app = create_web_app(runtime, archive, bearer_token=bearer_token)
            server = uvicorn.Server(
                uvicorn.Config(
                    app,
                    host=bind_host,
                    port=bind_port,
                    log_level="info",
                )
            )
            await server.serve()
        finally:
            runtime.close()
            archive.close()


__all__ = ["ChatRequest", "WebSessionManager", "create_web_app", "serve_web_workbench"]
