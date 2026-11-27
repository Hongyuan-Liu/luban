"""Claude Code / AGY-style Rich + Prompt Toolkit terminal UI for `dhermes`."""

from __future__ import annotations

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
from rich.panel import Panel
from rich.rule import Rule
from rich.spinner import Spinner
from rich.table import Table
from rich.text import Text

from luban.cli.input_expander import list_workspace_paths
from luban.runtime import ApprovalDecision, ApprovalRequired
from luban.runtime.commands import BUILTIN_SLASH_CATALOG

_BUILTIN_SLASH_ITEMS: tuple[tuple[str, str], ...] = BUILTIN_SLASH_CATALOG

_PROMPT_STYLE = Style.from_dict(
    {
        "prompt-glyph": "bold #818cf8",
        "bottom-toolbar": "bg:#141925 #94a3b8",
        "bottom-toolbar.key": "bold #c7d2fe",
        "completion-menu": "bg:#151b28 #e2e8f0",
        "completion-menu.completion.current": "bg:#4f46e5 #ffffff bold",
        "completion-menu.meta.completion": "bg:#151b28 #94a3b8",
        "completion-menu.meta.completion.current": "bg:#4f46e5 #e0e7ff",
        "picker-title": "bold #a5b4fc",
        "picker-hint": "#94a3b8",
        "picker-item": "#cbd5e1",
        "picker-meta": "#64748b",
        "picker-selected": "bg:#4f46e5 #ffffff bold",
        "picker-selected-meta": "bg:#4f46e5 #e0e7ff",
    }
)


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


class HermesSlashCompleter(Completer):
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
    ) -> None:
        self.console = Console()
        self._workspace_label = _shorten_path(workspace_dir)
        self._get_status = get_status
        self._get_skills = get_skills
        history_file.parent.mkdir(parents=True, exist_ok=True)
        kb = KeyBindings()

        @kb.add("enter", filter=Condition(lambda: not self._session.default_buffer.text.strip()))
        def _ignore_empty_enter(event: Any) -> None:
            del event

        self._session: PromptSession[str] = PromptSession(
            history=FileHistory(str(history_file)),
            completer=HermesSlashCompleter(get_skills, workspace_dir=workspace_dir),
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
        model = st.get("model", "-")
        mode = st.get("approval_mode", "prompt")
        in_tok = _format_num(int(st.get("input_tokens", 0)))
        out_tok = _format_num(int(st.get("output_tokens", 0)))
        return HTML(
            f" <b>⚡ {model}</b>  │  📁 {self._workspace_label}  │  "
            f"🛡 {mode}  │  📊 in {in_tok} / out {out_tok}  │  "
            f"<i>/ 命令 · @ 引用 · ! Shell · Ctrl+C 中断</i> "
        )

    def render_banner(self) -> None:
        """Print the Claude Code / AGY-style startup header card."""
        st = self._get_status()
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold #818cf8", no_wrap=True)
        grid.add_column(style="#e2e8f0")
        grid.add_row("模型", f"[bold #a5b4fc]{st.get('model', '-')}[/]")
        grid.add_row("工作区", f"[#94a3b8]{self._workspace_label}[/]")
        grid.add_row(
            "安全 / 技能",
            f"[#fbbf24]{st.get('approval_mode', 'prompt')}[/]  ·  "
            f"[#34d399]{st.get('skills_count', 0)} 个可用技能[/]  ·  "
            f"[dim]thread={st.get('thread_id', '-')}[/]",
        )
        panel = Panel(
            grid,
            title="[bold #a5b4fc]✦ Luban · 鲁班[/]",
            subtitle="[dim]输入 / 呼出命令菜单 · luban web 打开图形工作台[/]",
            border_style="#4f46e5",
            box=ROUNDED,
            padding=(0, 2),
        )
        self.console.print()
        self.console.print(panel)

    def clear_screen(self) -> None:
        self.console.clear()
        self.render_banner()

    async def prompt_user(self) -> str:
        """Display the framed `❯` prompt with live `/` autocomplete and history."""
        self.console.print(Rule(style="#1e293b"))
        return await self._session.prompt_async(
            HTML("<prompt-glyph>❯ </prompt-glyph>"),
        )

    def start_turn(self) -> None:
        """Start the animated thinking spinner before the first delta or tool call."""
        self._stream_buf.clear()
        self._active_tools.clear()
        self._start_live(
            Spinner("dots", text=Text(" 思考中...", style="dim #94a3b8"), style="#818cf8")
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
        label.append(" ⚙ ", style="bold #818cf8")
        label.append(name, style="bold #e2e8f0")
        if compact:
            label.append(f"  {compact}", style="dim #94a3b8")
        self._start_live(Spinner("dots", text=label, style="#818cf8"))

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

    def on_turn_completed(self, final_text: str) -> None:
        if self._stream_buf:
            self.flush_stream_markdown()
        else:
            self.stop_live()
            if final_text.strip():
                self.console.print(Markdown(final_text.strip()))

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
                title=f"[bold #a5b4fc]$ {command}[/]  {status_tag}",
                subtitle="[dim]输出已带入下一轮对话上下文[/]",
                border_style=border,
                box=ROUNDED,
                padding=(0, 2),
            )
        )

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
            hint.append("luban -c", style="bold #a5b4fc")
            hint.append("，或使用以下命令恢复当前会话：\n", style="dim #94a3b8")
            hint.append(f"  luban --resume {thread_id}", style="bold #c7d2fe")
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
        header.append(f"线程: {session.thread_id}", style="bold #a5b4fc")
        header.append(
            f"  ·  {session.message_count} 条消息  ·  {session.model or '-'}  ·  {stamp}",
            style="dim #94a3b8",
        )
        if title:
            header.append(f"\n标题: {title}", style="#e2e8f0")

        self.console.print(
            Panel(
                header,
                title="[bold #34d399]↺ 已切入历史会话[/]",
                border_style="#10b981",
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
                    line.append("  ❯ ", style="bold #818cf8")
                    line.append(snippet, style="#e2e8f0")
                else:
                    line.append("  ◆ ", style="bold #34d399")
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


__all__ = ["HermesSlashCompleter", "TerminalUI"]
