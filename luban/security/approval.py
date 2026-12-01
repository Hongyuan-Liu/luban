"""Approval policy, session/permanent allowlists, and DeepAgents HITL adapter."""

from __future__ import annotations

import fnmatch
import os
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from langchain.agents.middleware import InterruptOnConfig
from langchain.agents.middleware.types import ToolCallRequest

from luban.config import LubanPaths, SecurityConfig, load_config, save_config
from luban.security.command_detector import (
    DangerMatch,
    DangerousCommandDetector,
    normalize_command,
)

# Frozen once at import time so runtime env mutations cannot escalate privileges.
_ENV_YOLO_FROZEN: bool = (
    os.environ.get("LUBAN_YOLO") or os.environ.get("DEEPAGENTS_HERMES_YOLO") or ""
).strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}


def _extract_command(tool_call: Mapping[str, Any]) -> str:
    args = tool_call.get("args")
    if not isinstance(args, Mapping):
        return ""
    raw = args.get("command", "")
    return raw if isinstance(raw, str) else ("" if raw is None else str(raw))


def _extract_session_id(runtime: Any) -> str:
    if runtime is None:
        return ""

    config = getattr(runtime, "config", None)
    if isinstance(config, Mapping):
        configurable = config.get("configurable")
        if isinstance(configurable, Mapping):
            candidate = configurable.get("session_id") or configurable.get("thread_id")
            if candidate:
                return str(candidate)

    context = getattr(runtime, "context", None)
    if isinstance(context, Mapping):
        candidate = context.get("session_id") or context.get("thread_id")
        if candidate:
            return str(candidate)
    elif context is not None:
        candidate = getattr(context, "session_id", None) or getattr(context, "thread_id", None)
        if candidate:
            return str(candidate)

    candidate = getattr(runtime, "session_id", None) or getattr(runtime, "thread_id", None)
    if candidate:
        return str(candidate)

    exec_info = getattr(runtime, "execution_info", None)
    if exec_info is not None:
        candidate = getattr(exec_info, "thread_id", None)
        if candidate:
            return str(candidate)

    return ""


_SHELL_CONTROL_RE = re.compile(r"&&|\|\||[;|&`\n]|\$\(|<\(|>\(")


def _matches_patterns(command: str, normalized: str, patterns: Sequence[str]) -> bool:
    stripped = command.strip()
    stripped_ops = _SHELL_CONTROL_RE.findall(stripped)
    normalized_ops = _SHELL_CONTROL_RE.findall(normalized)
    for pattern in patterns:
        if stripped == pattern or normalized == pattern:
            return True
        if fnmatch.fnmatchcase(stripped, pattern) or fnmatch.fnmatchcase(normalized, pattern):
            # Prevent wildcards like `*` from swallowing extra shell chaining/subshell ops.
            pattern_ops = _SHELL_CONTROL_RE.findall(pattern)
            if stripped_ops == pattern_ops and normalized_ops == pattern_ops:
                return True
    return False


class ApprovalPolicy:
    """Three-tier dangerous-command policy and `InterruptOnConfig` adapter."""

    def __init__(
        self,
        config: SecurityConfig,
        paths: LubanPaths | None = None,
        *,
        detector: DangerousCommandDetector | None = None,
    ) -> None:
        self.config = config
        self.paths = paths
        self.detector = detector or DangerousCommandDetector()
        self.yolo_mode: bool = bool(config.yolo_mode or _ENV_YOLO_FROZEN)
        self.approval_mode: Literal["prompt", "auto_allow", "deny_dangerous"] = config.approval_mode
        self._permanent_patterns: list[str] = list(
            dict.fromkeys(p.strip() for p in config.allowed_command_patterns if p.strip())
        )
        self._session_patterns: dict[str, list[str]] = {}

    @property
    def permanent_patterns(self) -> tuple[str, ...]:
        """Return currently loaded permanent allowlist patterns."""
        return tuple(self._permanent_patterns)

    def copy_runtime_approvals_from(self, other: ApprovalPolicy) -> None:
        """Preserve session and permanent allowlists from *other* across bundle rebuilds."""
        for sid, patterns in other._session_patterns.items():
            for pat in patterns:
                self.approve_for_session(pat, session_id=sid)
        for pat in other._permanent_patterns:
            if pat not in self._permanent_patterns:
                self._permanent_patterns.append(pat)

    def session_patterns(self, session_id: str) -> tuple[str, ...]:
        """Return session-scoped allowlist patterns for `session_id`."""
        return tuple(self._session_patterns.get(session_id, ()))

    def is_dangerous(self, command: str) -> list[DangerMatch]:
        """Detect dangerous command patterns in `command`."""
        return self.detector.detect(command)

    def is_allowed(self, command: str, session_id: str = "") -> bool:
        """Return whether `command` is allowed to run without further approval."""
        if self.yolo_mode or self.approval_mode == "auto_allow":
            return True

        normalized = normalize_command(command)
        if not normalized:
            return True

        if _matches_patterns(command, normalized, self._permanent_patterns):
            return True

        session_list = self._session_patterns.get(session_id, ())
        if session_list and _matches_patterns(command, normalized, session_list):
            return True

        return not self.is_dangerous(command)

    def approve_for_session(self, pattern_or_cmd: str, session_id: str) -> None:
        """Allow `pattern_or_cmd` (literal or fnmatch glob) for `session_id`."""
        cleaned = pattern_or_cmd.strip()
        if not cleaned:
            raise ValueError("Approval pattern must not be empty.")
        patterns = self._session_patterns.setdefault(session_id, [])
        if cleaned not in patterns:
            patterns.append(cleaned)

    def approve_permanently(self, pattern: str) -> None:
        """Allow `pattern` permanently and persist it to `config.yaml` when `paths` is set."""
        cleaned = pattern.strip()
        if not cleaned:
            raise ValueError("Approval pattern must not be empty.")
        if cleaned not in self._permanent_patterns:
            self._permanent_patterns.append(cleaned)
        if cleaned not in self.config.allowed_command_patterns:
            self.config.allowed_command_patterns.append(cleaned)

        if self.paths is not None:
            persisted = load_config(self.paths)
            if cleaned not in persisted.security.allowed_command_patterns:
                persisted.security.allowed_command_patterns.append(cleaned)
                save_config(self.paths, persisted)

    def should_interrupt(self, request: ToolCallRequest) -> bool:
        """Predicate for `InterruptOnConfig(when=...)` controlling HITL interruption."""
        if self.yolo_mode or self.approval_mode != "prompt":
            return False
        command = _extract_command(request.tool_call)
        session_id = _extract_session_id(request.runtime)
        return not self.is_allowed(command, session_id=session_id)

    def describe_command(
        self,
        request_or_tool_call: ToolCallRequest | Mapping[str, Any],
        state: Any = None,
        runtime: Any = None,
    ) -> str:
        """Format a human-readable approval description for `InterruptOnConfig`.

        Supports both `ToolCallRequest` (direct calls) and the `(tool_call, state, runtime)`
        signature used by LangChain's `HumanInTheLoopMiddleware` description factory.
        """
        del state, runtime
        tool_call = (
            request_or_tool_call
            if isinstance(request_or_tool_call, Mapping)
            else request_or_tool_call.tool_call
        )
        command = _extract_command(tool_call)
        matches = self.is_dangerous(command)
        if not matches:
            return f"Command execution requires approval:\n  Command: {command}"

        reasons = "\n".join(
            f"  - [{match.category}:{match.pattern_key}] {match.reason}" for match in matches
        )
        return (
            "Dangerous command requires approval:\n"
            f"  Command: {command}\n"
            f"  Matched rules:\n{reasons}"
        )

    def to_interrupt_on(self) -> dict[str, InterruptOnConfig] | None:
        """Build DeepAgents/LangChain `interrupt_on` mapping when in `prompt` mode."""
        if self.yolo_mode or self.approval_mode != "prompt":
            return None
        return {
            "execute": InterruptOnConfig(
                allowed_decisions=["approve", "edit", "reject"],
                when=self.should_interrupt,
                description=self.describe_command,  # type: ignore[typeddict-item]
            )
        }
