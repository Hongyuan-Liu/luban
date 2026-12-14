"""项目上下文文件加载与首轮冻结中间件（负责 `SOUL.md`、`LUBAN.md`、`AGENTS.md`）。

背景与痛点：
    Agent 开工前需要读取 3 类指导文件：
    - `SOUL.md`（位于 `paths.soul_file`，如 `~/.luban/SOUL.md`）：全局人设与回答风格；
    - `LUBAN.md`：当前项目的 Luban 专属规则；
    - `AGENTS.md`：当前项目的跨工具通用规则（两者互不排斥，可同时生效）。

    如果每次调大模型都现读磁盘并塞进系统提示词，会遇到 3 个问题：
    1. 破坏 Prompt Cache：对话中途如果项目文件被修改，`SystemMessage` 内容跟着变，整段前缀缓存失效；
    2. 外部仓库文件可能带安全风险或过长：`LUBAN.md` / `AGENTS.md` 来自代码仓库，可能夹带 Prompt 注入
       指令，或文档超长撑爆上下文窗口；
    3. 向上查找越界：工作区在仓库子目录时可以往上找仓库根的规则文件，但不能越过 `.git` 根目录去误读
       宿主机上层无关目录的文件。

解决思路：
    - `before_agent` / `abefore_agent`：每个会话只在第 1 轮读盘一次，依次经过 BOM/Frontmatter 清洗、
      `ThreatScanner` 固定规则防注入扫描、以及“留头留尾、砍中间”的长度截断（扣除中间提示语后，
      剩余 `max_file_chars` 预算的 75% 给开头、25% 给结尾），结果一次性冻结到 `state["frozen_context"]`；
    - `wrap_model_call` / `awrap_model_call`：每次发请求前，把 `frozen_context` 追加到 `system_message`
      末尾（用 `append_to_system_message()` 接在后面，不覆盖上游中间件内容）。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Annotated, Any, NotRequired

from deepagents.middleware._utils import append_to_system_message
from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ContextT,
    ModelRequest,
    ModelResponse,
    PrivateStateAttr,
    ResponseT,
    TracePolicy,
    omit_payload,
)
from langgraph.runtime import Runtime

from luban.config import LubanPaths
from luban.security import ThreatScanner

logger = logging.getLogger(__name__)

_LUBAN_MD_NAMES: tuple[str, ...] = ("LUBAN.md",)
_AGENTS_MD_NAMES: tuple[str, ...] = ("AGENTS.md",)


class LubanContextState(AgentState):
    """`LubanContextMiddleware` 存在 LangGraph `state` 里的私有状态字段。

    Attributes:
        frozen_context: 首轮冻结后的上下文 Markdown 文本。用 `PrivateStateAttr` 标为内部私有字段
            （不暴露给外部输入输出），用 `NotRequired` 允许第 1 轮进入前尚未赋值。
            即使 3 类文件都不存在也会写入空串 `""`，用来区分“还没扫过（`None`）”和“已经扫过但为空（`""`）”。
    """

    frozen_context: NotRequired[Annotated[str, PrivateStateAttr]]


def _strip_bom_and_frontmatter(text: str, *, strip_frontmatter: bool) -> str:
    """去掉文件开头的 UTF-8 BOM，并按需剥离顶部 YAML Frontmatter 元数据块。

    Args:
        text: 读取到的原始文件文本。
        strip_frontmatter: 是否剥离顶部由 `--- ... ---` 包裹的 YAML Frontmatter（项目规则文件需要
            剥离元数据只留正文；全局人设 `SOUL.md` 传 `False` 原样保留）。

    Returns:
        str: 清洗并去掉首尾空白后的正文文本。
    """
    cleaned = text.removeprefix("\ufeff").strip()
    if not strip_frontmatter or not cleaned:
        return cleaned
    normalized = cleaned.replace("\r\n", "\n")
    if normalized.startswith("---\n"):
        end_idx = normalized.find("\n---", 4)
        if end_idx != -1:
            after = normalized[end_idx + 4 :]
            if not after or after.startswith("\n"):
                return after.lstrip("\n").strip()
    return cleaned


def _find_git_root(start: Path) -> Path | None:
    """从 `start` 目录逐级向上查找包含 `.git` 的仓库根目录。

    Args:
        start: 起始目录路径。

    Returns:
        Path | None: 找到 `.git` 时返回该仓库根目录的绝对路径；不在 Git 仓库内返回 `None`。
    """
    resolved = start.resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _search_dirs_within_git_boundary(workspace_dir: Path) -> list[Path]:
    """生成从当前工作区到 Git 仓库根目录的有序搜索目录列表（由近及远）。

    功能描述：
        如果用户在仓库子目录（如 `/repo/luban/middleware`）启动，往往还需要继承仓库根目录
        `/repo` 里的项目总规则；但查找必须止步于 `.git` 根目录，避免越界读到宿主机上层无关目录的
        文件。若当前目录不在任何 Git 仓库中，则只搜索当前工作区本身。

    Args:
        workspace_dir: 当前任务绑定的工作区目录。

    Returns:
        list[Path]: 按“当前目录 → 父目录 → Git 根目录”排列的目录列表。
    """
    resolved = workspace_dir.resolve()
    git_root = _find_git_root(resolved)
    if git_root is None:
        return [resolved]
    dirs: list[Path] = []
    for candidate in (resolved, *resolved.parents):
        dirs.append(candidate)
        if candidate == git_root:
            break
    return dirs


def _truncate_text(text: str, *, label: str, read_path: Path, max_chars: int) -> str:
    """对超过 `max_chars` 的文本执行“留头留尾、砍中间”截断，并在中间插入完整文件路径提示。

    功能描述：
        规则文件往往开头写核心原则、末尾写补充约定，所以超长时不直接砍尾巴，而是先扣除中间提示语
        `marker`（`[...truncated <label>: read <read_path> for full text]`）占用的字数，再把
        剩余可用字符预算按 75% 给开头、25% 给结尾，中间裁掉替换为该提示，模型需要细节时可按路径
        自行调 `read_file` 看全文。

    Args:
        text: 待截断的正文文本。
        label: 文件标签（如 `"LUBAN.md"`），写入中间提示语。
        read_path: 源文件绝对路径，写入中间提示语供模型按需读取全文。
        max_chars: 允许保留的最大总字符数；`<= 0` 表示不限制。

    Returns:
        str: 不超过 `max_chars` 的文本；未超限时原样返回。
    """
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    marker = f"\n\n[...truncated {label}: read {read_path} for full text]\n\n"
    if max_chars <= len(marker) + 16:
        notice = "[...truncated]"
        keep = max(0, max_chars - len(notice) - 1)
        return f"{text[:keep]}\n{notice}" if keep > 0 else notice[:max_chars]
    available = max_chars - len(marker)
    head_len = int(available * 0.75)
    tail_len = available - head_len
    return f"{text[:head_len]}{marker}{text[-tail_len:]}"


def _scan_context_text(
    text: str,
    *,
    label: str,
    scanner: ThreatScanner,
) -> str:
    """用 `ThreatScanner`（本地固定正则/规则扫描器，不调大模型）检测潜在 Prompt 注入。

    Args:
        text: 清洗后的上下文正文。
        label: 文件来源标签，用于告警日志和阻断提示。
        scanner: 威胁扫描器实例。

    Returns:
        str: 未检出风险时原样返回 `text`；命中注入规则时整段替换为 `[BLOCKED: ...]` 提示。
    """
    findings = scanner.scan(text, scope="context")
    if not findings:
        return text
    rules = ", ".join(finding.rule_id for finding in findings)
    logger.warning("Blocked context source %s due to threat scan (%s)", label, rules)
    return f"[BLOCKED: {label} contained potential prompt injection ({rules}). Content not loaded.]"


class LubanContextMiddleware(AgentMiddleware[LubanContextState, ContextT, ResponseT]):
    """在会话首轮加载并冻结 `SOUL.md`、`LUBAN.md`、`AGENTS.md`，之后每轮追加进系统提示词的中间件。

    功能描述：
        由两对生命周期钩子配合完成：
        1. `before_agent` / `abefore_agent`：仅在会话第 1 轮（`state["frozen_context"] is None`）
           扫描磁盘，完成清洗、防注入扫描与截断，把结果冻结进 `state["frozen_context"]`；
           第 2 轮起直接跳过读盘，保持系统提示词不变以命中 Prompt Cache；
        2. `wrap_model_call` / `awrap_model_call`：每次调大模型前，把 `frozen_context` 追加到
           `request.system_message` 末尾再交给下游 `handler`。
    """

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = LubanContextState

    def __init__(
        self,
        paths: LubanPaths,
        workspace_dir: Path,
        *,
        max_file_chars: int = 20000,
        scanner: ThreatScanner | None = None,
    ) -> None:
        """初始化项目上下文中间件。

        Args:
            paths: Luban 本地路径集合（提供全局人设文件 `paths.soul_file` 路径）。
            workspace_dir: 当前任务工作区目录（向上查找 `LUBAN.md` / `AGENTS.md` 的起点）。
            max_file_chars: 单个规则文件的最大字符数上限，默认 20000。
            scanner: 可选自定义威胁扫描器；未传时创建默认的本地规则 `ThreatScanner()`。
        """
        self._paths = paths
        self._workspace_dir = Path(workspace_dir)
        self._max_file_chars = max_file_chars
        self._scanner = scanner or ThreatScanner()

    def _load_file_section(
        self,
        path: Path,
        *,
        label: str,
        strip_frontmatter: bool = False,
    ) -> str | None:
        """读取单个上下文文件，依次完成清洗、防注入扫描、长度截断并包成二级标题段落。

        Args:
            path: 目标文件路径。
            label: 段落标题与提示标签（如 `"SOUL.md"`、`"LUBAN.md"`）。
            strip_frontmatter: 是否剥离顶部 YAML Frontmatter。

        Returns:
            str | None: 格式化后的 `## {label}` Markdown 段落；文件不存在、不可读或正文为空返回 `None`。
        """
        if not path.is_file():
            return None
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Could not read context file %s: %s", path, exc)
            return None
        cleaned = _strip_bom_and_frontmatter(raw, strip_frontmatter=strip_frontmatter)
        if not cleaned:
            return None
        scanned = _scan_context_text(cleaned, label=label, scanner=self._scanner)
        bounded = _truncate_text(
            scanned, label=label, read_path=path, max_chars=self._max_file_chars
        )
        return f"## {label}\n\n{bounded}"

    def _load_nearest_section(
        self,
        search_dirs: Sequence[Path],
        filenames: Sequence[str],
        *,
        strip_frontmatter: bool,
    ) -> str | None:
        """按“目录由近及远、文件名按顺序”加载第一个存在的规则文件。

        功能描述：
            只要找到第一个存在的文件就直接返回其处理结果——哪怕该文件是空的，也不再继续往上找父目录，
            保证子目录的就近规则可以显式覆盖父目录规则。

        Args:
            search_dirs: 由近及远的搜索目录列表（当前工作区在前，Git 根目录在后）。
            filenames: 候选文件名序列（排在前面的优先级更高）。
            strip_frontmatter: 是否剥离顶部 YAML Frontmatter。

        Returns:
            str | None: 首个命中文件处理后的段落文本；全部不存在或命中文件为空时返回 `None`。
        """
        for directory in search_dirs:
            for name in filenames:
                candidate = directory / name
                if candidate.is_file():
                    return self._load_file_section(
                        candidate,
                        label=name,
                        strip_frontmatter=strip_frontmatter,
                    )
        return None

    def _build_frozen_context(self) -> str:
        """汇总 `SOUL.md`、`LUBAN.md` 与 `AGENTS.md`，拼出待冻结的完整上下文 Markdown 文本。

        功能描述：
            依次加载全局人设 `SOUL.md`，以及 Git 仓库边界内距工作区最近的 `LUBAN.md` 和 `AGENTS.md`
            （后两者互不排斥、可同时生效）；如果三者都不存在，返回空串 `""` 用来标记“首轮已扫描但为空”。

        Returns:
            str: 拼接后的上下文 Markdown 块；三类文件均不存在时返回空字符串 `""`。
        """
        sections: list[str] = []

        if soul_section := self._load_file_section(
            self._paths.soul_file, label="SOUL.md", strip_frontmatter=False
        ):
            sections.append(soul_section)

        search_dirs = _search_dirs_within_git_boundary(self._workspace_dir)

        if luban_section := self._load_nearest_section(
            search_dirs, _LUBAN_MD_NAMES, strip_frontmatter=True
        ):
            sections.append(luban_section)

        if agents_section := self._load_nearest_section(
            search_dirs, _AGENTS_MD_NAMES, strip_frontmatter=True
        ):
            sections.append(agents_section)

        if not sections:
            return ""
        return "# Project & Identity Context\n\n" + "\n\n".join(sections)

    def before_agent(
        self,
        state: LubanContextState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """同步前置钩子：每个会话仅在第 1 轮扫描磁盘并冻结上下文到 `state["frozen_context"]`。

        Args:
            state: 当前 Agent 图状态。
            runtime: LangGraph 运行时上下文（本钩子未使用）。

        Returns:
            dict[str, Any] | None: 第 1 轮返回 `{"frozen_context": ...}` 合并进 `state`；
            后续轮次因 `frozen_context` 已非 `None`，直接返回 `None` 跳过重复读盘。
        """
        del runtime
        if state.get("frozen_context") is not None:
            return None
        return {"frozen_context": self._build_frozen_context()}

    async def abefore_agent(
        self,
        state: LubanContextState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """异步前置钩子：直接委托 `before_agent` 完成首轮上下文冻结。"""
        return self.before_agent(state, runtime)

    def _inject_context(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        """把冻结在 `state["frozen_context"]` 里的文本追加到本次请求的 `system_message` 末尾。

        Args:
            request: 即将发往大模型的原始请求对象。

        Returns:
            ModelRequest[ContextT]: 追加上下文后的新请求副本；没有冻结内容时原样返回。
        """
        frozen = request.state.get("frozen_context")
        if not frozen:
            return request
        new_system_message = append_to_system_message(request.system_message, frozen)
        return request.override(system_message=new_system_message)

    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT]:
        """同步模型调用钩子：注入冻结上下文后交给下游 `handler` 发起请求。

        Args:
            request: 即将发往大模型的请求对象。
            handler: 下一层中间件或实际调用大模型的同步回调。

        Returns:
            ModelResponse[ResponseT]: 下游返回的大模型响应结果。
        """
        return handler(self._inject_context(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        """异步模型调用钩子：注入冻结上下文后交给下游异步 `handler` 发起请求。

        Args:
            request: 即将发往大模型的请求对象。
            handler: 下一层中间件或实际调用大模型的异步回调。

        Returns:
            ModelResponse[ResponseT]: 下游返回的大模型响应结果。
        """
        return await handler(self._inject_context(request))
