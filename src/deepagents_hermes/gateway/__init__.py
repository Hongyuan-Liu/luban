"""Multi-channel gateway host, session router, and channel adapters."""

from __future__ import annotations

from deepagents_hermes.gateway.adapters import (
    ChatRequest,
    HttpWebhookAdapter,
    LoopbackAdapter,
    TelegramAdapter,
    create_http_app,
)
from deepagents_hermes.gateway.host import GatewayHost
from deepagents_hermes.gateway.protocol import (
    ChannelAdapter,
    IncomingMessage,
    MessageHandler,
    OutgoingMessage,
)
from deepagents_hermes.gateway.router import (
    GatewayRuntimes,
    SessionRouter,
    WebhookRuntimeNotConfiguredError,
    build_gateway_runtimes,
)

__all__ = [
    "ChannelAdapter",
    "ChatRequest",
    "GatewayHost",
    "GatewayRuntimes",
    "HttpWebhookAdapter",
    "IncomingMessage",
    "LoopbackAdapter",
    "MessageHandler",
    "OutgoingMessage",
    "SessionRouter",
    "TelegramAdapter",
    "WebhookRuntimeNotConfiguredError",
    "build_gateway_runtimes",
    "create_http_app",
]
