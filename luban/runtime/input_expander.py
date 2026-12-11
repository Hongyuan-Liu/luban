"""用户输入快捷语法预处理：支持 `@文件/@目录` 上下文展开与 `!命令` 本地 Shell 执行。

背景与痛点：
    在终端或 Web 对话中，用户经常想把某个工作区文件、目录结构或本地命令输出直接带给模型。
    如果全靠模型多轮调工具自己去读，不仅多花轮次和延迟，还容易漏掉用户明确指代的路径；
    同时必须防住两类边界问题：不能把邮箱（如 `a@b.com`）误判为 `@路径`，也不能允许
    `@../secret.txt` 越过 `workspace_dir` 边界读取外部文件。

核心设计：
    - `list_workspace_paths` 为输入补全提供过滤掉构建产物与缓存目录后的相对路径列表；
    - `expand_at_references` 仅匹配句首或空白后的 `@路径`，校验路径位于 `workspace_dir` 内后，
      在单文件和总量字符预算内把文件内容或目录列表拼成 `<attached_references>` 附在原输入后；
    - `run_local_shell` 与 `format_shell_context` 负责在工作区内超时受控地执行 `!命令`，并将
      退出码和截断后的输出封装成 `<local_shell_output>` 供下一轮对话引用。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from pathlib import Path

_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "dist",
        "build",
        ".idea",
        ".vscode",
        ".superpowers",
    }
)

_AT_REF_RE = re.compile(r"(?:^|(?<=\s))@([^\s@,;!?()\[\]{}\"'，。、；：！？（）【】《》]+)")
_TRAILING_PUNCT = ".:-"


def list_workspace_paths(workspace_dir: Path, *, max_entries: int = 400) -> list[tuple[str, bool]]:
    """遍历 `workspace_dir`，返回排序后的 `(相对POSIX路径, 是否为目录)` 列表。

    功能描述：
        用于终端 `@` 路径补全。遍历时自动跳过 `_IGNORED_DIRS` 中的缓存/依赖目录、
        `*.egg-info` 目录以及 `.pyc`/`.pyo` 编译文件；目录项以 `/` 结尾，达到 `max_entries`
        后提前截断，避免超大仓库拖慢补全。

    Args:
        workspace_dir: 工作区根目录路径。
        max_entries: 最多返回的条目数量，默认 `400`。

    Returns:
        list[tuple[str, bool]]: 条目列表，每项为 `(relative_posix_path, is_dir)`；
            若 `workspace_dir` 不是有效目录则返回空列表。
    """
    root = workspace_dir.resolve()
    if not root.is_dir():
        return []
    entries: list[tuple[str, bool]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if d not in _IGNORED_DIRS and not d.endswith(".egg-info")
        )
        cur = Path(dirpath)
        rel_dir = cur.relative_to(root)
        for d in dirnames:
            rel = (rel_dir / d).as_posix()
            entries.append((f"{rel}/", True))
            if len(entries) >= max_entries:
                return entries
        for fname in sorted(filenames):
            if fname.endswith((".pyc", ".pyo")):
                continue
            rel = (rel_dir / fname).as_posix()
            entries.append((rel, False))
            if len(entries) >= max_entries:
                return entries
    return entries


def _is_binary_bytes(sample: bytes) -> bool:
    """通过是否包含空字节 `\\x00` 快速判断字节样本是否属于二进制文件。

    Args:
        sample: 待检测的文件头部字节切片。

    Returns:
        bool: 含有 `\\x00` 时返回 `True`，否则返回 `False`。
    """
    return b"\x00" in sample


def expand_at_references(
    text: str,
    workspace_dir: Path,
    *,
    max_file_chars: int = 12_000,
    max_total_chars: int = 36_000,
) -> tuple[str, list[str]]:
    """将用户输入中合法的 `@文件` 和 `@目录` 引用展开为附加上下文块。

    功能描述：
        使用 `_AT_REF_RE` 仅匹配位于字符串开头或空白后的 `@token`（避免误匹配 `a@b.com` 等邮箱），
        去除尾部标点（`.:-`）与前导 `./` 后去重，并校验解析后的绝对路径必须落在 `workspace_dir`
        之内且真实存在；越界或不存在的 `@token` 保持原样不展开。
        对文件：检测前 4096 字节，二进制文件仅写入大小占位标签，文本文件按 UTF-8 解码并在
        `min(max_file_chars, 剩余总预算)` 内截断，包裹为 `<referenced_file>`；
        对目录：列出最多 60 个非忽略直接子项（目录在前、文件名按小写排序），包裹为
        `<referenced_directory>`。最终把所有块放入 `<attached_references>` 附在原文本之后。

    Args:
        text: 原始用户输入文本。
        workspace_dir: 允许读取的工作区根目录。
        max_file_chars: 单个文本文件允许展开的最大字符数，默认 `12_000`。
        max_total_chars: 本次展开所有引用块的累计最大字符预算，默认 `36_000`。

    Returns:
        tuple[str, list[str]]: `(expanded_prompt, referenced_labels)`；若未命中任何有效引用，
            返回 `(原文本, [])`。
    """
    root = workspace_dir.resolve()
    seen: set[str] = set()
    blocks: list[str] = []
    labels: list[str] = []
    used_chars = 0

    for match in _AT_REF_RE.finditer(text):
        raw_token = match.group(1).rstrip(_TRAILING_PUNCT)
        if not raw_token:
            continue
        cleaned = raw_token.lstrip("./") if raw_token.startswith("./") else raw_token
        if not cleaned or cleaned in seen:
            continue
        candidate = (root / cleaned).resolve()
        try:
            rel = candidate.relative_to(root).as_posix()
        except ValueError:
            continue
        if not candidate.exists():
            continue
        seen.add(cleaned)

        remaining = max_total_chars - used_chars
        if remaining <= 0:
            break

        if candidate.is_file():
            try:
                raw_bytes = candidate.read_bytes()
            except OSError:
                continue
            if _is_binary_bytes(raw_bytes[:4096]):
                block = f'<referenced_file path="{rel}">[binary file, {len(raw_bytes)} bytes]</referenced_file>'
            else:
                content = raw_bytes.decode("utf-8", errors="replace")
                limit = min(max_file_chars, remaining)
                if len(content) > limit:
                    content = f"{content[:limit]}\n... [truncated {len(content) - limit} chars] ..."
                block = f'<referenced_file path="{rel}">\n{content}\n</referenced_file>'
            blocks.append(block)
            labels.append(rel)
            used_chars += len(block)
        elif candidate.is_dir():
            try:
                children = sorted(
                    candidate.iterdir(),
                    key=lambda p: (not p.is_dir(), p.name.lower()),
                )
            except OSError:
                continue
            listing_lines: list[str] = []
            for child in children:
                if child.name in _IGNORED_DIRS:
                    continue
                suffix = "/" if child.is_dir() else ""
                listing_lines.append(f"  {child.name}{suffix}")
                if len(listing_lines) >= 60:
                    listing_lines.append("  ... (more entries omitted)")
                    break
            listing = "\n".join(listing_lines) if listing_lines else "  (empty directory)"
            dir_label = f"{rel}/" if rel != "." else "./"
            block = f'<referenced_directory path="{dir_label}">\n{listing}\n</referenced_directory>'
            blocks.append(block)
            labels.append(dir_label)
            used_chars += len(block)

    if not blocks:
        return text, []

    attached = "\n\n".join(blocks)
    expanded = f"{text}\n\n<attached_references>\n{attached}\n</attached_references>"
    return expanded, labels


async def run_local_shell(
    command: str,
    workspace_dir: Path,
    *,
    timeout: int = 60,
    max_output_chars: int = 8_000,
) -> tuple[int, str]:
    """在 `workspace_dir` 中异步执行本地 `!command` 并捕获退出码与输出。

    功能描述：
        通过 `asyncio.create_subprocess_shell` 启动子进程，将标准错误合并到标准输出；若超过
        `timeout` 秒未结束，主动 kill 并回收子进程，返回退出码 `124` 与中文超时提示。正常结束
        时按 UTF-8 解码，超出 `max_output_chars` 的部分截断并附省略字符数说明。

    Args:
        command: 待执行的 Shell 命令字符串（不含前导 `!`）。
        workspace_dir: 子进程运行的工作目录。
        timeout: 命令最大执行秒数，默认 `60`。
        max_output_chars: 返回输出允许保留的最大字符数，默认 `8_000`。

    Returns:
        tuple[int, str]: `(exit_code, output)`，其中 `output` 已去除末尾空白字符。
    """
    proc = await asyncio.create_subprocess_shell(
        command,
        cwd=str(workspace_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        raw_out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            await proc.communicate()
        return 124, f"[命令执行超时（>{timeout}s），已中止]"

    output = raw_out.decode("utf-8", errors="replace")
    if len(output) > max_output_chars:
        omitted = len(output) - max_output_chars
        output = f"{output[:max_output_chars]}\n... [输出已截断，省略 {omitted} 字符] ..."
    return int(proc.returncode or 0), output.rstrip()


def format_shell_context(command: str, exit_code: int, output: str) -> str:
    """将本地 `!command` 的执行结果封装为可注入下一轮对话的 XML 上下文块。

    Args:
        command: 已执行的原始 Shell 命令。
        exit_code: 进程退出码。
        output: 捕获到的标准输出与标准错误文本；为空时自动填入 `"(no output)"`。

    Returns:
        str: 包裹在 `<local_shell_output>` 标签内的格式化文本。
    """
    body = output if output else "(no output)"
    return (
        f'<local_shell_output command="{command}" exit_code="{exit_code}">\n'
        f"{body}\n"
        "</local_shell_output>"
    )


__all__ = [
    "expand_at_references",
    "format_shell_context",
    "list_workspace_paths",
    "run_local_shell",
]
