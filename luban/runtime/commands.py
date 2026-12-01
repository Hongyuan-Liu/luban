"""Shared slash-command parser and dispatcher for CLI and Gateway surfaces."""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Protocol

from luban.config import LubanConfig
from luban.storage import SessionArchive

_SLASH_CMD_RE = re.compile(r"^/([a-zA-Z0-9_-]+)(?:\s+(.*))?$", re.DOTALL)

BUILTIN_SLASH_CATALOG: tuple[tuple[str, str], ...] = (
    ("/init", "分析当前项目并生成或更新 AGENTS.md"),
    ("/review", "调用独立只读评审器审查当前工作区变更（/review [关注点]）"),
    ("/clear", "清空当前上下文、开启新会话并清屏"),
    ("/new", "归档当前段并开启新上下文线程（别名 /reset）"),
    ("/resume", "交互式选择并切入历史会话（别名 /sessions）"),
    ("/model", "查看或交互式热切换模型（别名 /models）"),
    ("/mode", "切换 Shell 安全策略（高危审批 / 高危拦截 / 全部放行）"),
    ("/compact", "压缩当前对话历史，可选附带聚焦说明（别名 /compress）"),
    ("/context", "查看当前上下文窗口、消息数与记忆占用拆解"),
    ("/usage", "查看当前会话与历史累计 Token 与缓存命中率（别名 /cost）"),
    ("/status", "查看当前工作区、模型端点、密钥与运行状态"),
    ("/memory", "查看或写入长期记忆（/memory [add|user <内容>]）"),
    ("/skills", "列出全部内置与用户技能（/<技能名> 可本轮热注入）"),
    ("/undo", "基于检查点撤销上一轮对话"),
    ("/retry", "回退上一轮对话并重新执行原提问"),
    ("/stop", "取消当前正在执行的轮次"),
    ("/help", "显示全部斜杠命令与快捷语法说明"),
    ("/exit", "退出交互式终端（别名 /quit）"),
)

_INIT_PROMPT_TEMPLATE = (
    "请分析当前工作区的项目结构、技术栈、主要模块、常用构建/测试/运行命令以及代码规范，"
    "并在工作区根目录创建或更新一份简洁实用的 `AGENTS.md` 文件，便于后续会话快速理解本项目。"
    "先浏览关键文件（如 README、pyproject.toml / package.json、目录结构等），再写入 `AGENTS.md`。"
)


def _build_help_text() -> str:
    lines = ["可用斜杠命令："]
    for cmd, desc in BUILTIN_SLASH_CATALOG:
        lines.append(f"  {cmd:<14} {desc}")
    lines.extend(
        [
            "",
            "快捷输入语法（终端 REPL）：",
            "  @<文件或目录>   快速引用项目文件/目录作为上下文（支持实时补全）",
            "  !<Shell命令>    直接执行本地命令并将输出带入下一轮对话上下文",
            "  /<技能名> [词]  本轮 Pin 注入指定技能并可选附带提示词",
        ]
    )
    return "\n".join(lines)


_HELP_TEXT = _build_help_text()


@dataclass(frozen=True, slots=True)
class SlashCommandResult:
    """Structured outcome returned by `handle_slash_command`."""

    handled: bool
    output: str = ""
    new_thread_id: str | None = None
    pinned_skills: list[str] | None = None
    forwarded_prompt: str | None = None
    clear_screen: bool = False


class CommandRuntimeProtocol(Protocol):
    """Runtime capabilities consumed by shared slash-command handlers."""

    config: LubanConfig
    session_archive: SessionArchive

    def rotate_session_thread(self, thread_id: str) -> str: ...
    def switch_model(self, model_spec: str) -> str: ...
    def set_approval_mode(self, mode: Any) -> str: ...
    def discover_skills(self) -> list[dict[str, str]]: ...
    def cancel_turn(self, thread_id: str) -> bool: ...
    def current_model_name(self) -> str: ...
    async def compress_thread(self, thread_id: str, *, focus: str | None = None) -> str: ...
    async def undo_last_turn(self, thread_id: str) -> str: ...
    async def retry_last_turn(self, thread_id: str) -> tuple[str, str | None]: ...


def list_resumable_sessions(archive: SessionArchive, limit: int = 10) -> list[Any]:
    """Return up to *limit* most recent non-cron archived sessions deduplicated by `thread_id`."""
    raw = archive.browse_sessions(limit=limit * 4, include_cron=False)
    seen_threads: set[str] = set()
    unique = []
    for sess in raw:
        if sess.thread_id in seen_threads:
            continue
        seen_threads.add(sess.thread_id)
        unique.append(sess)
        if len(unique) >= limit:
            break
    return unique


async def _cmd_resume(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    sessions = list_resumable_sessions(runtime.session_archive, limit=10)
    if not sessions:
        return SlashCommandResult(handled=True, output="暂无可恢复的历史会话。")

    if not arg:
        lines = [
            "最近可恢复的会话（输入 /resume <序号>、/resume last 或 /resume <thread_id> 恢复）："
        ]
        for idx, sess in enumerate(sessions, 1):
            marker = " (当前)" if sess.thread_id == thread_id else ""
            stamp = (sess.started_at or "")[:16].replace("T", " ")
            title = (sess.title or "").replace("\n", " ").strip()
            if len(title) > 48:
                title = f"{title[:45]}..."
            title_part = f" | {title}" if title else ""
            lines.append(
                f"  [{idx}] {sess.thread_id}{marker} | {sess.message_count} 条消息 | "
                f"{sess.model or '-'} | {stamp}{title_part}"
            )
        return SlashCommandResult(handled=True, output="\n".join(lines))

    needle = arg.strip()
    target = None
    if needle.lower() == "last":
        target = next((s for s in sessions if s.thread_id != thread_id), sessions[0])
    elif needle.isdigit():
        idx = int(needle)
        if 1 <= idx <= len(sessions):
            target = sessions[idx - 1]
        else:
            return SlashCommandResult(
                handled=True,
                output=f"无效序号 {idx}，请输入 1 ~ {len(sessions)} 之间的数字。",
            )
    else:
        for sess in sessions:
            if (
                sess.thread_id == needle
                or sess.session_id == needle
                or sess.thread_id.startswith(needle)
                or sess.session_id.startswith(needle)
            ):
                target = sess
                break

    if target is None:
        return SlashCommandResult(
            handled=True,
            output=f"未找到匹配 '{needle}' 的历史会话。输入 /resume 查看可恢复列表。",
        )

    title_hint = f"（{target.title[:40]}）" if target.title else ""
    return SlashCommandResult(
        handled=True,
        output=(
            f"已恢复会话线程：{target.thread_id}{title_hint}，"
            f"共 {target.message_count} 条归档消息，可直接继续对话。"
        ),
        new_thread_id=target.thread_id,
    )


async def _cmd_new(runtime: CommandRuntimeProtocol, thread_id: str, arg: str) -> SlashCommandResult:
    del arg
    new_tid = runtime.rotate_session_thread(thread_id)
    return SlashCommandResult(
        handled=True,
        output=f"已开启新会话线程：{new_tid}",
        new_thread_id=new_tid,
    )


async def _cmd_clear(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    new_tid = runtime.rotate_session_thread(thread_id)
    return SlashCommandResult(
        handled=True,
        output=f"已清空上下文并开启新会话线程：{new_tid}",
        new_thread_id=new_tid,
        clear_screen=True,
    )


async def _cmd_init(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del runtime, thread_id
    prompt = _INIT_PROMPT_TEMPLATE
    if arg:
        prompt += f"\n\n额外要求：{arg}"
    return SlashCommandResult(
        handled=True,
        output="正在分析当前工作区并生成/更新 AGENTS.md…",
        forwarded_prompt=prompt,
    )


async def _cmd_review(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id
    if not runtime.config.toolsets.subagents_enabled:
        return SlashCommandResult(
            handled=True,
            output=(
                "当前未启用子代理，无法调用独立只读 `reviewer` 评审器。"
                "请先在 `~/.luban/config.yaml` 中设置 `toolsets.subagents_enabled: true`"
                "（或在 Web「⚙ 设置 → 运行与安全」中启用子代理）后重试。"
            ),
        )
    focus_clause = f"\n\n本次重点审查目标：{arg}" if arg else ""
    prompt = (
        '请立即调用隔离只读子代理 `reviewer`（`subagent_type="reviewer"`），'
        "在全新独立上下文中使用 `git_inspect` 与只读文件工具审查当前工作区的未提交变更与相关代码，"
        "按 Rubric 输出明确结论（`PASS` / `REVISE` / `UNCERTAIN`）、阻塞性缺陷（含 `file:line` 证据）"
        "及非阻塞优化建议，不要修改任何文件，并将评审结果直接呈现给用户。"
        f"{focus_clause}"
    )
    return SlashCommandResult(
        handled=True,
        output="正在委派独立只读评审器 `reviewer` 审查当前工作区变更…",
        forwarded_prompt=prompt,
    )


async def _cmd_model(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id
    if not arg:
        fallbacks = ", ".join(runtime.config.model.fallbacks) or "无"
        base_url = runtime.config.model.base_url or "官方默认"
        return SlashCommandResult(
            handled=True,
            output=(
                f"当前模型：{runtime.current_model_name()}\n"
                f"API 端点：{base_url}\n"
                f"降级链：{fallbacks}\n"
                "提示：输入 `/model <provider:model>` 可直接切换。"
            ),
        )
    return SlashCommandResult(handled=True, output=runtime.switch_model(arg))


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
    focus = arg.strip() or None
    if focus:
        return SlashCommandResult(
            handled=True, output=await runtime.compress_thread(thread_id, focus=focus)
        )
    return SlashCommandResult(handled=True, output=await runtime.compress_thread(thread_id))


def _format_cache_rate(input_tokens: int, cache_read_tokens: int) -> str:
    if input_tokens <= 0:
        return "0%"
    return f"{min(100.0, (cache_read_tokens / input_tokens) * 100):.1f}%"


async def _cmd_usage(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    active = runtime.session_archive.get_active_session_for_thread(thread_id)
    lines: list[str] = []
    if active is not None:
        seg = runtime.session_archive.get_usage_totals(active.session_id)
        rate = _format_cache_rate(seg.input_tokens, seg.cache_read_tokens)
        lines.append(
            f"当前会话（{active.session_id[:8]}）："
            f"输入={seg.input_tokens}，输出={seg.output_tokens}，"
            f"缓存命中={seg.cache_read_tokens} ({rate})，工具调用={seg.tool_calls}"
        )
    else:
        lines.append("当前会话：暂无已归档轮次。")
    totals = runtime.session_archive.get_usage_totals()
    total_rate = _format_cache_rate(totals.input_tokens, totals.cache_read_tokens)
    lines.append(
        f"历史归档总计（共 {totals.session_count} 段）："
        f"输入={totals.input_tokens}，输出={totals.output_tokens}，"
        f"缓存命中={totals.cache_read_tokens} ({total_rate})，工具调用={totals.tool_calls}"
    )
    return SlashCommandResult(handled=True, output="\n".join(lines))


async def _cmd_context(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    inspect_fn = getattr(runtime, "inspect_context", None)
    if inspect_fn is None:
        return SlashCommandResult(handled=True, output="当前运行时暂不支持上下文拆解。")
    info: dict[str, Any] = await inspect_fn(thread_id)
    active = runtime.session_archive.get_active_session_for_thread(thread_id)
    cache_line = "暂无"
    if active is not None:
        seg = runtime.session_archive.get_usage_totals(active.session_id)
        rate = _format_cache_rate(seg.input_tokens, seg.cache_read_tokens)
        cache_line = f"{seg.cache_read_tokens} / {seg.input_tokens} ({rate})"
    pinned_str = ", ".join(info["pinned_skills"]) if info["pinned_skills"] else "无"
    summary_tag = "是" if info["has_summary"] else "否"
    lines = [
        f"上下文拆解（thread={info['thread_id']}）：",
        f"  对话消息：{info['effective_messages']} 条有效 / {info['total_messages']} 条总计（已压缩摘要：{summary_tag}）",
        f"  估算 Token：约 {info['approx_tokens']} tokens（自动压缩阈值：{int(info['auto_compact_threshold'] * 100)}%）",
        f"  Prompt Cache 命中：{cache_line}",
        f"  项目记忆 (MEMORY.md)：{info['memory_entries']} 条，{info['memory_chars']} / {info['memory_limit']} 字符",
        f"  用户画像 (USER.md)：{info['user_entries']} 条，{info['user_chars']} / {info['user_limit']} 字符",
        f"  技能索引：{info['skills_count']} 个可用（本会话已 Pin：{pinned_str}）",
    ]
    return SlashCommandResult(handled=True, output="\n".join(lines))


async def _cmd_status(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del arg
    try:
        pkg_ver = version("luban")
    except PackageNotFoundError:
        pkg_ver = "dev"
    cfg = runtime.config
    api_env = cfg.model.api_key_env or ""
    key_ready = bool(api_env and os.environ.get(api_env))
    key_status = f"已就绪 ({api_env})" if key_ready else f"未检测到 ({api_env or '未配置'})"
    workspace = getattr(runtime, "workspace_dir", None)
    ws_str = str(workspace) if isinstance(workspace, Path) else "-"
    bundle = getattr(runtime, "bundle", None)
    approval_mode = (
        bundle.approval_policy.approval_mode if bundle is not None else cfg.security.approval_mode
    )
    extra_tools = getattr(runtime, "_extra_tools", ())
    skills_count = len(runtime.discover_skills())
    lines = [
        f"Luban 版本：{pkg_ver}",
        f"当前线程：{thread_id}",
        f"工作区路径：{ws_str}",
        f"当前模型：{runtime.current_model_name()}",
        f"API 端点：{cfg.model.base_url or '官方默认'}",
        f"API 密钥：{key_status}",
        f"安全审批：{approval_mode}",
        f"已启用 Toolsets：{', '.join(cfg.toolsets.enabled) or '无'}（MCP 工具：{len(extra_tools)} 个）",
        f"可用技能：{skills_count} 个",
    ]
    return SlashCommandResult(handled=True, output="\n".join(lines))


async def _cmd_memory(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id
    bundle = getattr(runtime, "bundle", None)
    if bundle is None or not hasattr(bundle, "memory_store"):
        return SlashCommandResult(handled=True, output="当前运行时未挂载记忆存储。")
    store = bundle.memory_store
    stripped = arg.strip()
    if stripped and not stripped.lower().startswith("show"):
        parts = stripped.split(None, 1)
        action = parts[0].lower()
        body = parts[1].strip() if len(parts) > 1 else ""
        if action in {"add", "project", "memory"} and body:
            res = store.add("memory", body)
            if not res.success:
                return SlashCommandResult(handled=True, output=f"写入失败：{res.error}")
            return SlashCommandResult(
                handled=True,
                output=f"已写入 MEMORY.md（{res.char_count}/{res.char_limit} 字符）。提示：/new 后注入新会话系统提示词。",
            )
        if action == "user" and body:
            res = store.add("user", body)
            if not res.success:
                return SlashCommandResult(handled=True, output=f"写入失败：{res.error}")
            return SlashCommandResult(
                handled=True,
                output=f"已写入 USER.md（{res.char_count}/{res.char_limit} 字符）。提示：/new 后注入新会话系统提示词。",
            )
        return SlashCommandResult(
            handled=True,
            output="用法：/memory（查看记忆） | /memory add <项目笔记> | /memory user <用户偏好>",
        )

    mem_entries = store.read_entries("memory")
    user_entries = store.read_entries("user")
    mem_chars = len("\n".join(mem_entries))
    user_chars = len("\n".join(user_entries))
    lines = [
        f"MEMORY.md（{mem_chars}/{runtime.config.memory.memory_char_limit} 字符，共 {len(mem_entries)} 条）："
    ]
    if mem_entries:
        lines.extend(f"  - {entry}" for entry in mem_entries)
    else:
        lines.append("  （空）")
    lines.append(
        f"USER.md（{user_chars}/{runtime.config.memory.user_char_limit} 字符，共 {len(user_entries)} 条）："
    )
    if user_entries:
        lines.extend(f"  - {entry}" for entry in user_entries)
    else:
        lines.append("  （空）")
    lines.append("\n提示：`/memory add <内容>` 写入项目记忆，`/memory user <内容>` 写入用户偏好。")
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


_APPROVAL_MODE_ALIASES: dict[str, str] = {
    "prompt": "prompt",
    "ask": "prompt",
    "高危审批": "prompt",
    "deny_dangerous": "deny_dangerous",
    "deny": "deny_dangerous",
    "高危拦截": "deny_dangerous",
    "auto_allow": "auto_allow",
    "yolo": "auto_allow",
    "allow": "auto_allow",
    "全部放行": "auto_allow",
}

_APPROVAL_MODE_LABELS: dict[str, str] = {
    "prompt": "高危审批 (prompt)",
    "deny_dangerous": "高危拦截 (deny_dangerous)",
    "auto_allow": "全部放行 (auto_allow)",
}


async def _cmd_mode(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del thread_id
    bundle = getattr(runtime, "bundle", None)
    current = (
        bundle.approval_policy.approval_mode
        if bundle is not None
        else runtime.config.security.approval_mode
    )
    if not arg:
        return SlashCommandResult(
            handled=True,
            output=(
                f"当前安全策略：{_APPROVAL_MODE_LABELS.get(current, current)}\n"
                "可用模式：`/mode prompt`（高危审批） | `/mode deny_dangerous`（高危拦截） | `/mode auto_allow`（全部放行）"
            ),
        )
    target = _APPROVAL_MODE_ALIASES.get(arg.strip().lower()) or _APPROVAL_MODE_ALIASES.get(
        arg.strip()
    )
    if target is None:
        return SlashCommandResult(
            handled=True,
            output=(
                f"不支持的模式：{arg}\n"
                "可选：prompt（高危审批） / deny_dangerous（高危拦截） / auto_allow（全部放行，别名 yolo）"
            ),
        )
    applied = runtime.set_approval_mode(target)
    return SlashCommandResult(
        handled=True,
        output=f"已切换安全策略：{_APPROVAL_MODE_LABELS.get(applied, applied)}",
    )


async def _cmd_help(
    runtime: CommandRuntimeProtocol, thread_id: str, arg: str
) -> SlashCommandResult:
    del runtime, thread_id, arg
    return SlashCommandResult(handled=True, output=_HELP_TEXT)


_CommandFn = Callable[[CommandRuntimeProtocol, str, str], Awaitable[SlashCommandResult]]

_BUILTIN_COMMANDS: dict[str, _CommandFn] = {
    "init": _cmd_init,
    "review": _cmd_review,
    "clear": _cmd_clear,
    "new": _cmd_new,
    "reset": _cmd_new,
    "resume": _cmd_resume,
    "sessions": _cmd_resume,
    "mode": _cmd_mode,
    "security": _cmd_mode,
    "model": _cmd_model,
    "models": _cmd_model,
    "skills": _cmd_skills,
    "compress": _cmd_compress,
    "compact": _cmd_compress,
    "context": _cmd_context,
    "usage": _cmd_usage,
    "cost": _cmd_usage,
    "status": _cmd_status,
    "memory": _cmd_memory,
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


__all__ = [
    "BUILTIN_SLASH_CATALOG",
    "CommandRuntimeProtocol",
    "SlashCommandResult",
    "dispatch_slash_command",
    "list_resumable_sessions",
]
