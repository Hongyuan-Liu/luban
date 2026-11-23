"""Shared slash-command parser and dispatcher for CLI and Gateway surfaces."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from deepagents_hermes.config import HermesConfig
from deepagents_hermes.middleware.context import BUILTIN_PERSONALITIES
from deepagents_hermes.storage import SessionArchive

_SLASH_CMD_RE = re.compile(r"^/([a-zA-Z0-9_-]+)(?:\s+(.*))?$", re.DOTALL)

_HELP_TEXT = """Available slash commands:
  /new, /reset           Start a new session thread (refreshes frozen context & skills)
  /model [spec]          Show or switch the active chat model
  /personality [name]    Show or switch assistant personality (applies to new sessions)
  /skills                List available skills
  /<skill-name> [prompt] Pin a skill for the current turn and optionally run prompt
  /compress, /compact    Summarize conversation history and split archive lineage
  /usage                 Show token and tool-call usage for current and archived sessions
  /undo                  Revert the most recent conversation turn via checkpointer history
  /retry                 Undo the last turn (if active) and re-run its prompt
  /stop                  Cancel the currently running turn on this thread
  /help                  Show this command reference"""


@dataclass(frozen=True, slots=True)
class SlashCommandResult:
    """Structured outcome returned by `handle_slash_command`."""

    handled: bool
    output: str = ""
    new_thread_id: str | None = None
    pinned_skills: list[str] | None = None
    forwarded_prompt: str | None = None


class CommandRuntimeProtocol(Protocol):
    """Runtime capabilities consumed by shared slash-command handlers."""

    config: HermesConfig
    session_archive: SessionArchive

    def rotate_session_thread(self, thread_id: str) -> str: ...
    def switch_model(self, model_spec: str) -> str: ...
    def switch_personality(self, name: str) -> str: ...
    def discover_skills(self) -> list[dict[str, str]]: ...
    def cancel_turn(self, thread_id: str) -> bool: ...
    def current_model_name(self) -> str: ...
    def current_personality_name(self) -> str | None: ...
    async def compress_thread(self, thread_id: str) -> str: ...
    async def undo_last_turn(self, thread_id: str) -> str: ...
    async def retry_last_turn(self, thread_id: str) -> tuple[str, str | None]: ...


async def _cmd_new(runtime: CommandRuntimeProtocol, thread_id: str, arg: str) -> SlashCommandResult:
    del arg
    new_tid = runtime.rotate_session_thread(thread_id)
    return SlashCommandResult(
        handled=True,
        output=f"Started new session thread: {new_tid}",
        new_thread_id=new_tid,
    )


async def _cmd_model(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id
    if not arg:
        fallbacks = ", ".join(runtime.config.model.fallbacks) or "none"
        return SlashCommandResult(
            handled=True,
            output=f"Active model: {runtime.current_model_name()} (fallbacks: {fallbacks})",
        )
    return SlashCommandResult(handled=True, output=runtime.switch_model(arg))


async def _cmd_personality(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id
    if not arg:
        current = runtime.current_personality_name() or "default"
        available = ", ".join(sorted(BUILTIN_PERSONALITIES))
        return SlashCommandResult(
            handled=True,
            output=f"Active personality: {current} (built-in: {available})",
        )
    return SlashCommandResult(handled=True, output=runtime.switch_personality(arg))


async def _cmd_skills(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id, arg
    skills = runtime.discover_skills()
    if not skills:
        return SlashCommandResult(handled=True, output="No skills available.")
    lines = ["Available skills:"]
    for item in skills:
        lines.append(f"  /{item['name']} — {item['description']}")
    return SlashCommandResult(handled=True, output="\n".join(lines))


async def _cmd_compress(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    return SlashCommandResult(handled=True, output=await runtime.compress_thread(thread_id))


async def _cmd_usage(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    active = runtime.session_archive.get_active_session_for_thread(thread_id)
    lines: list[str] = []
    if active is not None:
        seg = runtime.session_archive.get_usage_totals(active.session_id)
        lines.append(
            f"Current session ({active.session_id[:8]}): "
            f"in={seg.input_tokens}, out={seg.output_tokens}, "
            f"cache_read={seg.cache_read_tokens}, tool_calls={seg.tool_calls}"
        )
    else:
        lines.append("Current session: no archived turns yet.")
    totals = runtime.session_archive.get_usage_totals()
    lines.append(
        f"Archive totals ({totals.session_count} segments): "
        f"in={totals.input_tokens}, out={totals.output_tokens}, "
        f"cache_read={totals.cache_read_tokens}, tool_calls={totals.tool_calls}"
    )
    return SlashCommandResult(handled=True, output="\n".join(lines))


async def _cmd_undo(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    return SlashCommandResult(handled=True, output=await runtime.undo_last_turn(thread_id))


async def _cmd_retry(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    output, prompt = await runtime.retry_last_turn(thread_id)
    return SlashCommandResult(handled=True, output=output, forwarded_prompt=prompt)


async def _cmd_stop(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    cancelled = runtime.cancel_turn(thread_id)
    msg = "Cancellation requested for active turn." if cancelled else "No active turn to stop."
    return SlashCommandResult(handled=True, output=msg)


async def _cmd_help(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del runtime, thread_id, arg
    return SlashCommandResult(handled=True, output=_HELP_TEXT)


_CommandFn = Callable[[CommandRuntimeProtocol, str, str], Awaitable[SlashCommandResult]]

_BUILTIN_COMMANDS: dict[str, _CommandFn] = {
    "new": _cmd_new,
    "reset": _cmd_new,
    "model": _cmd_model,
    "personality": _cmd_personality,
    "skills": _cmd_skills,
    "compress": _cmd_compress,
    "compact": _cmd_compress,
    "usage": _cmd_usage,
    "undo": _cmd_undo,
    "retry": _cmd_retry,
    "stop": _cmd_stop,
    "help": _cmd_help,
}


async def dispatch_slash_command(
    runtime: CommandRuntimeProtocol,
    thread_id: str,
    raw_input: str,
) -> SlashCommandResult:
    """Parse and execute built-in or `/<skill-name>` slash commands."""
    stripped = raw_input.strip()
    if not stripped.startswith("/"):
        return SlashCommandResult(handled=False)

    match = _SLASH_CMD_RE.match(stripped)
    if match is None:
        return SlashCommandResult(handled=False)

    cmd = match.group(1).lower()
    arg = (match.group(2) or "").strip()

    handler = _BUILTIN_COMMANDS.get(cmd)
    if handler is not None:
        return await handler(runtime, thread_id, arg)

    skill_names = {item["name"]: item for item in runtime.discover_skills()}
    if cmd in skill_names:
        if arg:
            return SlashCommandResult(
                handled=True,
                output=f"Pinning skill '{cmd}' for turn.",
                pinned_skills=[cmd],
                forwarded_prompt=arg,
            )
        return SlashCommandResult(
            handled=True,
            output=f"Pinned skill '{cmd}'. Provide a prompt to run it, or use '/{cmd} <prompt>'.",
            pinned_skills=[cmd],
        )

    return SlashCommandResult(
        handled=True,
        output=f"Unknown command: /{match.group(1)}. Type /help for available commands.",
    )


__all__ = ["CommandRuntimeProtocol", "SlashCommandResult", "dispatch_slash_command"]
