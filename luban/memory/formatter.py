"""冻结长期记忆快照的系统提示词格式化模块。

背景与职责：
    会话启动时，系统会从 `CuratedMemoryStore` 获取一份冻结的 `MEMORY.md` 与 `USER.md`
    快照，并将其拼入系统提示词。本模块负责把这份只读快照渲染成结构化的 Markdown 区块，
    附带 `memory` 工具的使用规范以及各区块的字符预算占用情况，方便模型在字符上限内
    及时合并或精简记忆，同时保持当前会话的系统提示词稳定不变。
"""

from __future__ import annotations


def _usage_line(label: str, text: str, limit: int) -> str:
    """生成带字符用量与占比统计的 Markdown 三级标题行。

    Args:
        label: 区块标题名称（如 `"MEMORY"` 或 `"USER PROFILE"`）。
        text: 该区块当前的文本内容。
        limit: 该区块允许的最大字符数；当小于等于 0 时占比显示为 `0%`。

    Returns:
        形如 `"### MEMORY (120/2200 chars, 5%)"` 的标题字符串（占比上限为 100%）。
    """
    used = len(text)
    pct = min(100, round(used * 100 / limit)) if limit > 0 else 0
    return f"### {label} ({used}/{limit} chars, {pct}%)"


def render_memory_system_block(
    snapshot: dict[str, str],
    *,
    memory_char_limit: int,
    user_char_limit: int,
) -> str:
    """将冻结的 `MEMORY.md` 和 `USER.md` 快照渲染为系统提示词 Markdown 区块。

    功能描述：
        从 `snapshot` 中读取 `"memory"` 与 `"user"` 文本（缺失或为空时展示为 `"(empty)"`），
        拼接操作指引、字符预算标题与正文内容，生成可直接注入系统提示词的文本块。

    Args:
        snapshot: 包含 `"memory"` 与 `"user"` 键的冻结记忆快照字典。
        memory_char_limit: `MEMORY.md` 的字符数上限。
        user_char_limit: `USER.md` 的字符数上限。

    Returns:
        由各分段以空行拼接而成的系统提示词记忆文本。
    """
    memory_text = snapshot.get("memory", "")
    user_text = snapshot.get("user", "")

    memory_body = memory_text if memory_text else "(empty)"
    user_body = user_text if user_text else "(empty)"

    sections = [
        "## Curated Memory (Session Snapshot)",
        (
            "Use the `memory` tool to save durable project facts, environment quirks, and "
            "user preferences. Keep entries concise, update or consolidate instead of duplicating, "
            "and never store API keys, tokens, or secrets. Writes persist to disk immediately "
            "and take effect in the system prompt on the next new session."
        ),
        _usage_line("MEMORY", memory_text, memory_char_limit),
        memory_body,
        _usage_line("USER PROFILE", user_text, user_char_limit),
        user_body,
    ]
    return "\n\n".join(sections)
