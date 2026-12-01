"""Interactive REPL with streaming output, slash commands, and HITL approval prompts."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
import uuid
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import click
from langchain_core.language_models.chat_models import BaseChatModel
from prompt_toolkit.patch_stdout import patch_stdout

from luban.cli.commands import open_mcp_tools
from luban.cli.input_expander import (
    expand_at_references,
    format_shell_context,
    run_local_shell,
)
from luban.cli.tui import PROMPT_PAUSED, TerminalUI
from luban.config import LubanConfig, LubanPaths, ProviderStore, save_config
from luban.runtime import (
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
from luban.runtime.commands import list_resumable_sessions
from luban.storage import open_checkpointer
from luban.tools import MCPLoader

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
    config: LubanConfig,
    paths: LubanPaths,
    workspace_dir: Path,
    *,
    model_override: BaseChatModel | None = None,
    thread_id: str | None = None,
    approval_mode_override: Literal["prompt", "auto_allow", "deny_dangerous"] | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], Any] | None = None,
) -> str:
    """Run the interactive Luban terminal REPL and return the final active `thread_id`."""
    direct_tty = output_fn is None
    use_rich_tui = (
        input_fn is input and output_fn is None and sys.stdin.isatty() and sys.stdout.isatty()
    )
    emit_line: Callable[[str], Any] = _default_output if output_fn is None else output_fn

    paths.ensure_dirs()
    current_thread_id = thread_id or f"thread-{uuid.uuid4().hex[:12]}"
    pending_pinned_skills: list[str] = []
    pending_shell_contexts: list[str] = []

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
            source="cli",
            approval_mode_override=approval_mode_override,
            extra_tools=mcp_tools,
        )
        try:
            tui: TerminalUI | None = None
            cached_skills: list[dict[str, str]] = []
            queued_inputs: deque[str] = deque()
            queue_event = asyncio.Event()
            active_turn_task: asyncio.Task[Any] | None = None
            worker_busy = False
            cancel_requested_for_turn = False

            def _cancel_active_turn() -> bool:
                nonlocal cancel_requested_for_turn
                if active_turn_task is None or active_turn_task.done():
                    return False
                if cancel_requested_for_turn:
                    if tui is not None:
                        tui.stop_live()
                    click.echo("\n[强制退出]", err=True)
                    os._exit(130)
                cancel_requested_for_turn = True
                runtime.cancel_turn(current_thread_id)
                active_turn_task.cancel()
                if tui is not None:
                    tui.on_status("正在取消当前轮次…（若卡在工具执行中，再按一次 Ctrl+C 强制退出）")
                return True

            if use_rich_tui:
                cached_skills = runtime.discover_skills()

                def _status_snapshot() -> dict[str, Any]:
                    totals = runtime.session_archive.get_usage_totals()
                    return {
                        "model": runtime.current_model_name(),
                        "approval_mode": runtime.bundle.approval_policy.approval_mode,
                        "thread_id": current_thread_id,
                        "skills_count": len(cached_skills),
                        "input_tokens": totals.input_tokens,
                        "output_tokens": totals.output_tokens,
                    }

                _mode_cycle: tuple[Literal["prompt", "deny_dangerous", "auto_allow"], ...] = (
                    "prompt",
                    "deny_dangerous",
                    "auto_allow",
                )

                def _cycle_mode() -> str:
                    cur = runtime.bundle.approval_policy.approval_mode
                    idx = _mode_cycle.index(cur) if cur in _mode_cycle else 0
                    nxt = _mode_cycle[(idx + 1) % len(_mode_cycle)]
                    applied = runtime.set_approval_mode(nxt)
                    with contextlib.suppress(OSError):
                        save_config(paths, runtime.config)
                    return applied

                tui = TerminalUI(
                    history_file=paths.home / "cli_history",
                    workspace_dir=workspace_dir,
                    get_status=_status_snapshot,
                    get_skills=lambda: cached_skills,
                    on_cycle_mode=_cycle_mode,
                    get_queued=lambda: list(queued_inputs),
                    on_pop_queued=lambda: queued_inputs.pop() if queued_inputs else None,
                    on_cancel_turn=_cancel_active_turn,
                )
                tui.render_banner()
                if not runtime.is_model_configured:
                    tui.on_status(
                        "尚未配置模型 API Key，请运行 `luban web` 在设置页配置，"
                        "或在 ~/.luban/.env 中写入密钥后直接对话。"
                    )
                if thread_id is not None:
                    matched = next(
                        (
                            s
                            for s in list_resumable_sessions(runtime.session_archive, limit=50)
                            if s.thread_id == current_thread_id
                        ),
                        None,
                    )
                    if matched is not None:
                        tr = runtime.session_archive.get_session_transcript(matched.session_id)
                        tui.render_resumed_session(matched, tr[1] if tr is not None else [])
            else:
                emit_line(
                    f"Luban ready (model={runtime.current_model_name()}, "
                    f"thread={current_thread_id}). Type /help for commands or /exit to quit."
                )

            async def _handle_picker_command(stripped: str) -> bool:
                """Handle interactive TUI picker commands on the foreground stdin."""
                nonlocal current_thread_id, cached_skills
                if tui is None:
                    return False
                lower = stripped.lower()
                if lower in {"/resume", "/sessions"}:
                    sessions = list_resumable_sessions(runtime.session_archive, limit=15)
                    if not sessions:
                        tui.print_command_output("暂无可恢复的历史会话。")
                        return True
                    picker_items: list[tuple[Any, str]] = []
                    for sess in sessions:
                        label = (sess.title or "").strip()
                        if not label:
                            tr = runtime.session_archive.get_session_transcript(sess.session_id)
                            if tr is not None:
                                first_user = next(
                                    (m.content for m in tr[1] if m.role == "user" and m.content),
                                    "",
                                )
                                label = first_user.strip()
                        picker_items.append((sess, label or sess.thread_id))
                    chosen = await tui.select_session(
                        picker_items, current_thread_id=current_thread_id
                    )
                    if chosen is None:
                        tui.on_status("已取消恢复会话。")
                        return True
                    current_thread_id = chosen.thread_id
                    pending_pinned_skills.clear()
                    pending_shell_contexts.clear()
                    cached_skills = runtime.discover_skills()
                    transcript = runtime.session_archive.get_session_transcript(chosen.session_id)
                    tui.render_resumed_session(
                        chosen, transcript[1] if transcript is not None else []
                    )
                    return True

                if lower in {"/mode", "/security"}:
                    cur_mode = runtime.bundle.approval_policy.approval_mode
                    chosen_mode = await tui.select_approval_mode(current_mode=cur_mode)
                    if chosen_mode is None:
                        tui.on_status("已取消切换安全策略。")
                        return True
                    applied = runtime.set_approval_mode(chosen_mode)  # type: ignore[arg-type]
                    with contextlib.suppress(OSError):
                        save_config(paths, runtime.config)
                    mode_names = {
                        "prompt": "高危审批 (prompt)",
                        "deny_dangerous": "高危拦截 (deny_dangerous)",
                        "auto_allow": "全部放行 (auto_allow)",
                    }
                    tui.on_status(f"已切换 Shell 安全策略：{mode_names.get(applied, applied)}")
                    return True

                if lower in {"/model", "/models"}:
                    store = ProviderStore(paths.home / "providers.json")
                    providers = store.list_providers(runtime.config.model)
                    model_items: list[dict[str, Any]] = []
                    for prov in providers:
                        ready = (not prov.requires_key) or bool(os.environ.get(prov.api_key_env))
                        for mid in prov.models:
                            model_items.append(
                                {
                                    "provider_id": prov.id,
                                    "provider_name": prov.name,
                                    "protocol": prov.protocol,
                                    "model_id": mid,
                                    "spec": f"{prov.protocol}:{mid}",
                                    "base_url": prov.base_url or None,
                                    "api_key_env": prov.api_key_env,
                                    "ready": ready,
                                }
                            )
                    chosen_model = await tui.select_model(
                        model_items, current_spec=runtime.current_model_name()
                    )
                    if chosen_model is None:
                        tui.on_status("已取消切换模型。")
                        return True
                    try:
                        updated_model = runtime.config.model.model_copy(
                            update={
                                "primary": chosen_model["spec"],
                                "base_url": chosen_model["base_url"],
                                "api_key_env": chosen_model["api_key_env"],
                            }
                        )
                        runtime.update_model_config(updated_model)
                        save_config(paths, runtime.config)
                        tui.on_status(
                            f"已切换模型为 {chosen_model['spec']}（{chosen_model['provider_name']}）"
                        )
                    except Exception as exc:  # noqa: BLE001
                        tui.on_error(f"切换模型失败：{exc}")
                    return True

                return False

            async def _execute_input(stripped: str) -> None:
                """Execute a single shell escape, slash command, or agent turn."""
                nonlocal current_thread_id, cached_skills
                nonlocal active_turn_task, cancel_requested_for_turn

                # `!command` — execute local shell command and attach output to next turn context
                if stripped.startswith("!"):
                    shell_cmd = stripped[1:].strip()
                    if not shell_cmd:
                        msg = "用法：!<Shell命令>（如 !git status、!pytest -q）"
                        if tui is not None:
                            tui.print_command_output(msg)
                        else:
                            emit_line(msg)
                        return
                    exit_code, shell_out = await run_local_shell(
                        shell_cmd,
                        workspace_dir,
                        timeout=config.shell_timeout,
                    )
                    pending_shell_contexts.append(
                        format_shell_context(shell_cmd, exit_code, shell_out)
                    )
                    if len(pending_shell_contexts) > 3:
                        pending_shell_contexts[:] = pending_shell_contexts[-3:]
                    if tui is not None:
                        tui.render_shell_result(shell_cmd, exit_code, shell_out)
                    else:
                        emit_line(f"$ {shell_cmd} (exit {exit_code})")
                        if shell_out:
                            emit_line(shell_out)
                    return

                prompt_to_run: str | None = stripped
                turn_skills: list[str] | None = None
                is_slash_input = stripped.startswith("/")

                if is_slash_input:
                    try:
                        cmd_res = await runtime.handle_slash_command(current_thread_id, stripped)
                    except Exception as exc:  # noqa: BLE001 - keep REPL alive on command failure
                        if tui is not None:
                            tui.on_error(str(exc))
                        else:
                            emit_line(f"[error] {exc}")
                        return
                    if cmd_res.new_thread_id is not None:
                        current_thread_id = cmd_res.new_thread_id
                        pending_pinned_skills.clear()
                        pending_shell_contexts.clear()
                        if tui is not None:
                            cached_skills = runtime.discover_skills()
                            if cmd_res.clear_screen:
                                tui.clear_screen()
                            if stripped.lower().startswith(("/resume ", "/sessions ")):
                                matched = next(
                                    (
                                        s
                                        for s in list_resumable_sessions(
                                            runtime.session_archive, limit=20
                                        )
                                        if s.thread_id == current_thread_id
                                    ),
                                    None,
                                )
                                if matched is not None:
                                    tr = runtime.session_archive.get_session_transcript(
                                        matched.session_id
                                    )
                                    tui.render_resumed_session(
                                        matched, tr[1] if tr is not None else []
                                    )
                                    return
                        if cmd_res.output:
                            if tui is not None:
                                tui.print_command_output(cmd_res.output)
                            else:
                                emit_line(cmd_res.output)
                        return
                    if cmd_res.output:
                        if tui is not None:
                            tui.print_command_output(cmd_res.output)
                        else:
                            emit_line(cmd_res.output)
                    if cmd_res.pinned_skills:
                        for skill_name in cmd_res.pinned_skills:
                            if skill_name not in pending_pinned_skills:
                                pending_pinned_skills.append(skill_name)
                    if cmd_res.forwarded_prompt is None:
                        return
                    prompt_to_run = cmd_res.forwarded_prompt

                # Expand `@file/@dir` references for normal user prompts
                if not is_slash_input and prompt_to_run:
                    prompt_to_run, ref_labels = expand_at_references(prompt_to_run, workspace_dir)
                    if ref_labels:
                        ref_note = f"已引用上下文：{', '.join(ref_labels)}"
                        if tui is not None:
                            tui.on_status(ref_note)
                        else:
                            emit_line(f"[ref] {', '.join(ref_labels)}")

                # Attach any pending `!command` local shell outputs to this turn
                if pending_shell_contexts and prompt_to_run:
                    shell_prefix = "\n\n".join(pending_shell_contexts)
                    pending_shell_contexts.clear()
                    prompt_to_run = f"{shell_prefix}\n\n{prompt_to_run}"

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
                    if tui is not None:
                        if isinstance(event, TextDelta):
                            tui.on_text_delta(event.text)
                        elif isinstance(event, ToolCallStart):
                            tui.on_tool_start(event.call_id or "", event.name, event.args)
                        elif isinstance(event, ToolCallResult):
                            tui.on_tool_result(event.call_id or "", event.name, event.content)
                        elif isinstance(event, StatusNotice):
                            tui.on_status(event.message)
                        elif isinstance(event, TurnCompleted):
                            tui.on_turn_completed(
                                event.final_text,
                                latency_ms=event.latency_ms,
                                tool_calls=event.tool_calls,
                                stop_reason=event.stop_reason,
                            )
                        elif isinstance(event, TurnError):
                            tui.on_error(event.error)
                        return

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
                    if tui is not None:
                        return await tui.prompt_approval(req)
                    _flush_newline()
                    return _prompt_approval(req, input_fn, emit_line)

                loop = asyncio.get_running_loop()
                sigint_installed = False
                cancel_requested_for_turn = False

                turn_task = asyncio.create_task(
                    runtime.run_turn(
                        current_thread_id,
                        prompt_to_run,
                        on_event=_on_event,
                        approval_handler=_approval_handler,
                        pinned_skills=turn_skills,
                    )
                )
                active_turn_task = turn_task

                def _on_sigint() -> None:
                    if tui is not None:
                        _cancel_active_turn()
                        return
                    nonlocal cancel_requested_for_turn
                    if cancel_requested_for_turn:
                        click.echo("\n[强制退出]", err=True)
                        os._exit(130)
                    cancel_requested_for_turn = True
                    runtime.cancel_turn(current_thread_id)
                    if not turn_task.done():
                        turn_task.cancel()
                    click.echo(
                        "\nCancelling turn... (press Ctrl+C again to force exit)",
                        err=True,
                    )

                if tui is None:
                    with contextlib.suppress(NotImplementedError, RuntimeError):
                        loop.add_signal_handler(signal.SIGINT, _on_sigint)
                        sigint_installed = True

                if tui is not None:
                    tui.start_turn()
                try:
                    await turn_task
                except asyncio.CancelledError:
                    if tui is not None:
                        tui.on_status("已取消当前轮次。")
                    else:
                        _flush_newline()
                        emit_line("Turn cancelled.")
                except KeyboardInterrupt:
                    runtime.cancel_turn(current_thread_id)
                    if not turn_task.done():
                        turn_task.cancel()
                    if tui is not None:
                        tui.on_status("已取消当前轮次。")
                    else:
                        _flush_newline()
                        emit_line("Turn cancelled.")
                except Exception as exc:  # noqa: BLE001 - keep interactive REPL alive on turn error
                    if tui is not None:
                        tui.on_error(str(exc))
                    else:
                        _flush_newline()
                        emit_line(f"Turn failed: {exc}")
                finally:
                    if active_turn_task is turn_task:
                        active_turn_task = None
                    if tui is not None:
                        tui.stop_live()
                    if not turn_task.done():
                        turn_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                            await asyncio.wait_for(asyncio.shield(turn_task), timeout=2.0)
                    if sigint_installed:
                        with contextlib.suppress(NotImplementedError, RuntimeError):
                            loop.remove_signal_handler(signal.SIGINT)

            if tui is None:
                while True:
                    try:
                        raw = input_fn("\nluban> ")
                    except EOFError:
                        emit_line(
                            f"Goodbye. Resume with: luban -c  or  luban --resume {current_thread_id}"
                        )
                        break
                    except KeyboardInterrupt:
                        emit_line("\nInterrupted. Use /exit or /quit to exit.")
                        continue

                    stripped = raw.strip()
                    if not stripped:
                        continue
                    if stripped.lower() in _EXIT_COMMANDS:
                        emit_line(
                            f"Goodbye. Resume with: luban -c  or  luban --resume {current_thread_id}"
                        )
                        break
                    await _execute_input(stripped)
            else:
                shutdown_requested = False

                async def _turn_worker() -> None:
                    nonlocal worker_busy
                    while not shutdown_requested:
                        if not queued_inputs:
                            worker_busy = False
                            queue_event.clear()
                            await queue_event.wait()
                            continue
                        worker_busy = True
                        next_item = queued_inputs.popleft()
                        await _execute_input(next_item)
                        if not queued_inputs:
                            worker_busy = False

                picker_commands = frozenset(
                    {"/resume", "/sessions", "/mode", "/security", "/model", "/models"}
                )
                with patch_stdout(raw=True):
                    worker_task = asyncio.create_task(_turn_worker())
                    try:
                        while True:
                            try:
                                raw = await tui.prompt_user()
                            except EOFError:
                                tui.print_goodbye(current_thread_id)
                                break
                            except KeyboardInterrupt:
                                if worker_busy:
                                    _cancel_active_turn()
                                else:
                                    tui.on_status("已中断。输入 /exit 或按 Ctrl+D 退出。")
                                continue

                            if raw == PROMPT_PAUSED:
                                continue

                            stripped = raw.strip()
                            if not stripped:
                                continue
                            if stripped.lower() in _EXIT_COMMANDS:
                                tui.print_goodbye(current_thread_id)
                                break

                            if stripped.lower() in picker_commands:
                                if worker_busy:
                                    tui.on_status(
                                        "当前任务运行中，请等待完成或按 Ctrl+C 取消后再使用该命令"
                                        "（安全策略可直接按 Shift+Tab 切换）。"
                                    )
                                    continue
                                await _handle_picker_command(stripped)
                                continue

                            queued_inputs.append(stripped)
                            if worker_busy or len(queued_inputs) > 1:
                                tui.on_user_queued(stripped, len(queued_inputs))
                            queue_event.set()
                    finally:
                        shutdown_requested = True
                        if active_turn_task is not None and not active_turn_task.done():
                            runtime.cancel_turn(current_thread_id)
                            active_turn_task.cancel()
                        queue_event.set()
                        worker_task.cancel()
                        with contextlib.suppress(asyncio.CancelledError, TimeoutError):
                            await asyncio.wait_for(worker_task, timeout=2.0)
        finally:
            runtime.close()

    return current_thread_id


__all__ = ["run_repl"]
