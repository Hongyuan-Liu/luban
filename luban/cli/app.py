"""顶层 `luban` 命令行入口与 `chat` / `run` / `web` 核心命令定义。

本模块组装 Click 根命令组 `cli`，将直接运行 `luban` 默认路由至交互式对话命令 `chat`，
并挂载单次非交互执行（`run`）、本地 Web 工作台（`web`）以及 `config`、`tools`、
`skills`、`sessions` 等子命令组。

核心设计：
- 启动交互式会话前，`_resolve_startup_thread_id` 统一解析 `--thread-id`、`-c/--continue`
  和 `-r/--resume` 标志，支持按完整 ID 或前缀匹配最近可恢复会话；
- `run` 模式通过 `_run_oneshot` 在单次调用内管理 SQLite 检查点、MCP 工具连接与
  `AgentSessionRuntime` 生命周期，将正文增量输出到标准输出，将工具与状态日志输出到标准错误，
  方便在脚本和管道中直接使用；
- `main` 作为控制台脚本（`luban`）和 `python -m luban` 的统一入口。
"""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Literal

import click

from luban.cli.commands import (
    CliContext,
    apply_env_secrets,
    get_cli_context,
    open_mcp_tools,
    with_model_override,
)
from luban.cli.commands.config_cmd import config_group
from luban.cli.commands.inspect_cmd import (
    sessions_group,
    skills_group,
    tools_group,
)
from luban.cli.repl import run_repl
from luban.config import load_config, resolve_paths, setup_logging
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
from luban.runtime.commands import list_resumable_sessions
from luban.storage import SessionArchive, open_checkpointer
from luban.tools import MCPLoader
from luban.web import serve_web_workbench


def _resolve_startup_thread_id(
    paths: object,
    *,
    thread_id: str | None,
    resume_target: str | None,
    continue_last: bool,
) -> str | None:
    """将启动参数中的会话选项解析为具体的 `thread_id`。

    优先级为显式 `thread_id` > `-c/--continue`（取最近一条可恢复会话）> `-r/--resume`
    （按 `thread_id` 或 `session_id` 的精确值及前缀在最近 50 条可恢复会话中匹配，
    未命中时原样透传输入值）。

    Args:
        paths: 包含 `archive_db` 属性的 `LubanPaths` 实例。
        thread_id: 通过 `--thread-id/-t` 显式指定的线程 ID。
        resume_target: 通过 `--resume/-r` 传入的线程/会话 ID 或前缀。
        continue_last: 是否启用 `-c/--continue` 恢复最近一次会话。

    Returns:
        解析得到的 `thread_id`；未指定任何恢复参数时返回 `None`（由下游创建新线程）。

    Raises:
        click.ClickException: 指定了 `continue_last=True` 但历史归档为空时抛出。
    """
    if thread_id:
        return thread_id
    if not continue_last and not resume_target:
        return None
    archive = SessionArchive(paths.archive_db)  # type: ignore[attr-defined]
    try:
        sessions = list_resumable_sessions(archive, limit=50)
    finally:
        archive.close()
    if continue_last:
        if not sessions:
            raise click.ClickException("暂无可恢复的历史会话，无法使用 -c/--continue。")
        return str(sessions[0].thread_id)
    assert resume_target is not None
    needle = resume_target.strip()
    for sess in sessions:
        if (
            sess.thread_id == needle
            or sess.session_id == needle
            or sess.thread_id.startswith(needle)
            or sess.session_id.startswith(needle)
        ):
            return str(sess.thread_id)
    return needle


@click.group(invoke_without_command=True)
@click.option(
    "--continue",
    "-c",
    "continue_last",
    is_flag=True,
    default=False,
    help="Resume the most recent conversation.",
)
@click.option(
    "--resume",
    "-r",
    default=None,
    help="Resume a specific conversation by thread ID or prefix.",
)
@click.pass_context
def cli(
    ctx: click.Context,
    continue_last: bool,
    resume: str | None,
) -> None:
    """Luban 交互式命令行与管理入口（不带子命令时默认启动 chat）。"""
    ctx.obj = CliContext(paths=resolve_paths())
    if ctx.invoked_subcommand is None:
        ctx.invoke(chat, continue_last=continue_last, resume=resume)


@cli.command("chat")
@click.option(
    "--workspace",
    "-w",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Workspace directory for file and shell tools.",
)
@click.option("--model", "-m", default=None, help="Override chat model specification.")
@click.option("--thread-id", "-t", default=None, help="Resume or start with a specific thread ID.")
@click.option(
    "--continue",
    "-c",
    "continue_last",
    is_flag=True,
    default=False,
    help="Resume the most recent conversation.",
)
@click.option(
    "--resume",
    "-r",
    default=None,
    help="Resume a specific conversation by thread ID or prefix.",
)
@click.option("--yolo", is_flag=True, default=False, help="Auto-approve dangerous commands.")
@click.pass_context
def chat(
    ctx: click.Context,
    workspace: Path | None,
    model: str | None,
    thread_id: str | None,
    continue_last: bool,
    resume: str | None,
    yolo: bool,
) -> None:
    """启动 Luban 交互式终端对话（REPL）。"""
    paths = get_cli_context(ctx).paths
    resolved_thread = _resolve_startup_thread_id(
        paths,
        thread_id=thread_id,
        resume_target=resume,
        continue_last=continue_last,
    )
    apply_env_secrets(paths)
    config = with_model_override(load_config(paths), model)
    setup_logging(paths)
    approval_override: Literal["auto_allow"] | None = "auto_allow" if yolo else None
    asyncio.run(
        run_repl(
            config,
            paths,
            workspace or Path.cwd(),
            thread_id=resolved_thread,
            approval_mode_override=approval_override,
        )
    )


async def _run_oneshot(
    ctx: click.Context,
    prompt: str,
    *,
    workspace: Path,
    model: str | None,
    thread_id: str | None,
    yolo: bool,
) -> None:
    """以非交互方式执行单轮提示词并将结果流式输出到终端。

    负责加载 `.env` 密钥、应用临时模型覆盖、打开检查点数据库与 MCP 工具连接，并构建
    `AgentSessionRuntime` 执行单次 `run_turn`。回复正文增量写入 stdout，工具启停、
    状态提示与错误信息写入 stderr。

    Args:
        ctx: 当前 Click 命令上下文。
        prompt: 本次要提交给 Agent 的用户输入文本。
        workspace: 文件与 Shell 工具生效的工作区目录。
        model: 可选的临时模型覆盖规格。
        thread_id: 可选的目标线程 ID；为 `None` 时自动生成新线程 ID。
        yolo: 为 `True` 时将高危命令审批策略临时覆盖为 `auto_allow`。
    """
    paths = get_cli_context(ctx).paths
    apply_env_secrets(paths)
    config = with_model_override(load_config(paths), model)
    setup_logging(paths)
    paths.ensure_dirs()

    approval_override: Literal["auto_allow"] | None = "auto_allow" if yolo else None
    active_thread = thread_id or f"thread-{uuid.uuid4().hex[:12]}"
    streamed = False

    def _on_event(event: RuntimeEvent) -> None:
        """处理运行时流式事件，将正文增量输出到 stdout、辅助日志输出到 stderr。"""
        nonlocal streamed
        if isinstance(event, TextDelta):
            click.echo(event.text, nl=False)
            sys.stdout.flush()
            streamed = True
        elif isinstance(event, ToolCallStart):
            if streamed:
                click.echo("")
                streamed = False
            click.echo(f"[tool:start] {event.name}", err=True)
        elif isinstance(event, ToolCallResult):
            click.echo(f"[tool:result] {event.name}", err=True)
        elif isinstance(event, StatusNotice):
            if streamed:
                click.echo("")
                streamed = False
            click.echo(f"[status] {event.message}", err=True)
        elif isinstance(event, TurnCompleted):
            if not streamed and event.final_text:
                click.echo(event.final_text)
            elif streamed:
                click.echo("")
                streamed = False
        elif isinstance(event, TurnError):
            if streamed:
                click.echo("")
                streamed = False
            click.echo(f"[error] {event.error}", err=True)

    async with (
        open_checkpointer(paths.checkpoints_db) as checkpointer,
        open_mcp_tools(config, loader_cls=MCPLoader) as mcp_tools,
    ):
        runtime = AgentSessionRuntime(
            config,
            paths,
            workspace,
            checkpointer,
            source="cli",
            approval_mode_override=approval_override,
            extra_tools=mcp_tools,
        )
        try:
            await runtime.run_turn(active_thread, prompt, on_event=_on_event)
        finally:
            runtime.close()


@cli.command("run")
@click.argument("prompt")
@click.option(
    "--workspace",
    "-w",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Workspace directory for file and shell tools.",
)
@click.option("--model", "-m", default=None, help="Override chat model specification.")
@click.option("--thread-id", "-t", default=None, help="Thread ID to run against.")
@click.option("--yolo", is_flag=True, default=False, help="Auto-approve dangerous commands.")
@click.pass_context
def run_command(
    ctx: click.Context,
    prompt: str,
    workspace: Path | None,
    model: str | None,
    thread_id: str | None,
    yolo: bool,
) -> None:
    """执行单次非交互提示词并输出回复结果。"""
    asyncio.run(
        _run_oneshot(
            ctx,
            prompt,
            workspace=workspace or Path.cwd(),
            model=model,
            thread_id=thread_id,
            yolo=yolo,
        )
    )


@cli.command("web")
@click.option("--host", default="127.0.0.1", show_default=True, help="Bind host for the Web UI.")
@click.option("--port", default=8765, type=int, show_default=True, help="Bind port for the Web UI.")
@click.option(
    "--workspace",
    "-w",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Workspace directory for file and shell tools.",
)
@click.pass_context
def web_command(ctx: click.Context, host: str, port: int, workspace: Path | None) -> None:
    """启动本地轻量级 Web 工作台（luban web）。"""
    paths = get_cli_context(ctx).paths
    apply_env_secrets(paths)
    config = load_config(paths)
    setup_logging(paths)
    asyncio.run(
        serve_web_workbench(
            config,
            paths,
            workspace or Path.cwd(),
            host=host,
            port=port,
        )
    )


cli.add_command(config_group)
cli.add_command(tools_group)
cli.add_command(skills_group)
cli.add_command(sessions_group)


def main() -> None:
    """控制台脚本 `luban` 与 `python -m luban` 的主入口函数。"""
    cli(prog_name="luban")


__all__ = ["cli", "main"]
