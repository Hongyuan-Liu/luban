"""Workspace `@file/@dir` reference expansion and `!command` local shell execution."""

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

# Match `@path/to/file` at start of string or after whitespace, avoiding emails like `a@b.com`.
_AT_REF_RE = re.compile(r"(?:^|(?<=\s))@([^\s@,;!?()\[\]{}\"'，。、；：！？（）【】《》]+)")
_TRAILING_PUNCT = ".:-"


def list_workspace_paths(workspace_dir: Path, *, max_entries: int = 400) -> list[tuple[str, bool]]:
    """Return sorted `(relative_posix_path, is_dir)` entries inside `workspace_dir`."""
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
    return b"\x00" in sample


def expand_at_references(
    text: str,
    workspace_dir: Path,
    *,
    max_file_chars: int = 12_000,
    max_total_chars: int = 36_000,
) -> tuple[str, list[str]]:
    """Expand valid `@file` and `@dir` references inside `workspace_dir` into context blocks.

    Returns `(expanded_prompt, referenced_labels)`. Unknown or out-of-workspace `@tokens`
    are left untouched.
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
    """Execute a local `!command` in `workspace_dir` and return `(exit_code, output)`."""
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
    """Wrap a `!command` execution result for injection into the next agent turn."""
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
