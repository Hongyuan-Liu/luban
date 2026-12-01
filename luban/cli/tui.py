"""Claude Code / AGY-style Rich + Prompt Toolkit terminal UI for `luban`."""

from __future__ import annotations

import html
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from prompt_toolkit import Application, PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import HTML, StyleAndTextTuples
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.styles import Style
from rich.box import ROUNDED
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown
from rich.markup import escape as escape_markup
from rich.panel import Panel
from rich.rule import Rule
from rich.spinner import Spinner
from rich.text import Text

from luban.cli.input_expander import list_workspace_paths
from luban.runtime import ApprovalDecision, ApprovalRequired
from luban.runtime.commands import BUILTIN_SLASH_CATALOG

_BUILTIN_SLASH_ITEMS: tuple[tuple[str, str], ...] = BUILTIN_SLASH_CATALOG

_LUBAN_VERSION = "0.1.0"

# Crisp ANSI-Shadow wordmark (Gemini CLI / AGY style)
_LUBAN_WORDMARK: tuple[str, ...] = (
    "██╗     ██╗   ██╗██████╗  █████╗ ███╗   ██╗",
    "██║     ██║   ██║██╔══██╗██╔══██╗████╗  ██║",
    "██║     ██║   ██║██████╔╝███████║██╔██╗ ██║",
    "██║     ██║   ██║██╔══██╗██╔══██║██║╚██╗██║",
    "███████╗╚██████╔╝██████╔╝██║  ██║██║ ╚████║",
    "╚══════╝ ╚═════╝ ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝",
)

# Smooth horizontal truecolor gradient stops (ice-white -> sky -> periwinkle)
_GRADIENT_STOPS: tuple[tuple[int, int, int], ...] = (
    (226, 232, 240),  # #e2e8f0
    (125, 211, 252),  # #7dd3fc
    (129, 140, 248),  # #818cf8
)
_SHADOW_CHARS = frozenset("╔╗╚╝═║")


def _lerp_rgb(t: float) -> str:
    t = max(0.0, min(1.0, t))
    n = len(_GRADIENT_STOPS) - 1
    scaled = t * n
    idx = min(int(scaled), n - 1)
    frac = scaled - idx
    r1, g1, b1 = _GRADIENT_STOPS[idx]
    r2, g2, b2 = _GRADIENT_STOPS[idx + 1]
    r = int(r1 + (r2 - r1) * frac)
    g = int(g1 + (g2 - g1) * frac)
    b = int(b1 + (b2 - b1) * frac)
    return f"#{r:02x}{g:02x}{b:02x}"


def _build_wordmark() -> Text:
    """Render the 3D-shaded gradient `LUBAN` wordmark."""
    width = max(len(line) for line in _LUBAN_WORDMARK)
    out = Text()
    for row_idx, line in enumerate(_LUBAN_WORDMARK):
        out.append("  ")
        for col_idx, ch in enumerate(line):
            if ch == " ":
                out.append(" ")
            elif ch in _SHADOW_CHARS:
                out.append(ch, style="#475569")
            else:
                out.append(ch, style=f"bold {_lerp_rgb(col_idx / max(1, width - 1))}")
        if row_idx == len(_LUBAN_WORDMARK) - 2:
            out.append(f"  v{_LUBAN_VERSION}", style="dim #64748b")
        if row_idx < len(_LUBAN_WORDMARK) - 1:
            out.append("\n")
    return out


_STOP_REASON_LABELS: dict[str, str] = {
    "circuit_breaker": "已熔断",
    "max_iterations": "步数上限",
    "timeout": "已超时",
    "cancelled": "已停止",
}

_MODE_META: dict[str, tuple[str, str, str]] = {
    "prompt": ("高危审批", "高危命令暂停确认（CLI 默认）", "mode-prompt"),
    "deny_dangerous": ("高危拦截", "自动拒绝高危命令，不弹窗", "mode-deny"),
    "auto_allow": ("全部放行", "跳过拦截直接执行（谨慎）", "mode-allow"),
}
_MODE_ORDER: tuple[str, ...] = ("prompt", "deny_dangerous", "auto_allow")

_PROMPT_STYLE = Style.from_dict(
    {
        "prompt-glyph": "bold #f8fafc",
        "prompt-placeholder": "#475569",
        "bottom-toolbar": "bg:#111318 #94a3b8",
        "bottom-toolbar.brand": "bg:#111318 bold #f8fafc",
        "bottom-toolbar.model": "bg:#111318 bold #e2e8f0",
        "bottom-toolbar.dim": "bg:#111318 #64748b",
        "bottom-toolbar.key": "bold #e2e8f0",
        "mode-prompt": "bg:#111318 bold #10b981",
        "mode-deny": "bg:#111318 bold #f59e0b",
        "mode-allow": "bg:#111318 bold #ef4444",
        "completion-menu": "bg:#161922 #cbd5e1",
        "completion-menu.completion.current": "bg:#272d3d #f8fafc bold",
        "completion-menu.meta.completion": "bg:#161922 #64748b",
        "completion-menu.meta.completion.current": "bg:#272d3d #cbd5e1",
        "picker-title": "bold #f8fafc",
        "picker-hint": "#64748b",
        "picker-item": "#cbd5e1",
        "picker-meta": "#64748b",
        "picker-selected": "bg:#272d3d #f8fafc bold",
        "picker-selected-meta": "bg:#272d3d #cbd5e1",
    }
)


def _detect_git_branch(workspace_dir: Path) -> str | None:
    """Read the current git branch name from `.git/HEAD` without spawning a subprocess."""
    try:
        resolved = workspace_dir.resolve()
        for candidate in (resolved, *resolved.parents):
            dot_git = candidate / ".git"
            if dot_git.is_dir():
                head = (dot_git / "HEAD").read_text(encoding="utf-8", errors="ignore").strip()
                if head.startswith("ref: refs/heads/"):
                    return head.removeprefix("ref: refs/heads/")
                return head[:8] if head else None
            if dot_git.is_file():
                line = dot_git.read_text(encoding="utf-8", errors="ignore").strip()
                if line.startswith("gitdir:"):
                    gitdir = (candidate / line.removeprefix("gitdir:").strip()).resolve()
                    head_file = gitdir / "HEAD"
                    if head_file.is_file():
                        head = head_file.read_text(encoding="utf-8", errors="ignore").strip()
                        if head.startswith("ref: refs/heads/"):
                            return head.removeprefix("ref: refs/heads/")
                        return head[:8] if head else None
                break
    except OSError:
        return None
    return None


def _format_latency(ms: int) -> str:
    if ms <= 0:
        return ""
    if ms < 1000:
        return f"{ms}ms"
    return f"{ms / 1000:.1f}s"


def _shorten_path(path: Path) -> str:
    try:
        rel = path.resolve().relative_to(Path.home().resolve())
        return f"~/{rel.as_posix()}"
    except ValueError:
        return str(path)


def _format_num(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _format_args_compact(args: dict[str, Any]) -> str:
    if not args:
        return ""
    parts: list[str] = []
    for k, v in args.items():
        val = repr(v)
        if len(val) > 52:
            val = val[:49] + "..."
        parts.append(f"{k}={val}")
    joined = ", ".join(parts)
    return joined if len(joined) <= 100 else f"{joined[:97]}..."


class LubanSlashCompleter(Completer):
    """Live `/` slash-command, skill, and `@file/@dir` workspace completer."""

    def __init__(
        self,
        get_skills: Callable[[], list[dict[str, str]]],
        workspace_dir: Path | None = None,
    ) -> None:
        self._get_skills = get_skills
        self._workspace_dir = workspace_dir
        self._path_cache: list[tuple[str, bool]] = []
        self._path_cache_ts: float = 0.0

    def _get_workspace_paths(self) -> list[tuple[str, bool]]:
        if self._workspace_dir is None:
            return []
        now = time.monotonic()
        if now - self._path_cache_ts > 3.0 or not self._path_cache:
            self._path_cache = list_workspace_paths(self._workspace_dir)
            self._path_cache_ts = now
        return self._path_cache

    def get_completions(
        self,
        document: Document,
        complete_event: Any,
    ) -> Iterable[Completion]:
        del complete_event
        text = document.text_before_cursor
        if text.startswith("/") and " " not in text:
            needle = text.lower()
            items: list[tuple[str, str]] = list(_BUILTIN_SLASH_ITEMS)
            for sk in self._get_skills():
                name = sk.get("name", "")
                if name:
                    desc = (sk.get("description") or "").strip()[:56]
                    items.append((f"/{name}", f"[技能] {desc}"))
            for cmd, desc in items:
                if cmd.lower().startswith(needle):
                    yield Completion(
                        cmd,
                        start_position=-len(text),
                        display=cmd,
                        display_meta=desc,
                    )
            return

        # `@file` / `@dir` completion at start of line or after whitespace
        at_pos = text.rfind("@")
        if at_pos >= 0 and (at_pos == 0 or text[at_pos - 1].isspace()):
            query = text[at_pos + 1 :]
            if " " in query:
                return
            q_lower = query.lower()
            shown = 0
            for rel_path, is_dir in self._get_workspace_paths():
                if q_lower and q_lower not in rel_path.lower():
                    continue
                token = f"@{rel_path}"
                yield Completion(
                    token,
                    start_position=-(len(query) + 1),
                    display=token,
                    display_meta="📁 目录" if is_dir else "📄 文件",
                )
                shown += 1
                if shown >= 25:
                    break


class TerminalUI:
    """Rich + Prompt Toolkit Claude Code / AGY-style terminal workbench."""

    def __init__(
        self,
        *,
        history_file: Path,
        workspace_dir: Path,
        get_status: Callable[[], dict[str, Any]],
        get_skills: Callable[[], list[dict[str, str]]],
        on_cycle_mode: Callable[[], str] | None = None,
    ) -> None:
        self.console = Console()
        self._workspace_dir = workspace_dir
        self._workspace_label = _shorten_path(workspace_dir)
        self._git_branch = _detect_git_branch(workspace_dir)
        self._get_status = get_status
        self._get_skills = get_skills
        self._on_cycle_mode = on_cycle_mode
        history_file.parent.mkdir(parents=True, exist_ok=True)
        kb = KeyBindings()

        @kb.add("enter", filter=Condition(lambda: not self._session.default_buffer.text.strip()))
        def _ignore_empty_enter(event: Any) -> None:
            del event

        @kb.add("s-tab")
        def _cycle_approval_mode(event: Any) -> None:
            if self._on_cycle_mode is not None:
                self._on_cycle_mode()
                event.app.invalidate()

        self._session: PromptSession[str] = PromptSession(
            history=FileHistory(str(history_file)),
            completer=LubanSlashCompleter(get_skills, workspace_dir=workspace_dir),
            complete_while_typing=True,
            key_bindings=kb,
            style=_PROMPT_STYLE,
            bottom_toolbar=self._render_toolbar,
        )
        self._live: Live | None = None
        self._stream_buf: list[str] = []
        self._active_tools: dict[str, tuple[str, str, float]] = {}

    def _render_toolbar(self) -> HTML:
        st = self._get_status()
        model = str(st.get("model", "-"))
        mode = str(st.get("approval_mode", "prompt"))
        mode_label, _, mode_cls = _MODE_META.get(mode, (mode, "", "mode-prompt"))
        mode_icon = "⚡" if mode == "auto_allow" else "🛡"
        in_tok = _format_num(int(st.get("input_tokens", 0)))
        out_tok = _format_num(int(st.get("output_tokens", 0)))
        branch_part = ""
        if self._git_branch:
            br = self._git_branch if len(self._git_branch) <= 22 else f"{self._git_branch[:19]}..."
            branch_part = f" ({br})"
        return HTML(
            f" <{mode_cls}>{mode_icon} {html.escape(mode_label)}</{mode_cls}>"
            f" <bottom-toolbar.dim>(Shift+Tab)</bottom-toolbar.dim>"
            f"  │  <bottom-toolbar.model>{html.escape(model)}</bottom-toolbar.model>"
            f"  │  {html.escape(self._workspace_label)}{html.escape(branch_part)}"
            f"  │  <bottom-toolbar.dim>↑{in_tok} ↓{out_tok}</bottom-toolbar.dim> "
        )

    def render_banner(self) -> None:
        """Print the pure gradient wordmark; hints live in input placeholder and status bar."""
        self.console.print()
        if self.console.width >= 56:
            self.console.print(_build_wordmark())
        else:
            compact = Text("  ✦ LUBAN", style="bold #7dd3fc")
            compact.append(f"  v{_LUBAN_VERSION}", style="dim #64748b")
            self.console.print(compact)

    def clear_screen(self) -> None:
        self.console.clear()
        self.render_banner()

    async def prompt_user(self) -> str:
        """Display the framed `❯` prompt with live `/` autocomplete and history."""
        self.console.print(Rule(style="#1e293b"))
        return await self._session.prompt_async(
            HTML("<prompt-glyph>❯ </prompt-glyph>"),
            placeholder=HTML(
                "<prompt-placeholder>输入消息，或 / 命令 · @ 引用文件 · ! 执行 Shell</prompt-placeholder>"
            ),
        )

    def start_turn(self) -> None:
        """Start the animated thinking spinner before the first delta or tool call."""
        self._stream_buf.clear()
        self._active_tools.clear()
        self._start_live(
            Spinner("dots", text=Text(" 思考中...", style="dim #94a3b8"), style="#cbd5e1")
        )

    def _start_live(self, renderable: Any) -> None:
        self.stop_live()
        self._live = Live(
            renderable,
            console=self.console,
            refresh_per_second=12,
            transient=True,
        )
        self._live.start()

    def stop_live(self) -> None:
        if self._live is not None:
            self._live.stop()
            self._live = None

    def flush_stream_markdown(self) -> None:
        """Commit any buffered streamed Markdown to the scrollback."""
        self.stop_live()
        text = "".join(self._stream_buf).strip()
        self._stream_buf.clear()
        if text:
            self.console.print(Markdown(text))

    def on_text_delta(self, delta: str) -> None:
        self._stream_buf.append(delta)
        rendered = Markdown("".join(self._stream_buf))
        if self._live is None:
            self._live = Live(
                rendered,
                console=self.console,
                refresh_per_second=12,
                transient=True,
            )
            self._live.start()
        else:
            self._live.update(rendered)

    def on_tool_start(self, call_id: str, name: str, args: dict[str, Any]) -> None:
        self.flush_stream_markdown()
        compact = _format_args_compact(args)
        key = call_id or f"{name}:{len(self._active_tools)}"
        self._active_tools[key] = (name, compact, time.monotonic())
        label = Text()
        label.append(" ● ", style="bold #cbd5e1")
        label.append(name, style="bold #f8fafc")
        if compact:
            label.append(f"  {compact}", style="dim #94a3b8")
        self._start_live(Spinner("dots", text=label, style="#cbd5e1"))

    def on_tool_result(self, call_id: str, name: str, content: str) -> None:
        self.stop_live()
        meta = self._active_tools.pop(call_id, None)
        if meta is None:
            for k in list(self._active_tools):
                if self._active_tools[k][0] == name:
                    meta = self._active_tools.pop(k)
                    break
        elapsed = f"{time.monotonic() - meta[2]:.2f}s" if meta else ""
        compact_args = meta[1] if meta else ""
        preview = " ".join(content.strip().splitlines())
        if len(preview) > 110:
            preview = preview[:107] + "..."

        line = Text()
        line.append("  ✓ ", style="bold #22c55e")
        line.append(name, style="bold #cbd5e1")
        if compact_args:
            line.append(f"  {compact_args}", style="dim #94a3b8")
        if elapsed:
            line.append(f"  ({elapsed})", style="dim #64748b")
        self.console.print(line)
        if preview:
            self.console.print(Text(f"    └ {preview}", style="dim #64748b"))

    def on_status(self, message: str) -> None:
        self.flush_stream_markdown()
        self.console.print(Text(f"  ℹ {message}", style="#38bdf8"))

    def on_turn_completed(
        self,
        final_text: str,
        *,
        latency_ms: int = 0,
        tool_calls: int = 0,
        stop_reason: str = "completed",
    ) -> None:
        if self._stream_buf:
            self.flush_stream_markdown()
        else:
            self.stop_live()
            if final_text.strip():
                self.console.print(Markdown(final_text.strip()))

        meta_parts: list[str] = []
        lat_str = _format_latency(latency_ms)
        if lat_str:
            meta_parts.append(lat_str)
        if tool_calls > 0:
            meta_parts.append(f"{tool_calls} tools")
        stop_label = _STOP_REASON_LABELS.get(stop_reason, "")
        if stop_label:
            meta_parts.append(stop_label)
        if meta_parts:
            footer = Text(f"  ─ {' · '.join(meta_parts)}", style="dim #64748b")
            self.console.print(footer)

    def on_error(self, message: str) -> None:
        self.flush_stream_markdown()
        self.console.print(
            Panel(
                Text(message, style="#fca5a5"),
                title="[bold #ef4444]✗ 错误[/]",
                border_style="#ef4444",
                box=ROUNDED,
                padding=(0, 1),
            )
        )

    def print_command_output(self, output: str) -> None:
        self.console.print(
            Panel(
                Text(output.strip(), style="#e2e8f0"),
                border_style="#334155",
                box=ROUNDED,
                padding=(0, 2),
            )
        )

    def render_shell_result(self, command: str, exit_code: int, output: str) -> None:
        """Render the result of a `!command` local shell execution."""
        ok = exit_code == 0
        border = "#22c55e" if ok else "#ef4444"
        status_tag = f"[bold {border}]exit {exit_code}[/]"
        body = Text(output if output else "(无输出)", style="#cbd5e1" if output else "dim #64748b")
        self.console.print(
            Panel(
                body,
                title=f"[bold #f8fafc]$ {escape_markup(command)}[/]  {status_tag}",
                subtitle="[dim]输出已带入下一轮对话上下文[/]",
                border_style=border,
                box=ROUNDED,
                padding=(0, 2),
            )
        )

    async def select_approval_mode(self, *, current_mode: str) -> str | None:
        """Open an inline arrow-key picker for Shell approval mode."""
        selected_idx = _MODE_ORDER.index(current_mode) if current_mode in _MODE_ORDER else 0

        def _render_picker() -> StyleAndTextTuples:
            fragments: StyleAndTextTuples = [
                ("class:picker-title", "  🛡 切换 Shell 安全策略  "),
                (
                    "class:picker-hint",
                    "(↑/↓ 选择 · Enter 生效 · Esc/q 取消 · 输入框按 Shift+Tab 亦可快切)\n\n",
                ),
            ]
            for idx, mode_key in enumerate(_MODE_ORDER):
                label, desc, _ = _MODE_META[mode_key]
                is_sel = idx == selected_idx
                prefix = "  ❯ " if is_sel else "    "
                cur_tag = " (当前)" if mode_key == current_mode else ""
                primary = f"{prefix}{label}{cur_tag}"
                meta = f"  [{mode_key} · {desc}]\n"
                if is_sel:
                    fragments.append(("class:picker-selected", primary))
                    fragments.append(("class:picker-selected-meta", meta))
                else:
                    fragments.append(("class:picker-item", primary))
                    fragments.append(("class:picker-meta", meta))
            return fragments

        kb = KeyBindings()

        @kb.add("up")
        @kb.add("k")
        def _up(event: Any) -> None:
            nonlocal selected_idx
            del event
            selected_idx = (selected_idx - 1) % len(_MODE_ORDER)

        @kb.add("down")
        @kb.add("j")
        def _down(event: Any) -> None:
            nonlocal selected_idx
            del event
            selected_idx = (selected_idx + 1) % len(_MODE_ORDER)

        @kb.add("enter")
        def _confirm(event: Any) -> None:
            event.app.exit(result=_MODE_ORDER[selected_idx])

        @kb.add("escape")
        @kb.add("q")
        @kb.add("c-c")
        @kb.add("c-d")
        def _cancel(event: Any) -> None:
            event.app.exit(result=None)

        body = Window(
            content=FormattedTextControl(_render_picker),
            dont_extend_height=True,
        )
        app: Application[Any] = Application(
            layout=Layout(HSplit([body])),
            key_bindings=kb,
            style=_PROMPT_STYLE,
            full_screen=False,
            erase_when_done=True,
        )
        return await app.run_async()

    async def select_model(
        self,
        items: list[dict[str, Any]],
        *,
        current_spec: str,
    ) -> dict[str, Any] | None:
        """Open an inline arrow-key model picker and return the chosen provider+model dict."""
        if not items:
            return None

        selected_idx = 0
        for idx, item in enumerate(items):
            if item["spec"] == current_spec:
                selected_idx = idx
                break

        def _render_picker() -> StyleAndTextTuples:
            fragments: StyleAndTextTuples = [
                ("class:picker-title", "  ✦ 选择模型  "),
                ("class:picker-hint", "(↑/↓ 选择 · Enter 热切换 · Esc/q 取消)\n\n"),
            ]
            for idx, item in enumerate(items):
                is_sel = idx == selected_idx
                prefix = "  ❯ " if is_sel else "    "
                cur_tag = " (当前)" if item["spec"] == current_spec else ""
                key_tag = "✓ 密钥就绪" if item["ready"] else "未配密钥"
                primary = f"{prefix}{item['model_id']}{cur_tag}"
                meta = f"  [{item['provider_name']} · {item['protocol']} · {key_tag}]\n"
                if is_sel:
                    fragments.append(("class:picker-selected", primary))
                    fragments.append(("class:picker-selected-meta", meta))
                else:
                    fragments.append(("class:picker-item", primary))
                    fragments.append(("class:picker-meta", meta))
            return fragments

        kb = KeyBindings()

        @kb.add("up")
        @kb.add("k")
        def _up(event: Any) -> None:
            nonlocal selected_idx
            del event
            selected_idx = (selected_idx - 1) % len(items)

        @kb.add("down")
        @kb.add("j")
        def _down(event: Any) -> None:
            nonlocal selected_idx
            del event
            selected_idx = (selected_idx + 1) % len(items)

        @kb.add("enter")
        def _confirm(event: Any) -> None:
            event.app.exit(result=items[selected_idx])

        @kb.add("escape")
        @kb.add("q")
        @kb.add("c-c")
        @kb.add("c-d")
        def _cancel(event: Any) -> None:
            event.app.exit(result=None)

        body = Window(
            content=FormattedTextControl(_render_picker),
            dont_extend_height=True,
        )
        app: Application[Any] = Application(
            layout=Layout(HSplit([body])),
            key_bindings=kb,
            style=_PROMPT_STYLE,
            full_screen=False,
            erase_when_done=True,
        )
        return await app.run_async()

    def print_goodbye(self, thread_id: str | None = None) -> None:
        self.console.print(Text("\n再见！会话历史已自动归档。", style="dim #94a3b8"))
        if thread_id:
            hint = Text()
            hint.append("恢复上次会话可用 ", style="dim #94a3b8")
            hint.append("luban -c", style="bold #f8fafc")
            hint.append("，或使用以下命令恢复当前会话：\n", style="dim #94a3b8")
            hint.append(f"  luban --resume {thread_id}", style="bold #cbd5e1")
            self.console.print(hint)

    async def select_session(
        self,
        sessions: list[tuple[Any, str]],
        *,
        current_thread_id: str,
    ) -> Any | None:
        """Open an inline arrow-key session picker and return the chosen `ArchivedSession`."""
        if not sessions:
            return None

        selected_idx = 0
        # Default highlight to the latest non-current session if available
        for idx, (sess, _) in enumerate(sessions):
            if sess.thread_id != current_thread_id:
                selected_idx = idx
                break

        def _render_picker() -> StyleAndTextTuples:
            fragments: StyleAndTextTuples = [
                ("class:picker-title", "  ✦ 选择要恢复的历史会话  "),
                ("class:picker-hint", "(↑/↓ 选择 · Enter 切入会话 · Esc/q 取消)\n\n"),
            ]
            for idx, (sess, label) in enumerate(sessions):
                is_sel = idx == selected_idx
                prefix = "  ❯ " if is_sel else "    "
                marker = " (当前)" if sess.thread_id == current_thread_id else ""
                stamp = (sess.started_at or "")[:16].replace("T", " ")
                title = label.replace("\n", " ").strip()
                if len(title) > 42:
                    title = f"{title[:39]}..."
                primary = f"{prefix}{title or sess.thread_id}{marker}"
                meta = f"  [{sess.thread_id} · {sess.message_count} 条 · {sess.model or '-'} · {stamp}]\n"
                if is_sel:
                    fragments.append(("class:picker-selected", primary))
                    fragments.append(("class:picker-selected-meta", meta))
                else:
                    fragments.append(("class:picker-item", primary))
                    fragments.append(("class:picker-meta", meta))
            return fragments

        kb = KeyBindings()

        @kb.add("up")
        @kb.add("k")
        def _up(event: Any) -> None:
            nonlocal selected_idx
            del event
            selected_idx = (selected_idx - 1) % len(sessions)

        @kb.add("down")
        @kb.add("j")
        def _down(event: Any) -> None:
            nonlocal selected_idx
            del event
            selected_idx = (selected_idx + 1) % len(sessions)

        @kb.add("enter")
        def _confirm(event: Any) -> None:
            event.app.exit(result=sessions[selected_idx][0])

        @kb.add("escape")
        @kb.add("q")
        @kb.add("c-c")
        @kb.add("c-d")
        def _cancel(event: Any) -> None:
            event.app.exit(result=None)

        body = Window(
            content=FormattedTextControl(_render_picker),
            dont_extend_height=True,
        )
        app: Application[Any] = Application(
            layout=Layout(HSplit([body])),
            key_bindings=kb,
            style=_PROMPT_STYLE,
            full_screen=False,
            erase_when_done=True,
        )
        return await app.run_async()

    def render_resumed_session(
        self,
        session: Any,
        messages: list[Any],
        *,
        preview_count: int = 6,
    ) -> None:
        """Render a resumed-session banner and recent message preview."""
        stamp = (session.started_at or "")[:16].replace("T", " ")
        title = (session.title or "").replace("\n", " ").strip()
        header = Text()
        header.append(f"线程: {session.thread_id}", style="bold #f8fafc")
        header.append(
            f"  ·  {session.message_count} 条消息  ·  {session.model or '-'}  ·  {stamp}",
            style="dim #94a3b8",
        )
        if title:
            header.append(f"\n标题: {title}", style="#e2e8f0")

        self.console.print(
            Panel(
                header,
                title="[bold #10b981]↺ 已切入历史会话[/]",
                border_style="#334155",
                box=ROUNDED,
                padding=(0, 2),
            )
        )

        visible = [
            m for m in messages if m.role in {"user", "assistant"} and (m.content or "").strip()
        ]
        if visible:
            recent = visible[-preview_count:]
            if len(visible) > preview_count:
                self.console.print(
                    Text(
                        f"  … 已省略前面 {len(visible) - preview_count} 条历史消息 …",
                        style="dim #64748b",
                    )
                )
            for msg in recent:
                snippet = " ".join(msg.content.strip().splitlines())
                if len(snippet) > 140:
                    snippet = f"{snippet[:137]}..."
                line = Text()
                if msg.role == "user":
                    line.append("  ❯ ", style="bold #f8fafc")
                    line.append(snippet, style="#e2e8f0")
                else:
                    line.append("  ◆ ", style="bold #10b981")
                    line.append(snippet, style="#94a3b8")
                self.console.print(line)

    async def prompt_approval(self, req: ApprovalRequired) -> ApprovalDecision:
        """Render a rich amber approval card for dangerous shell commands."""
        self.flush_stream_markdown()
        body = Text()
        body.append(f"$ {req.command}\n", style="bold #fde68a")
        if req.description and req.description.strip() != req.command:
            body.append(f"{req.description.strip()}\n", style="dim #cbd5e1")
        body.append(
            "\n[y] 本次允许   [s] 本会话允许   [a] 永久允许   [n] 拒绝   [e] 编辑命令",
            style="#94a3b8",
        )
        self.console.print(
            Panel(
                body,
                title="[bold #f59e0b]⚠ 高危命令审批[/]",
                border_style="#f59e0b",
                box=ROUNDED,
                padding=(0, 2),
            )
        )
        try:
            raw = await self._session.prompt_async(
                HTML("<prompt-glyph>审批 [y/s/a/n/e] ❯ </prompt-glyph>")
            )
        except (EOFError, KeyboardInterrupt):
            return ApprovalDecision(decision="reject", reason="用户取消审批。")

        choice = raw.strip().lower()
        if choice in {"y", "yes", "allow"}:
            return ApprovalDecision(decision="approve")
        if choice in {"s", "session"}:
            return ApprovalDecision(decision="approve_session")
        if choice in {"a", "always", "perm", "permanent"}:
            return ApprovalDecision(decision="approve_permanent")
        if choice in {"e", "edit"}:
            try:
                edited = (
                    await self._session.prompt_async(
                        HTML("<prompt-glyph>编辑命令 ❯ </prompt-glyph>"),
                        default=req.command,
                    )
                ).strip()
            except (EOFError, KeyboardInterrupt):
                return ApprovalDecision(decision="reject", reason="用户取消编辑。")
            if edited:
                return ApprovalDecision(decision="edit", edited_command=edited)
            return ApprovalDecision(decision="reject", reason="编辑后的命令为空。")
        return ApprovalDecision(decision="reject", reason="用户拒绝执行。")


__all__ = ["LubanSlashCompleter", "TerminalUI"]
