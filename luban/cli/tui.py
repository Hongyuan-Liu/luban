"""基于 Rich 与 Prompt Toolkit 的终端交互界面（TUI）实现模块。

本模块提供 `TerminalUI` 与 `LubanSlashCompleter`，为 `luban` 终端对话提供类似现代
终端编码助手的交互体验，核心设计包括：
- 常驻底部输入框与双行动态状态栏：空闲时显示安全策略、当前模型、工作区与 Git 分支、
  累计 Token 用量；执行中或存在排队输入时自动切出上方状态行，展示旋转进度指示、
  当前活跃工具、排队预览与快捷键提示，无需依赖 Rich `Live()` 重绘整块区域；
- 渐进式 Markdown 刷写：流式输出按空行分段，并在确认三重反引号代码块成对闭合后及时
  打印到滚动区，兼顾响应速度与代码块排版完整；
- 实时自动补全与内联选择器：输入 `/` 补全内置命令与已加载技能，输入 `@` 补全工作区
  文件与目录，并通过上下键内联菜单支持会话恢复、模型热切换与安全策略切换；
- 高危命令审批与草稿保护：审批卡片弹出前若主输入框处于活跃状态，先保存用户正在输入
  的草稿并发送 `PROMPT_PAUSED` 暂停主输入框，审批完成后恢复输入并还原草稿。
"""

from __future__ import annotations

import asyncio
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
from rich.markdown import Markdown
from rich.markup import escape as escape_markup
from rich.panel import Panel
from rich.text import Text

from luban.cli.input_expander import list_workspace_paths
from luban.runtime import ApprovalDecision, ApprovalRequired
from luban.runtime.commands import BUILTIN_SLASH_CATALOG

PROMPT_PAUSED = "__LUBAN_PROMPT_PAUSED__"
_SPINNER_FRAMES: tuple[str, ...] = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")

_BUILTIN_SLASH_ITEMS: tuple[tuple[str, str], ...] = BUILTIN_SLASH_CATALOG

_LUBAN_VERSION = "0.1.0"

_LUBAN_WORDMARK: tuple[str, ...] = (
    "██╗     ██╗   ██╗██████╗  █████╗ ███╗   ██╗",
    "██║     ██║   ██║██╔══██╗██╔══██╗████╗  ██║",
    "██║     ██║   ██║██████╔╝███████║██╔██╗ ██║",
    "██║     ██║   ██║██╔══██╗██╔══██║██║╚██╗██║",
    "███████╗╚██████╔╝██████╔╝██║  ██║██║ ╚████║",
    "╚══════╝ ╚═════╝ ╚═════╝ ╚═╝  ╚═╝╚═╝  ╚═══╝",
)

_GRADIENT_STOPS: tuple[tuple[int, int, int], ...] = (
    (226, 232, 240),
    (125, 211, 252),
    (129, 140, 248),
)
_SHADOW_CHARS = frozenset("╔╗╚╝═║")


def _lerp_rgb(t: float) -> str:
    """按 `[0.0, 1.0]` 比例在 `_GRADIENT_STOPS` 渐变色标间插值生成十六进制颜色值。

    Args:
        t: 横向位置比例，超出范围时自动截断至 `[0.0, 1.0]`。

    Returns:
        `#rrggbb` 格式的真彩色十六进制字符串。
    """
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
    """构造带水平渐变色与阴影字符的 `LUBAN` 终端字符横幅。

    主体方块字符按列位置调用 `_lerp_rgb` 着色，`_SHADOW_CHARS` 中的边框阴影字符统一
    渲染为深灰蓝色，并在倒数第二行末尾附加版本号。

    Returns:
        可直接传入 `Console.print` 的 Rich `Text` 对象。
    """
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
        "bottom-toolbar.busy": "bg:#111318 bold #7dd3fc",
        "bottom-toolbar.queue": "bg:#111318 #fbbf24",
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
    """通过直接读取 `.git/HEAD` 检测工作区当前 Git 分支名，不启动子进程。

    向上遍历父目录查找 `.git` 目录或 worktree/submodule 风格的 `.git` 指针文件；
    处于分支引用时返回分支名，处于游离 HEAD 时返回前 8 位提交哈希。

    Args:
        workspace_dir: 当前工作区路径。

    Returns:
        分支名或短提交哈希；未检测到 Git 仓库或读取失败时返回 `None`。
    """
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
    """将毫秒耗时格式化为适合页脚展示的简短文本（如 `320ms` 或 `1.5s`）。"""
    if ms <= 0:
        return ""
    if ms < 1000:
        return f"{ms}ms"
    return f"{ms / 1000:.1f}s"


def _shorten_path(path: Path) -> str:
    """将位于用户主目录下的路径缩写为 `~/...` 形式，其余路径保持原样。"""
    try:
        rel = path.resolve().relative_to(Path.home().resolve())
        return f"~/{rel.as_posix()}"
    except ValueError:
        return str(path)


def _format_num(n: int) -> str:
    """将较大整数缩写为带 `k`/`M` 后缀的紧凑字符串，用于状态栏 Token 计数展示。"""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _format_args_compact(args: dict[str, Any]) -> str:
    """将工具调用参数字典压缩为单行简短预览（单项截断 52 字符、整体截断 100 字符）。"""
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
    """面向 Prompt Toolkit 输入框的 `/` 斜杠命令、技能与 `@file/@dir` 实时补全器。

    Attributes:
        _get_skills: 返回当前可用技能元数据列表的回调函数。
        _workspace_dir: 用于扫描 `@file/@dir` 候选路径的工作区目录，可为 `None`。
        _path_cache: 缓存的 `(相对路径, 是否目录)` 工作区条目列表。
        _path_cache_ts: 上次刷新 `_path_cache` 的单调时间戳（秒），缓存有效期为 3 秒。
    """

    def __init__(
        self,
        get_skills: Callable[[], list[dict[str, str]]],
        workspace_dir: Path | None = None,
    ) -> None:
        """初始化斜杠命令与工作区路径补全器。

        Args:
            get_skills: 返回技能信息字典列表的无参回调。
            workspace_dir: 工作区根目录；为 `None` 时跳过 `@` 路径补全。
        """
        self._get_skills = get_skills
        self._workspace_dir = workspace_dir
        self._path_cache: list[tuple[str, bool]] = []
        self._path_cache_ts: float = 0.0

    def _get_workspace_paths(self) -> list[tuple[str, bool]]:
        """读取带 3 秒 TTL 缓存的工作区相对路径列表，避免按键补全时频繁遍历磁盘。"""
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
        """根据光标前文本生成 `/` 命令/技能补全项或 `@file/@dir` 路径补全项。

        行首输入 `/` 且尚未包含空格时，按前缀匹配内置斜杠命令与技能名；
        位于行首或空白字符后的 `@` 片段按子串匹配工作区路径，每次最多返回 25 项。

        Args:
            document: Prompt Toolkit 当前输入缓冲区文档对象。
            complete_event: Prompt Toolkit 补全触发事件（本实现未使用）。

        Yields:
            符合当前输入前缀的 `Completion` 候选项。
        """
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
    """基于 Rich 与 Prompt Toolkit 的 Luban 终端交互工作台。

    封装终端横幅、流式 Markdown 增量渲染、工具调用状态追踪、常驻底部状态栏、快捷键绑定、
    内联上下键选择器以及高危命令审批卡片。

    Attributes:
        console: 强制开启终端色彩能力的 Rich `Console` 实例。
        _workspace_dir: 当前工作区根目录路径。
        _workspace_label: 状态栏展示的工作区缩写路径。
        _git_branch: 启动时检测到的当前 Git 分支名或短提交哈希。
        _get_status: 采集模型、审批策略与 Token 统计的状态快照回调。
        _get_skills: 返回当前技能列表的回调。
        _on_cycle_mode: Shift+Tab 快捷循环切换安全策略的回调。
        _get_queued: 读取当前排队用户输入列表的回调。
        _on_pop_queued: 空行按方向上键时弹出队尾待发消息的回调。
        _on_cancel_turn: 触发取消当前运行中对话轮次的回调。
        _session: 主输入区使用的 `PromptSession`。
        _approval_session: 高危命令审批交互使用的独立 `PromptSession`。
        _stream_buf: 尚未刷写到终端的流式 Markdown 文本片段缓冲。
        _active_tools: 正在执行的工具调用表，映射 `call_id` 到 `(工具名, 参数预览, 开始时间)`。
        _last_status_message: 最近一次打印的状态提示文本，用于避免结束时重复输出相同内容。
        _busy: 当前是否有对话轮次正在执行。
        _turn_started_at: 当前轮次开始时的单调时间戳（秒）。
        _stream_chars: 当前轮次累计收到的流式输出字符数。
        _prompt_active: 主输入框当前是否处于等待输入状态。
        _prompt_released: 标记主输入框已安全退出（用于与审批卡片同步）的异步事件。
        _approval_done: 标记审批卡片已完成交互并释放终端的异步事件。
        _saved_draft: 审批暂停主输入框前暂存的未提交输入草稿。
    """

    def __init__(
        self,
        *,
        history_file: Path,
        workspace_dir: Path,
        get_status: Callable[[], dict[str, Any]],
        get_skills: Callable[[], list[dict[str, str]]],
        on_cycle_mode: Callable[[], str] | None = None,
        get_queued: Callable[[], list[str]] | None = None,
        on_pop_queued: Callable[[], str | None] | None = None,
        on_cancel_turn: Callable[[], bool] | None = None,
    ) -> None:
        """初始化终端交互工作台、历史文件、快捷键绑定与底部状态栏。

        Args:
            history_file: 输入历史持久化文件路径（父目录不存在时自动创建）。
            workspace_dir: 当前工作区根目录，用于展示路径、检测 Git 分支与 `@` 路径补全。
            get_status: 返回模型、审批模式与 Token 统计字典的状态采集回调。
            get_skills: 返回可用技能列表的回调。
            on_cycle_mode: Shift+Tab 触发的安全策略切换回调，可为 `None`。
            get_queued: 返回排队消息列表的回调，可为 `None`。
            on_pop_queued: 空行按上方向键时弹出队尾排队消息的回调，可为 `None`。
            on_cancel_turn: 忙碌时按 Ctrl+C 或 Esc 触发取消当前轮次的回调，可为 `None`。
        """
        self.console = Console(force_terminal=True)
        self._workspace_dir = workspace_dir
        self._workspace_label = _shorten_path(workspace_dir)
        self._git_branch = _detect_git_branch(workspace_dir)
        self._get_status = get_status
        self._get_skills = get_skills
        self._on_cycle_mode = on_cycle_mode
        self._get_queued = get_queued
        self._on_pop_queued = on_pop_queued
        self._on_cancel_turn = on_cancel_turn
        history_file.parent.mkdir(parents=True, exist_ok=True)
        kb = KeyBindings()

        @kb.add("enter", filter=Condition(lambda: not self._session.default_buffer.text.strip()))
        def _ignore_empty_enter(event: Any) -> None:
            """输入区仅为空白时忽略回车键，避免误提交空消息。"""
            del event

        @kb.add("s-tab")
        def _cycle_approval_mode(event: Any) -> None:
            """响应 Shift+Tab 快捷键，循环切换 Shell 安全策略并刷新界面。"""
            if self._on_cycle_mode is not None:
                self._on_cycle_mode()
                event.app.invalidate()

        @kb.add(
            "up",
            filter=Condition(
                lambda: (
                    not self._session.default_buffer.text
                    and self._on_pop_queued is not None
                    and bool(self._get_queued() if self._get_queued is not None else ())
                )
            ),
        )
        def _pop_last_queued_to_editor(event: Any) -> None:
            """输入区为空且存在排队消息时，按上方向键将队尾消息撤回编辑器。"""
            if self._on_pop_queued is None:
                return
            popped = self._on_pop_queued()
            if popped is not None:
                buf = event.app.current_buffer
                buf.text = popped
                buf.cursor_position = len(popped)
                event.app.invalidate()

        @kb.add(
            "c-c",
            filter=Condition(lambda: self._busy and self._on_cancel_turn is not None),
        )
        def _cancel_active_turn(event: Any) -> None:
            """轮次运行期间按 Ctrl+C 触发当前轮次取消回调并刷新状态栏。"""
            if self._on_cancel_turn is not None:
                self._on_cancel_turn()
                event.app.invalidate()

        @kb.add(
            "escape",
            filter=Condition(lambda: self._session.default_buffer.complete_state is not None),
            eager=False,
        )
        def _close_completion_on_escape(event: Any) -> None:
            """补全菜单处于打开状态时按 Esc 关闭补全菜单。"""
            event.app.current_buffer.cancel_completion()

        @kb.add(
            "escape",
            filter=Condition(
                lambda: (
                    self._busy
                    and self._on_cancel_turn is not None
                    and self._session.default_buffer.complete_state is None
                )
            ),
            eager=False,
        )
        def _cancel_active_turn_on_escape(event: Any) -> None:
            """轮次运行中且未打开补全菜单时按 Esc 取消当前对话轮次。"""
            if self._on_cancel_turn is not None:
                self._on_cancel_turn()
                event.app.invalidate()

        self._session: PromptSession[str] = PromptSession(
            history=FileHistory(str(history_file)),
            completer=LubanSlashCompleter(get_skills, workspace_dir=workspace_dir),
            complete_while_typing=True,
            key_bindings=kb,
            style=_PROMPT_STYLE,
            bottom_toolbar=self._render_toolbar,
            refresh_interval=0.15,
        )
        self._approval_session: PromptSession[str] = PromptSession(style=_PROMPT_STYLE)
        self._stream_buf: list[str] = []
        self._active_tools: dict[str, tuple[str, str, float]] = {}
        self._last_status_message: str | None = None
        self._busy = False
        self._turn_started_at = 0.0
        self._stream_chars = 0
        self._prompt_active = False
        self._prompt_released = asyncio.Event()
        self._prompt_released.set()
        self._approval_done = asyncio.Event()
        self._approval_done.set()
        self._saved_draft = ""

    def _invalidate(self) -> None:
        """在 Prompt Toolkit 应用运行中请求重绘输入框与底部状态栏。"""
        app = getattr(self._session, "app", None)
        if app is not None and app.is_running:
            app.invalidate()

    def _render_toolbar(self) -> HTML:
        """渲染底部常驻状态栏；忙碌或存在排队输入时自动扩展为双行活动状态栏。"""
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
        base_line = (
            f" <{mode_cls}>{mode_icon} {html.escape(mode_label)}</{mode_cls}>"
            f" <bottom-toolbar.dim>(Shift+Tab)</bottom-toolbar.dim>"
            f"  │  <bottom-toolbar.model>{html.escape(model)}</bottom-toolbar.model>"
            f"  │  {html.escape(self._workspace_label)}{html.escape(branch_part)}"
            f"  │  <bottom-toolbar.dim>↑{in_tok} ↓{out_tok}</bottom-toolbar.dim> "
        )

        queued = self._get_queued() if self._get_queued is not None else []
        if not self._busy and not queued:
            return HTML(base_line)

        activity_parts: list[str] = []
        if self._busy:
            frame = _SPINNER_FRAMES[int(time.monotonic() * 8) % len(_SPINNER_FRAMES)]
            elapsed = max(0.0, time.monotonic() - self._turn_started_at)
            if self._active_tools:
                _, (t_name, t_args, t_start) = next(reversed(self._active_tools.items()))
                t_elapsed = max(0.0, time.monotonic() - t_start)
                detail = (
                    f" {t_args[:42]}..." if len(t_args) > 45 else (f" {t_args}" if t_args else "")
                )
                activity_parts.append(
                    f"<bottom-toolbar.busy>{frame} {html.escape(t_name)}{html.escape(detail)}</bottom-toolbar.busy>"
                    f" <bottom-toolbar.dim>({t_elapsed:.1f}s)</bottom-toolbar.dim>"
                )
            elif self._stream_chars > 0:
                activity_parts.append(
                    f"<bottom-toolbar.busy>{frame} 正在回复...</bottom-toolbar.busy>"
                    f" <bottom-toolbar.dim>({elapsed:.1f}s · {self._stream_chars} 字)</bottom-toolbar.dim>"
                )
            else:
                activity_parts.append(
                    f"<bottom-toolbar.busy>{frame} 思考中...</bottom-toolbar.busy>"
                    f" <bottom-toolbar.dim>({elapsed:.1f}s)</bottom-toolbar.dim>"
                )
        if queued:
            preview = " ".join(queued[-1].strip().splitlines())
            if len(preview) > 36:
                preview = f"{preview[:33]}..."
            activity_parts.append(
                f"<bottom-toolbar.queue>排队({len(queued)}): {html.escape(preview)}</bottom-toolbar.queue>"
                f" <bottom-toolbar.dim>(↑编辑)</bottom-toolbar.dim>"
            )
        if self._busy:
            activity_parts.append("<bottom-toolbar.dim>Esc 取消</bottom-toolbar.dim>")

        top_line = " " + "  │  ".join(activity_parts) + " "
        return HTML(f"{top_line}\n{base_line}")

    def render_banner(self) -> None:
        """打印启动横幅；终端宽度达到 56 列时显示渐变字符画，窄屏回退为单行紧凑标题。"""
        self.console.print()
        if self.console.width >= 56:
            self.console.print(_build_wordmark())
        else:
            compact = Text("  ✦ LUBAN", style="bold #7dd3fc")
            compact.append(f"  v{_LUBAN_VERSION}", style="dim #64748b")
            self.console.print(compact)

    def clear_screen(self) -> None:
        """清空终端屏幕并重新绘制启动横幅。"""
        self.console.clear()
        self.render_banner()

    async def prompt_user(self) -> str:
        """显示常驻 `❯` 输入提示符，支持实时补全、历史记录与审批后的草稿恢复。

        若当前有审批卡片占用终端，会先等待 `_approval_done` 释放；退出提示时通过
        `_prompt_released` 通知可能等待中的审批流程。

        Returns:
            用户提交的原始文本，或在被审批卡片主动打断时返回 `PROMPT_PAUSED`。
        """
        await self._approval_done.wait()
        draft = self._saved_draft
        self._saved_draft = ""
        self._prompt_active = True
        self._prompt_released.clear()

        def _placeholder() -> HTML:
            """根据当前是否忙碌动态返回输入框占位提示文本。"""
            if self._busy:
                return HTML(
                    "<prompt-placeholder>任务执行中，可继续输入排队下一条（空行 ↑ 编辑队尾 · Esc 取消）</prompt-placeholder>"
                )
            return HTML(
                "<prompt-placeholder>输入消息，或 / 命令 · @ 引用文件 · ! 执行 Shell</prompt-placeholder>"
            )

        try:
            return await self._session.prompt_async(
                HTML("<prompt-glyph>❯ </prompt-glyph>"),
                default=draft,
                placeholder=_placeholder,
            )
        finally:
            self._prompt_active = False
            self._prompt_released.set()

    def on_user_queued(self, text: str, position: int) -> None:
        """在输出区打印一条提示，告知用户该条消息已排入待执行队列及其序号。"""
        preview = " ".join(text.strip().splitlines())
        if len(preview) > 100:
            preview = f"{preview[:97]}..."
        line = Text()
        line.append(f"  ↳ 已加入队列 (#{position}) ", style="bold #fbbf24")
        line.append(preview, style="dim #cbd5e1")
        self.console.print(line)
        self._invalidate()

    def start_turn(self) -> None:
        """重置单轮缓冲与工具状态并标记界面进入忙碌态，触发状态栏进度指示。"""
        self._stream_buf.clear()
        self._active_tools.clear()
        self._last_status_message = None
        self._busy = True
        self._turn_started_at = time.monotonic()
        self._stream_chars = 0
        self._invalidate()

    def stop_live(self) -> None:
        """清除忙碌标记与活跃工具记录并刷新底部状态栏。"""
        self._busy = False
        self._active_tools.clear()
        self._invalidate()

    def flush_stream_markdown(self) -> None:
        """将 `_stream_buf` 中剩余的流式文本以 Markdown 格式刷写到终端滚动区。"""
        text = "".join(self._stream_buf).strip()
        self._stream_buf.clear()
        if text:
            self.console.print(Markdown(text))
        self._invalidate()

    def on_text_delta(self, delta: str) -> None:
        """接收流式正文增量并按完整 Markdown 段落渐进式刷写到终端。

        每收到增量时检查是否存在以空行（`\\n\\n`）分隔的已闭合段落，仅在累计三重反引号
        数量为偶数（即未处于未闭合代码块内）时刷写前置段落，避免打断代码高亮并
        省去全局 `Live()` 闪烁重绘。

        Args:
            delta: 本次增量到达的正文字符串。
        """
        self._stream_buf.append(delta)
        self._stream_chars += len(delta)
        combined = "".join(self._stream_buf)
        parts = combined.split("\n\n")
        if len(parts) > 1:
            flushed: list[str] = []
            acc: list[str] = []
            fence_count = 0
            for seg in parts[:-1]:
                acc.append(seg)
                fence_count += seg.count("```")
                if fence_count % 2 == 0:
                    flushed.append("\n\n".join(acc))
                    acc.clear()
            if flushed:
                remainder = "\n\n".join([*acc, parts[-1]])
                self._stream_buf = [remainder] if remainder else []
                chunk = "\n\n".join(flushed).strip()
                if chunk:
                    self.console.print(Markdown(chunk))
        self._invalidate()

    def on_tool_start(self, call_id: str, name: str, args: dict[str, Any]) -> None:
        """先刷写已有正文缓冲，再登记开始执行的工具及起始时间以供状态栏展示。"""
        self.flush_stream_markdown()
        compact = _format_args_compact(args)
        key = call_id or f"{name}:{len(self._active_tools)}"
        self._active_tools[key] = (name, compact, time.monotonic())
        self._invalidate()

    def on_tool_result(self, call_id: str, name: str, content: str) -> None:
        """注销对应活跃工具，按耗时与结果首行预览将工具完成记录打印到滚动区。"""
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
        self._invalidate()

    def on_status(self, message: str) -> None:
        """刷写正文缓冲后打印蓝色状态通知，并记录消息文本用于结束去重。"""
        self.flush_stream_markdown()
        self._last_status_message = message.strip()
        self.console.print(Text(f"  ℹ {message}", style="#38bdf8"))
        self._invalidate()

    def on_turn_completed(
        self,
        final_text: str,
        *,
        latency_ms: int = 0,
        tool_calls: int = 0,
        stop_reason: str = "completed",
    ) -> None:
        """结束当前轮次输出，补全未刷写的最终文本并打印耗时、工具次数与停止原因页脚。

        Args:
            final_text: 本轮最终回复文本；流式缓冲为空且与最近状态消息不同时兜底渲染。
            latency_ms: 本轮总耗时（毫秒）。
            tool_calls: 本轮累计工具调用次数。
            stop_reason: 停止原因标识（如 `completed`、`timeout`、`cancelled` 等）。
        """
        if self._stream_buf:
            self.flush_stream_markdown()
        else:
            cleaned = final_text.strip()
            if cleaned and cleaned != self._last_status_message:
                self.console.print(Markdown(cleaned))
        self.stop_live()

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
        self._invalidate()

    def on_error(self, message: str) -> None:
        """刷写缓冲、结束忙碌态后以红色圆角卡片打印错误信息。"""
        self.flush_stream_markdown()
        self.stop_live()
        self.console.print(
            Panel(
                Text(message, style="#fca5a5"),
                title="[bold #ef4444]✗ 错误[/]",
                border_style="#ef4444",
                box=ROUNDED,
                padding=(0, 1),
            )
        )
        self._invalidate()

    def print_command_output(self, output: str) -> None:
        """以深灰边框圆角卡片打印斜杠命令的输出内容。"""
        self.console.print(
            Panel(
                Text(output.strip(), style="#e2e8f0"),
                border_style="#334155",
                box=ROUNDED,
                padding=(0, 2),
            )
        )

    def render_shell_result(self, command: str, exit_code: int, output: str) -> None:
        """以按退出码着色的圆角卡片展示 `!command` 本地 Shell 的执行输出。"""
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

    async def _run_inline_picker(
        self,
        *,
        title: str,
        hint: str,
        rows: list[tuple[str, str, Any]],
        initial_index: int = 0,
    ) -> Any | None:
        """渲染可复用的终端内联上下键选择菜单，返回选中项绑定的值。

        支持 `↑`/`↓` 与 `k`/`j` 循环移动焦点、`Enter` 确认以及 `Esc`/`q`/`Ctrl+C`/`Ctrl+D`
        取消，结束后自动擦除菜单区域以保持滚动区整洁。

        Args:
            title: 菜单顶部标题。
            hint: 标题右侧展示的操作键位提示。
            rows: 候选项列表，每项为 `(主标签, 副说明, 选中后返回值)` 三元组。
            initial_index: 初始高亮行索引，越界时自动夹紧到有效范围。

        Returns:
            用户确认行的关联值；列表为空或用户取消时返回 `None`。
        """
        if not rows:
            return None
        selected_idx = max(0, min(initial_index, len(rows) - 1))

        def _render_picker() -> StyleAndTextTuples:
            """按当前高亮索引生成内联选择菜单的带样式文本片段。"""
            fragments: StyleAndTextTuples = [
                ("class:picker-title", f"  {title}  "),
                ("class:picker-hint", f"({hint})\n\n"),
            ]
            for idx, (label, meta, _) in enumerate(rows):
                is_sel = idx == selected_idx
                prefix = "  ❯ " if is_sel else "    "
                primary = f"{prefix}{label}"
                meta_line = f"  {meta}\n"
                if is_sel:
                    fragments.append(("class:picker-selected", primary))
                    fragments.append(("class:picker-selected-meta", meta_line))
                else:
                    fragments.append(("class:picker-item", primary))
                    fragments.append(("class:picker-meta", meta_line))
            return fragments

        kb = KeyBindings()

        @kb.add("up")
        @kb.add("k")
        def _up(event: Any) -> None:
            """将内联选择菜单的高亮索引向上循环移动一项。"""
            nonlocal selected_idx
            del event
            selected_idx = (selected_idx - 1) % len(rows)

        @kb.add("down")
        @kb.add("j")
        def _down(event: Any) -> None:
            """将内联选择菜单的高亮索引向下循环移动一项。"""
            nonlocal selected_idx
            del event
            selected_idx = (selected_idx + 1) % len(rows)

        @kb.add("enter")
        def _confirm(event: Any) -> None:
            """确认当前高亮项并退出内联选择器，返回该行绑定的值。"""
            event.app.exit(result=rows[selected_idx][2])

        @kb.add("escape")
        @kb.add("q")
        @kb.add("c-c")
        @kb.add("c-d")
        def _cancel(event: Any) -> None:
            """取消内联选择并退出，返回 `None`。"""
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

    async def select_approval_mode(self, *, current_mode: str) -> str | None:
        """打开内联选择菜单切换 Shell 高危命令安全策略，返回选中模式名或 `None`。"""
        initial = _MODE_ORDER.index(current_mode) if current_mode in _MODE_ORDER else 0
        rows = [
            (
                f"{_MODE_META[key][0]}{' (当前)' if key == current_mode else ''}",
                f"[{key} · {_MODE_META[key][1]}]",
                key,
            )
            for key in _MODE_ORDER
        ]
        return await self._run_inline_picker(
            title="🛡 切换 Shell 安全策略",
            hint="↑/↓ 选择 · Enter 生效 · Esc/q 取消 · 输入框按 Shift+Tab 亦可快切",
            rows=rows,
            initial_index=initial,
        )

    async def select_model(
        self,
        items: list[dict[str, Any]],
        *,
        current_spec: str,
    ) -> dict[str, Any] | None:
        """打开内联选择菜单切换聊天模型，返回选中提供商与模型信息字典或 `None`。"""
        if not items:
            return None
        initial = next((i for i, it in enumerate(items) if it["spec"] == current_spec), 0)
        rows = [
            (
                f"{it['model_id']}{' (当前)' if it['spec'] == current_spec else ''}",
                f"[{it['provider_name']} · {it['protocol']} · {'✓ 密钥就绪' if it['ready'] else '未配密钥'}]",
                it,
            )
            for it in items
        ]
        return await self._run_inline_picker(
            title="✦ 选择模型",
            hint="↑/↓ 选择 · Enter 热切换 · Esc/q 取消",
            rows=rows,
            initial_index=initial,
        )

    def print_goodbye(self, thread_id: str | None = None) -> None:
        """打印退出告别提示；提供 `thread_id` 时附带恢复会话的快捷命令说明。"""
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
        """打开内联选择菜单挑选要恢复的历史会话，返回选中的归档会话对象或 `None`。"""
        if not sessions:
            return None
        initial = next(
            (i for i, (sess, _) in enumerate(sessions) if sess.thread_id != current_thread_id),
            0,
        )
        rows: list[tuple[str, str, Any]] = []
        for sess, label in sessions:
            marker = " (当前)" if sess.thread_id == current_thread_id else ""
            stamp = (sess.started_at or "")[:16].replace("T", " ")
            title = label.replace("\n", " ").strip()
            if len(title) > 42:
                title = f"{title[:39]}..."
            rows.append(
                (
                    f"{title or sess.thread_id}{marker}",
                    f"[{sess.thread_id} · {sess.message_count} 条 · {sess.model or '-'} · {stamp}]",
                    sess,
                )
            )
        return await self._run_inline_picker(
            title="✦ 选择要恢复的历史会话",
            hint="↑/↓ 选择 · Enter 切入会话 · Esc/q 取消",
            rows=rows,
            initial_index=initial,
        )

    def render_resumed_session(
        self,
        session: Any,
        messages: list[Any],
        *,
        preview_count: int = 6,
    ) -> None:
        """渲染已切入历史会话的元信息横幅，并预览最近若干条用户与助手对话。

        Args:
            session: 归档会话对象，需包含 `thread_id`、`message_count`、`model`、`started_at`
                与 `title` 属性。
            messages: 该会话的消息记录列表。
            preview_count: 最多预览的最近可见消息条数，默认 6 条。
        """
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
        """渲染高危命令审批卡片并收集用户的审批决策。

        若弹出审批时主输入框正处于等待输入状态，先暂存当前未提交草稿并通过
        `PROMPT_PAUSED` 暂停主输入框，待审批结束后释放 `_approval_done` 让主输入框恢复。
        支持本次允许（`y`）、本会话允许（`s`）、永久允许（`a`）、编辑命令（`e`）及拒绝（`n`）。

        Args:
            req: 运行时发出的高危命令审批请求对象。

        Returns:
            表示允许、编辑或拒绝结果的 `ApprovalDecision`。
        """
        self.flush_stream_markdown()
        self._approval_done.clear()
        try:
            if self._prompt_active:
                self._saved_draft = self._session.default_buffer.text
                app = getattr(self._session, "app", None)
                if app is not None and app.is_running:
                    app.exit(result=PROMPT_PAUSED)
                await self._prompt_released.wait()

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
                raw = await self._approval_session.prompt_async(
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
                        await self._approval_session.prompt_async(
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
        finally:
            self._approval_done.set()


__all__ = ["PROMPT_PAUSED", "LubanSlashCompleter", "TerminalUI"]
