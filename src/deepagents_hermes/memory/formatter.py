"""System prompt formatting for frozen curated memory blocks."""

from __future__ import annotations


def _usage_line(label: str, text: str, limit: int) -> str:
    used = len(text)
    pct = min(100, round(used * 100 / limit)) if limit > 0 else 0
    return f"### {label} ({used}/{limit} chars, {pct}%)"


def render_memory_system_block(
    snapshot: dict[str, str],
    *,
    memory_char_limit: int,
    user_char_limit: int,
) -> str:
    """Render frozen `MEMORY.md` and `USER.md` sections with usage budgets and guidance."""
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
