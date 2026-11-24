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

_HELP_TEXT = """可用斜杠命令：
  /new, /reset           开启新会话线程（刷新冻结的上下文、记忆与技能索引）
  /model [spec]          查看或切换当前对话模型
  /personality [name]    查看或切换人格设定（在新会话中生效，保护当前缓存）
  /skills                列出可用技能
  /<skill-name> [prompt] 本轮 Pin 注入指定技能并可选附带提示词
  /compress, /compact    手动压缩当前对话历史并切分归档谱系分段
  /usage                 查看当前会话及历史归档的 Token 与工具调用统计
  /undo                  基于 Checkpointer 检查点回退上一轮对话
  /retry                 回退上一轮对话并重新执行原提问
  /stop                  取消当前正在执行的轮次
  /help                  显示此命令帮助"""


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
        output=f"已开启新会话线程：{new_tid}",
        new_thread_id=new_tid,
    )


async def _cmd_model(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id
    if not arg:
        fallbacks = ", ".join(runtime.config.model.fallbacks) or "无"
        return SlashCommandResult(
            handled=True,
            output=f"当前模型：{runtime.current_model_name()}（降级链：{fallbacks}）",
        )
    return SlashCommandResult(handled=True, output=runtime.switch_model(arg))


async def _cmd_personality(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id
    if not arg:
        current = runtime.current_personality_name() or "默认"
        available = ", ".join(sorted(BUILTIN_PERSONALITIES))
        return SlashCommandResult(
            handled=True,
            output=f"当前人格：{current}（内置可选：{available}）",
        )
    return SlashCommandResult(handled=True, output=runtime.switch_personality(arg))


async def _cmd_skills(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id, arg
    skills = runtime.discover_skills()
    if not skills:
        return SlashCommandResult(handled=True, output="暂无可用技能。")
    lines = ["可用技能："]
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
            f"当前会话（{active.session_id[:8]}）："
            f"输入={seg.input_tokens}，输出={seg.output_tokens}，"
            f"缓存命中={seg.cache_read_tokens}，工具调用={seg.tool_calls}"
        )
    else:
        lines.append("当前会话：暂无已归档轮次。")
    totals = runtime.session_archive.get_usage_totals()
    lines.append(
        f"历史归档总计（共 {totals.session_count} 段）："
        f"输入={totals.input_tokens}，输出={totals.output_tokens}，"
        f"缓存命中={totals.cache_read_tokens}，工具调用={totals.tool_calls}"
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
    msg = "已请求取消当前执行中的轮次。" if cancelled else "当前没有正在执行的轮次。"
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
                output=f"本轮已 Pin 注入技能 '{cmd}'。",
                pinned_skills=[cmd],
                forwarded_prompt=arg,
            )
        return SlashCommandResult(
            handled=True,
            output=f"已 Pin 技能 '{cmd}'。请继续输入问题，或直接使用 '/{cmd} <提示词>'。",
            pinned_skills=[cmd],
        )

    return SlashCommandResult(
        handled=True,
        output=f"未知命令：/{match.group(1)}。输入 /help 查看可用命令。",
    )


__all__ = ["CommandRuntimeProtocol", "SlashCommandResult", "dispatch_slash_command"]
