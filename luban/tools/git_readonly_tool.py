"""Strictly read-only `git_inspect` LangChain tool for isolated code review."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Literal

from langchain_core.tools import BaseTool, tool

GitInspectAction = Literal["status", "diff", "staged_diff", "log"]

_GIT_SUBPROCESS_TIMEOUT_SECONDS = 10
_MAX_OUTPUT_CHARS = 24_000

_GIT_COMMANDS: dict[str, tuple[str, ...]] = {
    "status": ("git", "status", "--short"),
    "diff": ("git", "diff"),
    "staged_diff": ("git", "diff", "--cached"),
    "log": ("git", "log", "-n", "10", "--oneline"),
}


def _truncate_output(text: str) -> str:
    if len(text) <= _MAX_OUTPUT_CHARS:
        return text
    return f"{text[:_MAX_OUTPUT_CHARS]}\n... [truncated at {_MAX_OUTPUT_CHARS} chars]"


def create_git_inspect_tool(workspace_dir: Path) -> BaseTool:
    """Create a strictly read-only `git_inspect` tool bound to *workspace_dir*."""
    root = workspace_dir.resolve()

    @tool("git_inspect")
    def git_inspect_tool(action: GitInspectAction) -> str:
        """Inspect git repository state in the workspace (strictly read-only).

        Args:
            action: Read-only git query to run:
                - "status": short working-tree status (`git status --short`)
                - "diff": unstaged working-tree diff (`git diff`)
                - "staged_diff": staged index diff (`git diff --cached`)
                - "log": last 10 commits (`git log -n 10 --oneline`)
        """
        cmd = _GIT_COMMANDS.get(action)
        if cmd is None:
            allowed = ", ".join(_GIT_COMMANDS)
            return f"Invalid git_inspect action {action!r}. Allowed actions: {allowed}."

        if not root.is_dir():
            return f"Workspace directory does not exist: {root}"

        try:
            proc = subprocess.run(
                list(cmd),
                cwd=root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"},
                timeout=_GIT_SUBPROCESS_TIMEOUT_SECONDS,
                check=False,
            )
        except FileNotFoundError:
            return "git executable not found in PATH; git_inspect is unavailable."
        except subprocess.TimeoutExpired:
            return f"git_inspect timed out after {_GIT_SUBPROCESS_TIMEOUT_SECONDS}s."

        stderr = (proc.stderr or "").strip()
        stdout = (proc.stdout or "").strip()

        if proc.returncode != 0:
            lowered_err = stderr.lower()
            if "not a git repository" in lowered_err:
                return "Workspace is not a git repository; git_inspect is unavailable."
            if "does not have any commits yet" in lowered_err or "unknown revision" in lowered_err:
                return "No git commits yet in this repository."
            return _truncate_output(
                f"git_inspect failed (exit {proc.returncode}): {stderr or stdout}"
            )

        if not stdout:
            return "(no output — working tree clean or no matching changes)"
        return _truncate_output(stdout)

    return git_inspect_tool


__all__ = ["GitInspectAction", "create_git_inspect_tool"]
