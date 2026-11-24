"""Session-frozen context discovery, personality, and prompt-injection scanning middleware."""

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

from deepagents_hermes.config import HermesPaths
from deepagents_hermes.security import ThreatScanner

logger = logging.getLogger(__name__)

_HERMES_MD_NAMES: tuple[str, ...] = (".hermes.md", "HERMES.md")
_AGENTS_MD_NAMES: tuple[str, ...] = ("AGENTS.md", "agents.md")
_NEUTRAL_PERSONALITIES = frozenset({"", "none", "default", "neutral"})

BUILTIN_PERSONALITIES: dict[str, str] = {
    "concise": "Be concise, direct, and technical. Lead with answers and omit filler.",
    "pirate": "Adopt a lively pirate persona ('Ahoy!') while keeping all technical output accurate.",
    "teacher": "Explain concepts step by step with clear examples and patient pedagogical clarity.",
    "reviewer": "Act as a rigorous senior engineer focused on correctness, edge cases, and risks.",
    "researcher": "Be analytical, evidence-driven, and explicit about assumptions and trade-offs.",
    "kawaii": "Use a warm, upbeat, encouraging tone while keeping code and facts accurate.",
    "shakespeare": "Speak with subtle Shakespearean flair while keeping technical details clear.",
}


class HermesContextState(AgentState):
    """State schema for `HermesContextMiddleware`."""

    frozen_context: NotRequired[Annotated[str, PrivateStateAttr]]


def _strip_bom_and_frontmatter(text: str, *, strip_frontmatter: bool) -> str:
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
    resolved = start.resolve()
    for candidate in (resolved, *resolved.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _search_dirs_within_git_boundary(workspace_dir: Path) -> list[Path]:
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
    findings = scanner.scan(text, scope="context")
    if not findings:
        return text
    rules = ", ".join(finding.rule_id for finding in findings)
    logger.warning("Blocked context source %s due to threat scan (%s)", label, rules)
    return f"[BLOCKED: {label} contained potential prompt injection ({rules}). Content not loaded.]"


class HermesContextMiddleware(AgentMiddleware[HermesContextState, ContextT, ResponseT]):
    """Load `SOUL.md`, personality, `.hermes.md`, and `AGENTS.md` once and freeze for cache."""

    trace_policy = TracePolicy(process_inputs=omit_payload)
    state_schema = HermesContextState

    def __init__(
        self,
        paths: HermesPaths,
        workspace_dir: Path,
        *,
        personality: str | None = None,
        max_file_chars: int = 20000,
        scanner: ThreatScanner | None = None,
    ) -> None:
        self._paths = paths
        self._workspace_dir = Path(workspace_dir)
        self._personality = personality
        self._max_file_chars = max_file_chars
        self._scanner = scanner or ThreatScanner()

    def _load_file_section(
        self,
        path: Path,
        *,
        label: str,
        strip_frontmatter: bool = False,
    ) -> str | None:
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

    def _load_personality_section(self) -> str | None:
        if not self._personality:
            return None
        raw_name = self._personality.strip()
        key = raw_name.lower()
        if key in _NEUTRAL_PERSONALITIES:
            return None

        persona_text: str | None = BUILTIN_PERSONALITIES.get(key)
        if (
            persona_text is None
            and "/" not in raw_name
            and "\\" not in raw_name
            and ".." not in raw_name
        ):
            personalities_dir = self._paths.home / "personalities"
            candidate = personalities_dir / f"{key}.md"
            if candidate.is_file() and candidate.resolve().is_relative_to(
                personalities_dir.resolve()
            ):
                try:
                    persona_text = _strip_bom_and_frontmatter(
                        candidate.read_text(encoding="utf-8"), strip_frontmatter=False
                    )
                except (OSError, UnicodeDecodeError) as exc:
                    logger.debug("Could not read personality file %s: %s", candidate, exc)

        if not persona_text:
            persona_text = f"Adopt the {raw_name!r} personality and tone."

        scanned = _scan_context_text(
            persona_text, label=f"personality:{raw_name}", scanner=self._scanner
        )
        return f"## Personality ({raw_name})\n\n{scanned}"

    def _build_frozen_context(self) -> str:
        sections: list[str] = []

        if soul_section := self._load_file_section(
            self._paths.soul_file, label="SOUL.md", strip_frontmatter=False
        ):
            sections.append(soul_section)

        if personality_section := self._load_personality_section():
            sections.append(personality_section)

        search_dirs = _search_dirs_within_git_boundary(self._workspace_dir)
        if hermes_section := self._load_nearest_section(
            search_dirs, _HERMES_MD_NAMES, strip_frontmatter=True
        ):
            sections.append(hermes_section)

        if agents_section := self._load_nearest_section(
            search_dirs, _AGENTS_MD_NAMES, strip_frontmatter=True
        ):
            sections.append(agents_section)

        if not sections:
            return ""
        return "# Project & Identity Context\n\n" + "\n\n".join(sections)

    def before_agent(
        self,
        state: HermesContextState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Discover and freeze context files once per conversation thread."""
        del runtime
        if state.get("frozen_context") is not None:
            return None
        return {"frozen_context": self._build_frozen_context()}

    async def abefore_agent(
        self,
        state: HermesContextState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Async hook to discover and freeze context files once per conversation thread."""
        return self.before_agent(state, runtime)

    def _inject_context(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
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
        """Append frozen context to the outgoing system message."""
        return handler(self._inject_context(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        """Async wrap model call appending frozen context to the outgoing system message."""
        return await handler(self._inject_context(request))
