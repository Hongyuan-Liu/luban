"""Top-level `dhermes` Click CLI group and `chat` / `run` commands."""

from __future__ import annotations

import asyncio
import sys
import uuid
from pathlib import Path
from typing import Literal

import click

from deepagents_hermes.cli.commands import (
    CliContext,
    apply_env_secrets,
    get_cli_context,
    open_mcp_tools,
    with_model_override,
)
from deepagents_hermes.cli.commands.config_cmd import config_group
from deepagents_hermes.cli.commands.cron_cmd import cron_group
from deepagents_hermes.cli.commands.gateway_cmd import gateway_group
from deepagents_hermes.cli.commands.inspect_cmd import (
    sessions_group,
    skills_group,
    tools_group,
)
from deepagents_hermes.cli.commands.profile import profile_group
from deepagents_hermes.cli.repl import run_repl
from deepagents_hermes.config import load_config, resolve_paths, setup_logging
from deepagents_hermes.cron import CronStore
from deepagents_hermes.runtime import (
    AgentSessionRuntime,
    RuntimeEvent,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from deepagents_hermes.runtime.commands import list_resumable_sessions
from deepagents_hermes.storage import SessionArchive, open_checkpointer
from deepagents_hermes.tools import MCPLoader


def _resolve_startup_thread_id(
    paths: object,
    *,
    thread_id: str | None,
    resume_target: str | None,
    continue_last: bool,
) -> str | None:
    """Resolve CLI `-c/--continue` or `-r/--resume` flags into a concrete `thread_id`."""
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
@click.option("--profile", default=None, help="Named configuration profile to use.")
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
    profile: str | None,
    continue_last: bool,
    resume: str | None,
) -> None:
    """DeepAgents-Hermes (`dhermes`) interactive CLI and management interface."""
    try:
        paths = resolve_paths(profile=profile)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    ctx.obj = CliContext(profile=profile, paths=paths)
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
@click.option("--personality", "-p", default=None, help="Active assistant personality.")
@click.option("--yolo", is_flag=True, default=False, help="Auto-approve dangerous commands.")
@click.pass_context
def chat(
    ctx: click.Context,
    workspace: Path | None,
    model: str | None,
    thread_id: str | None,
    continue_last: bool,
    resume: str | None,
    personality: str | None,
    yolo: bool,
) -> None:
    """Start an interactive Hermes REPL session."""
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
            personality=personality,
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
    personality: str | None,
    yolo: bool,
) -> None:
    paths = get_cli_context(ctx).paths
    apply_env_secrets(paths)
    config = with_model_override(load_config(paths), model)
    setup_logging(paths)
    paths.ensure_dirs()

    cron_store = CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)
    approval_override: Literal["auto_allow"] | None = "auto_allow" if yolo else None
    active_thread = thread_id or f"thread-{uuid.uuid4().hex[:12]}"
    streamed = False

    def _on_event(event: RuntimeEvent) -> None:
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
            cron_store=cron_store,
            source="cli",
            approval_mode_override=approval_override,
            extra_tools=mcp_tools,
            personality=personality,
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
@click.option("--personality", "-p", default=None, help="Active assistant personality.")
@click.option("--yolo", is_flag=True, default=False, help="Auto-approve dangerous commands.")
@click.pass_context
def run_command(
    ctx: click.Context,
    prompt: str,
    workspace: Path | None,
    model: str | None,
    thread_id: str | None,
    personality: str | None,
    yolo: bool,
) -> None:
    """Execute a single non-interactive prompt and print the response."""
    asyncio.run(
        _run_oneshot(
            ctx,
            prompt,
            workspace=workspace or Path.cwd(),
            model=model,
            thread_id=thread_id,
            personality=personality,
            yolo=yolo,
        )
    )


@cli.command("web")
@click.option("--host", default="0.0.0.0", show_default=True, help="Bind host for the Web UI.")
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
    """Start the zero-build Web Workbench & Gateway (`dhermes web`)."""
    start_cmd = gateway_group.commands["start"]
    ctx.invoke(start_cmd, host=host, port=port, workspace=workspace)


cli.add_command(profile_group)
cli.add_command(config_group)
cli.add_command(tools_group)
cli.add_command(skills_group)
cli.add_command(sessions_group)
cli.add_command(cron_group)
cli.add_command(gateway_group)


def main() -> None:
    """Console script entry point for `dhermes` and `python -m deepagents_hermes`."""
    cli(prog_name="dhermes")


__all__ = ["cli", "main"]
