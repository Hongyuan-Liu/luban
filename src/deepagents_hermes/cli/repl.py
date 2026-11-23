"""Interactive REPL with streaming output, slash commands, and HITL approval prompts."""

from __future__ import annotations

import asyncio
import contextlib
import signal
import sys
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import click
from langchain_core.language_models.chat_models import BaseChatModel

from deepagents_hermes.cli.commands import open_mcp_tools
from deepagents_hermes.config import HermesConfig, HermesPaths
from deepagents_hermes.cron import CronStore
from deepagents_hermes.runtime import (
    AgentSessionRuntime,
    ApprovalDecision,
    ApprovalRequired,
    RuntimeEvent,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from deepagents_hermes.storage import open_checkpointer
from deepagents_hermes.tools import MCPLoader

_APPROVAL_OPTIONS_LINE = "Options: [y] allow / [s] session / [a] permanent / [n] deny / [e] edit"
_EXIT_COMMANDS = frozenset({"/exit", "/quit"})


def _default_output(text: str) -> None:
    click.echo(text)


def _summarize_args(args: dict[str, Any]) -> str:
    if not args:
        return ""
    parts = [f"{k}={v!r}" for k, v in args.items()]
    joined = ", ".join(parts)
    return joined if len(joined) <= 120 else f"{joined[:117]}..."


def _prompt_approval(
    req: ApprovalRequired,
    input_fn: Callable[[str], str],
    emit_line: Callable[[str], None],
) -> ApprovalDecision:
    emit_line(f"\nApproval required: {req.command}")
    if req.description and req.description.strip() != req.command:
        emit_line(req.description)
    emit_line(_APPROVAL_OPTIONS_LINE)

    try:
        raw = input_fn("Approve? [y/s/a/n/e]: ")
    except (EOFError, KeyboardInterrupt):
        return ApprovalDecision(decision="reject", reason="Denied by user (interrupted).")

    choice = raw.strip().lower()
    if choice in {"y", "yes", "allow"}:
        return ApprovalDecision(decision="approve")
    if choice in {"s", "session"}:
        return ApprovalDecision(decision="approve_session")
    if choice in {"a", "always", "perm", "permanent"}:
        return ApprovalDecision(decision="approve_permanent")
    if choice in {"e", "edit"}:
        try:
            edited = input_fn("Edited command: ").strip()
        except (EOFError, KeyboardInterrupt):
            return ApprovalDecision(decision="reject", reason="Edit interrupted by user.")
        if edited:
            return ApprovalDecision(decision="edit", edited_command=edited)
        return ApprovalDecision(decision="reject", reason="Empty edited command.")
    return ApprovalDecision(decision="reject", reason="Denied by user.")


async def run_repl(
    config: HermesConfig,
    paths: HermesPaths,
    workspace_dir: Path,
    *,
    model_override: BaseChatModel | None = None,
    thread_id: str | None = None,
    personality: str | None = None,
    approval_mode_override: Literal["prompt", "auto_allow", "deny_dangerous"] | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], Any] | None = None,
) -> str:
    """Run the interactive Hermes terminal REPL and return the final active `thread_id`."""
    direct_tty = output_fn is None
    emit_line: Callable[[str], Any] = _default_output if output_fn is None else output_fn

    paths.ensure_dirs()
    cron_store = CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)
    current_thread_id = thread_id or f"thread-{uuid.uuid4().hex[:12]}"
    pending_pinned_skills: list[str] = []

    async with (
        open_checkpointer(paths.checkpoints_db) as checkpointer,
        open_mcp_tools(config, loader_cls=MCPLoader) as mcp_tools,
    ):
        runtime = AgentSessionRuntime(
            config,
            paths,
            workspace_dir,
            checkpointer,
            model_override=model_override,
            cron_store=cron_store,
            source="cli",
            approval_mode_override=approval_mode_override,
            extra_tools=mcp_tools,
            personality=personality,
        )
        try:
            emit_line(
                f"DeepAgents-Hermes ready (model={runtime.current_model_name()}, "
                f"thread={current_thread_id}). Type /help for commands or /exit to quit."
            )

            while True:
                try:
                    raw = input_fn("\nhermes> ")
                except EOFError:
                    emit_line("Goodbye.")
                    break
                except KeyboardInterrupt:
                    emit_line("\nInterrupted. Use /exit or /quit to exit.")
                    continue

                stripped = raw.strip()
                if not stripped:
                    continue
                if stripped.lower() in _EXIT_COMMANDS:
                    emit_line("Goodbye.")
                    break

                prompt_to_run: str | None = stripped
                turn_skills: list[str] | None = None

                if stripped.startswith("/"):
                    try:
                        cmd_res = await runtime.handle_slash_command(current_thread_id, stripped)
                    except Exception as exc:  # noqa: BLE001 - keep REPL alive on command failure
                        emit_line(f"[error] {exc}")
                        continue
                    if cmd_res.output:
                        emit_line(cmd_res.output)
                    if cmd_res.new_thread_id is not None:
                        current_thread_id = cmd_res.new_thread_id
                        pending_pinned_skills.clear()
                        continue
                    if cmd_res.pinned_skills:
                        for skill_name in cmd_res.pinned_skills:
                            if skill_name not in pending_pinned_skills:
                                pending_pinned_skills.append(skill_name)
                    if cmd_res.forwarded_prompt is None:
                        continue
                    prompt_to_run = cmd_res.forwarded_prompt

                if pending_pinned_skills:
                    turn_skills = list(pending_pinned_skills)
                    pending_pinned_skills.clear()

                streamed_any = False

                def _flush_newline() -> None:
                    nonlocal streamed_any
                    if direct_tty and streamed_any:
                        click.echo("")
                        streamed_any = False

                def _on_event(event: RuntimeEvent) -> None:
                    nonlocal streamed_any
                    if isinstance(event, TextDelta):
                        if direct_tty:
                            click.echo(event.text, nl=False)
                            sys.stdout.flush()
                        else:
                            emit_line(event.text)
                        streamed_any = True
                    elif isinstance(event, ToolCallStart):
                        _flush_newline()
                        args_text = _summarize_args(event.args)
                        emit_line(f"[tool:start] {event.name}({args_text})")
                    elif isinstance(event, ToolCallResult):
                        preview = event.content.replace("\n", " ").strip()
                        if len(preview) > 160:
                            preview = f"{preview[:157]}..."
                        emit_line(f"[tool:result] {event.name}: {preview}")
                    elif isinstance(event, StatusNotice):
                        _flush_newline()
                        emit_line(f"[status] {event.message}")
                    elif isinstance(event, TurnCompleted):
                        if not streamed_any and event.final_text:
                            emit_line(event.final_text)
                        else:
                            _flush_newline()
                    elif isinstance(event, TurnError):
                        _flush_newline()
                        emit_line(f"[error] {event.error}")

                async def _approval_handler(req: ApprovalRequired) -> ApprovalDecision:
                    _flush_newline()
                    return _prompt_approval(req, input_fn, emit_line)

                loop = asyncio.get_running_loop()
                sigint_installed = False

                def _on_sigint(tid: str = current_thread_id) -> None:
                    runtime.cancel_turn(tid)

                with contextlib.suppress(NotImplementedError, RuntimeError):
                    loop.add_signal_handler(signal.SIGINT, _on_sigint)
                    sigint_installed = True

                turn_task = asyncio.create_task(
                    runtime.run_turn(
                        current_thread_id,
                        prompt_to_run,
                        on_event=_on_event,
                        approval_handler=_approval_handler,
                        pinned_skills=turn_skills,
                    )
                )
                try:
                    await turn_task
                except asyncio.CancelledError:
                    _flush_newline()
                    emit_line("Turn cancelled.")
                except KeyboardInterrupt:
                    runtime.cancel_turn(current_thread_id)
                    _flush_newline()
                    emit_line("Turn cancelled.")
                except Exception as exc:  # noqa: BLE001 - keep interactive REPL alive on turn error
                    _flush_newline()
                    emit_line(f"Turn failed: {exc}")
                finally:
                    if not turn_task.done():
                        turn_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError):
                            await turn_task
                    if sigint_installed:
                        with contextlib.suppress(NotImplementedError, RuntimeError):
                            loop.remove_signal_handler(signal.SIGINT)
        finally:
            runtime.close()

    return current_thread_id


__all__ = ["run_repl"]
