"""Channel adapter protocol and platform-agnostic gateway message dataclasses."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass(slots=True)
class IncomingMessage:
    """Normalized inbound message delivered from any channel adapter to `SessionRouter`."""

    platform: str
    chat_id: str
    user_id: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    is_webhook: bool = False


@dataclass(slots=True)
class OutgoingMessage:
    """Normalized outbound reply or scheduled notification routed to a channel adapter."""

    platform: str
    chat_id: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    is_webhook: bool = False


MessageHandler = Callable[[IncomingMessage], Awaitable[OutgoingMessage | None]]


@runtime_checkable
class ChannelAdapter(Protocol):
    """Minimal async interface implemented by all gateway channel adapters."""

    name: str

    async def start(self, on_message: MessageHandler) -> None:
        """Begin listening for inbound events and dispatching them via `on_message`."""
        ...

    async def stop(self) -> None:
        """Stop receiving events and release underlying network/task resources."""
        ...

    async def send(self, outgoing: OutgoingMessage) -> None:
        """Deliver an outbound message to the target chat on this platform."""
        ...


__all__ = [
    "ChannelAdapter",
    "IncomingMessage",
    "MessageHandler",
    "OutgoingMessage",
]
