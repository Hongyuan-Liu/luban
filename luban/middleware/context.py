"""首轮冻结式项目上下文发现与防 Prompt 注入中间件模块。

本模块实现 `LubanContextMiddleware`，在每个会话线程首次进入 Agent 时自动发现并加载：
1. 全局人设文件 `SOUL.md`（来自 `paths.soul_file`）；
2. Git 仓库边界内距当前工作区最近的 `LUBAN.md` 与 `AGENTS.md`。

加载流程统一经过 BOM/Frontmatter 清洗、`ThreatScanner` 恶意注入扫描以及“留头留尾、砍中间”
的长度截断（按字符上限预算的 75% 留开头、25% 留结尾），并将结果一次性冻结进私有状态
`frozen_context`，后续轮次直接复用该快照追加到系统提示词，避免磁盘文件变动破坏 LLM 的
Prompt Cache 前缀命中率。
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

# Luban 专属项目规则文件名
_LUBAN_MD_NAMES: tuple[str, ...] = ("LUBAN.md",)
# 跨工具通用 Agent 规范文件名
_AGENTS_MD_NAMES: tuple[str, ...] = ("AGENTS.md",)


class LubanContextState(AgentState):
    """`LubanContextMiddleware` 扩展的私有图状态结构。

    Attributes:
        frozen_context: 首轮冻结后的上下文 Markdown 文本。使用 `PrivateStateAttr` 标记为
            中间件私有字段（不暴露给外部输入输出），且通过 `NotRequired` 允许首轮尚未写入。
            即便无任何规则文件也会写入空串 `""`，以区分“尚未初始化（`None`）”与“已扫描为空”。
    """

    frozen_context: NotRequired[Annotated[str, PrivateStateAttr]]


def _strip_bom_and_frontmatter(text: str, *, strip_frontmatter: bool) -> str:
    """去除文本开头的 UTF-8 BOM，并按需剥离顶部 YAML Frontmatter 元数据块。

    Args:
        text: 原始文件文本内容。
        strip_frontmatter: 是否剥离顶部 `--- ... ---` YAML Frontmatter 块。

    Returns:
        str: 清洗并去除首尾空白后的正文文本。
    """
    # 移除可能存在的 UTF-8 BOM（\ufeff）并裁剪首尾空白
    cleaned = text.removeprefix("\ufeff").strip()
    if not strip_frontmatter or not cleaned:
        return cleaned
    # 统一换行为 \n，仅当存在完整闭合的顶层 `---` 分隔块时剥离 Frontmatter
    normalized = cleaned.replace("\r\n", "\n")
    if normalized.startswith("---\n"):
        end_idx = normalized.find("\n---", 4)
        if end_idx != -1:
            after = normalized[end_idx + 4 :]
            if not after or after.startswith("\n"):
                return after.lstrip("\n").strip()
    return cleaned


def _find_git_root(start: Path) -> Path | None:
    """从 `start` 目录逐级向上查找包含 `.git` 的 Git 仓库根目录。

    Args:
        start: 起始搜索目录路径。

    Returns:
        Path | None: 找到仓库根目录时返回其规范绝对路径；不在 Git 仓库内则返回 `None`。
    """
    resolved = start.resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _search_dirs_within_git_boundary(workspace_dir: Path) -> list[Path]:
    """返回从当前工作区到 Git 仓库根目录的有序搜索目录列表（由近及远）。

    功能描述：
        将项目规则文件的向上查找严格限制在当前 Git 仓库边界内，避免误读父级目录或宿主机
        其他仓库的规则文件；若工作区本身不在 Git 仓库中，则仅搜索工作区当前目录。

    Args:
        workspace_dir: 当前任务绑定的工作区目录。

    Returns:
        list[Path]: 按“当前目录 → 上级目录 → Git 根目录”排序的目录列表。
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
    """对超过 `max_chars` 的文本执行“留头留尾、砍中间”截断，并附带完整文件路径提示。

    功能描述：
        当文本超过 `max_chars` 时，不直接砍掉末尾，而是先扣除中间截断提示 `marker`
        （形如 `[...truncated <label>: read <read_path> for full text]`）的长度，再把剩余
        可用字符预算按 75% / 25% 分别分配给文本开头与文本结尾，中间超出部分裁掉并替换为
        该提示，便于模型按需 `read_file` 查阅全文。

    Args:
        text: 待截断的正文文本。
        label: 来源标签（如 `"LUBAN.md"`），用于拼装中间截断提示。
        read_path: 源文件绝对路径，写入中间截断提示供按需读取。
        max_chars: 允许保留的最大字符数；`<= 0` 表示不限制。

    Returns:
        str: 不超过 `max_chars` 的文本（未超限时原样返回）。
    """
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    marker = f"\n\n[...truncated {label}: read {read_path} for full text]\n\n"
    # 上限太小（放完完整 marker 后正文不足 17 字）时，退化为只留开头 + 极短 [...truncated]
    if max_chars <= len(marker) + 16:
        notice = "[...truncated]"
        keep = max(0, max_chars - len(notice) - 1)
        return f"{text[:keep]}\n{notice}" if keep > 0 else notice[:max_chars]
    # 扣除 marker 长度后，将可用字符预算的 75% 留给开头、25% 留给结尾，砍掉中间部分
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
    """使用 `ThreatScanner` 对上下文文本执行 Prompt 注入扫描，命中风险时整段阻断。

    Args:
        text: 清洗后的上下文正文。
        label: 文件来源标签，用于告警日志和阻断占位文案。
        scanner: 威胁扫描器实例。

    Returns:
        str: 未检出威胁时原样返回 `text`；检出潜在注入时返回 `[BLOCKED: ...]` 占位提示。
    """
    findings = scanner.scan(text, scope="context")
    if not findings:
        return text
    rules = ", ".join(finding.rule_id for finding in findings)
    logger.warning("Blocked context source %s due to threat scan (%s)", label, rules)
    return f"[BLOCKED: {label} contained potential prompt injection ({rules}). Content not loaded.]"


class LubanContextMiddleware(AgentMiddleware[LubanContextState, ContextT, ResponseT]):
    """首轮加载并冻结 `SOUL.md`、`LUBAN.md` 与 `AGENTS.md` 的上下文中间件。

    功能描述：
        分两个生命周期钩子协同工作：
        1. `before_agent` / `abefore_agent`：在会话首轮（`frozen_context is None`）扫描磁盘、
           清洗、防注入检查并截断，将最终文本冻结写入图状态 `frozen_context`；同一会话后续
           轮次直接跳过磁盘读取，确保系统提示词前缀稳定、命中 Prompt Cache；
        2. `wrap_model_call` / `awrap_model_call`：每次发请求前，将冻结的 `frozen_context`
           追加到外发 `system_message` 末尾。
    """

    # 隐藏追踪日志中的中间件输入载荷，避免大段上下文重复写入追踪记录
    trace_policy = TracePolicy(process_inputs=omit_payload)
    # 声明扩展状态类型，供 LangGraph 注册私有字段 frozen_context
    state_schema = LubanContextState

    def __init__(
        self,
        paths: LubanPaths,
        workspace_dir: Path,
        *,
        max_file_chars: int = 20000,
        scanner: ThreatScanner | None = None,
    ) -> None:
        """初始化上下文中间件。

        Args:
            paths: Luban 本地路径集合（用于定位全局 `SOUL.md`）。
            workspace_dir: 当前任务工作区目录（项目规则文件的搜索起点）。
            max_file_chars: 单个规则文件的最大注入字符数，默认 20000。
            scanner: 可选自定义威胁扫描器；未传时创建默认 `ThreatScanner()`。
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
        """读取单个上下文文件，依次完成清洗、防注入扫描、截断并包装为二级标题段落。

        Args:
            path: 目标文件路径。
            label: 段落标题与提示标签（如 `"SOUL.md"`、`"LUBAN.md"`）。
            strip_frontmatter: 是否剥离顶部 YAML Frontmatter。

        Returns:
            str | None: 格式化后的 `## {label}` Markdown 段落；文件不存在、不可读或为空返回 `None`。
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
        # 先做防注入扫描，再做字符上限截断，避免截断把恶意载荷切碎绕过规则检测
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
        """按“目录由近及远、文件名按顺序”加载首个命中的规则文件。

        功能描述：
            遍历到首个存在的文件即直接返回其处理结果，即使该文件为空也不再回退查找父目录，
            确保就近规则拥有绝对覆盖权。

        Args:
            search_dirs: 有序搜索目录列表（工作区在前，Git 根目录在后）。
            filenames: 候选文件名序列（排在前面的优先级更高）。
            strip_frontmatter: 是否剥离顶部 YAML Frontmatter。

        Returns:
            str | None: 首个命中文件处理后的段落文本；全部未命中或命中文件为空时返回 `None`。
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
        """按顺序汇总 `SOUL.md`、`LUBAN.md` 与 `AGENTS.md`，生成待冻结的完整上下文文本。

        功能描述：
            依次加载全局人设文件与 Git 仓库边界内距工作区最近的两类项目规则文件
            （`LUBAN.md` 与 `AGENTS.md` 互不排斥、可同时生效），全部拼接为带总标题的
            Markdown 段落；若三者均不存在，返回空串 `""` 以区分“未初始化（`None`）”。

        Returns:
            str: 拼接后的 Markdown 上下文块；三类来源均不存在时返回空字符串 `""`。
        """
        sections: list[str] = []

        # 1. 加载全局人设文件 SOUL.md（路径固定，不剥离 Frontmatter）
        if soul_section := self._load_file_section(
            self._paths.soul_file, label="SOUL.md", strip_frontmatter=False
        ):
            sections.append(soul_section)

        # 2. 计算 Git 仓库边界内由近及远的搜索目录（供下方两类规则文件共用）
        search_dirs = _search_dirs_within_git_boundary(self._workspace_dir)

        # 3. 查找并加载最近的 Luban 专属规则文件 LUBAN.md
        if luban_section := self._load_nearest_section(
            search_dirs, _LUBAN_MD_NAMES, strip_frontmatter=True
        ):
            sections.append(luban_section)

        # 4. 查找并加载最近的跨工具通用规则文件 AGENTS.md（可与 LUBAN.md 共存）
        if agents_section := self._load_nearest_section(
            search_dirs, _AGENTS_MD_NAMES, strip_frontmatter=True
        ):
            sections.append(agents_section)

        # 5. 无任何命中时返回空串 ""（标记首轮已扫描），否则加总标题拼接返回
        if not sections:
            return ""
        return "# Project & Identity Context\n\n" + "\n\n".join(sections)

    def before_agent(
        self,
        state: LubanContextState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """同步前置钩子：每个会话线程仅在首轮扫描并冻结上下文文件。

        Args:
            state: 当前 Agent 图状态。
            runtime: LangGraph 运行时上下文（本钩子未使用）。

        Returns:
            dict[str, Any] | None: 首轮返回 `{"frozen_context": ...}` 写入状态；
            后续轮次因 `frozen_context` 已非 `None`，直接返回 `None` 跳过重复扫描。
        """
        del runtime
        # 用 `is not None` 而非真值判断：即使首轮扫描结果为空串 `""`，后续也不再重复读盘
        if state.get("frozen_context") is not None:
            return None
        return {"frozen_context": self._build_frozen_context()}

    async def abefore_agent(
        self,
        state: LubanContextState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """异步前置钩子：委托 `before_agent` 完成首轮上下文冻结。"""
        return self.before_agent(state, runtime)

    def _inject_context(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        """将状态中冻结的上下文追加到即将发往大模型的 `system_message` 末尾。

        Args:
            request: 原始模型请求对象。

        Returns:
            ModelRequest[ContextT]: 追加上下文后的新请求对象；无冻结内容时原样返回。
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
        """同步模型调用拦截钩子：注入冻结上下文后交由下游 `handler` 发起请求。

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
        """异步模型调用拦截钩子：注入冻结上下文后交由下游异步 `handler` 发起请求。

        Args:
            request: 即将发往大模型的请求对象。
            handler: 下一层中间件或实际调用大模型的异步回调。

        Returns:
            ModelResponse[ResponseT]: 下游返回的大模型响应结果。
        """
        return await handler(self._inject_context(request))
