"""消息纯文本提取工具模块。

不同大模型接口返回的 LangChain 消息 `content` 可能是纯字符串、包含多个内容块的列表
（元素为字符串或带 `text` 字段的字典），也可能是 `None` 或其他对象。本模块提供统一的
纯文本提取函数，供运行时和中间件一致地解析消息正文。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def extract_text(content: Any, *, list_join: str = "") -> str:
    """从 LangChain 消息的 `content` 字段中提取纯文本。

    功能描述：
        - 若 `content` 为字符串，直接原样返回；
        - 若 `content` 为列表，遍历其中每一项，收集字符串元素以及映射对象中字符串类型的
          `text` 字段，并用 `list_join` 拼接返回；
        - 若 `content` 为 `None`，返回空字符串；其他类型则回退为 `str(content)`。

    Args:
        content: LangChain 消息对象的 `content` 值，可以是字符串、内容块列表、`None` 或其他对象。
        list_join: 当 `content` 为列表时用于连接各文本片段的分隔符，默认为空字符串。

    Returns:
        str: 提取并拼接后的纯文本内容。
    """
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
