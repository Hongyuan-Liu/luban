"""严格只读的 `git_inspect` LangChain 工具实现。

本模块面向隔离代码审查场景（如只读的 reviewer 子 Agent），提供受限的 Git 仓库状态查询能力。
为了防止审查过程意外修改工作区或执行任意 Git 子命令，模块通过 `_GIT_COMMANDS` 白名单把允许的
操作固定为 `status`、`diff`、`staged_diff` 和 `log` 四项只读命令，并设置 `GIT_OPTIONAL_LOCKS=0`、
固定 10 秒子进程超时以及 24,000 字符输出截断，同时对非 Git 目录、无提交记录和命令缺失等情况
返回可读提示文本而非抛出未捕获异常。
"""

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
    """将超出长度上限的命令输出截断到 `_MAX_OUTPUT_CHARS` 字符并附加截断提示。

    Args:
        text: 原始命令输出文本。

    Returns:
        未超限时返回原文；超限时返回前 `_MAX_OUTPUT_CHARS` 个字符及截断标记。
    """
    if len(text) <= _MAX_OUTPUT_CHARS:
        return text
    return f"{text[:_MAX_OUTPUT_CHARS]}\n... [truncated at {_MAX_OUTPUT_CHARS} chars]"


def create_git_inspect_tool(workspace_dir: Path) -> BaseTool:
    """创建绑定到指定工作区目录的只读 `git_inspect` 工具实例。

    功能描述:
        将 `workspace_dir` 解析为绝对路径后封装进 `git_inspect` 工具闭包中。
        工具执行时仅允许调用 `_GIT_COMMANDS` 预定义的只读 Git 命令，强制关闭可选锁
        并限定超时与最大返回字符数，避免影响外部 Git 进程或撑爆模型上下文。

    Args:
        workspace_dir: 目标工作区根目录路径，工具内所有 Git 命令均在此目录执行。

    Returns:
        可直接注册给 LangChain / DeepAgents 使用的 `BaseTool` 实例（工具名 `git_inspect`）。
    """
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
