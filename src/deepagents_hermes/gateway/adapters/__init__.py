"""Built-in gateway channel adapters."""

from __future__ import annotations

from deepagents_hermes.gateway.adapters.http_webhook import (
    ChatRequest,
    HttpWebhookAdapter,
    create_http_app,
)
from deepagents_hermes.gateway.adapters.loopback import LoopbackAdapter
from deepagents_hermes.gateway.adapters.telegram_example import TelegramAdapter

__all__ = [
    "ChatRequest",
    "HttpWebhookAdapter",
    "LoopbackAdapter",
    "TelegramAdapter",
    "create_http_app",
]
