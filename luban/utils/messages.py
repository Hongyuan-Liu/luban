"""Canonical message content text extraction shared across runtime and middleware."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def extract_text(content: Any, *, list_join: str = "") -> str:
    """Extract plain text from LangChain message content (string or structured content blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return list_join.join(parts)
    return "" if content is None else str(content)


__all__ = ["extract_text"]
