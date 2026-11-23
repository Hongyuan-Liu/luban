"""In-memory loopback adapter for tests, local demonstrations, and cron delivery."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from deepagents_hermes.gateway.protocol import IncomingMessage, MessageHandler, OutgoingMessage

logger = logging.getLogger(__name__)


class LoopbackAdapter:
    """In-memory `ChannelAdapter` recording outbound messages and bridging inbound queues."""

    def __init__(self, *, name: str = "loopback") -> None:
        self.name = name
        self.sent_messages: list[OutgoingMessage] = []
        self.incoming_queue: asyncio.Queue[IncomingMessage] = asyncio.Queue()
        self.outgoing_queue: asyncio.Queue[OutgoingMessage] = asyncio.Queue()
        self._on_message: MessageHandler | None = None
        self._consumer_task: asyncio.Task[None] | None = None
        self._dispatch_tasks: set[asyncio.Task[None]] = set()

    async def _handle_message(self, handler: MessageHandler, message: IncomingMessage) -> None:
        try:
            reply = await handler(message)
            if reply is not None:
                await self.send(reply)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Loopback message handling failed for chat_id=%s", message.chat_id)

    async def _consume_loop(self) -> None:
        while True:
            message = await self.incoming_queue.get()
            handler = self._on_message
            if handler is None:
                continue
            task = asyncio.create_task(self._handle_message(handler, message))
            self._dispatch_tasks.add(task)
            task.add_done_callback(self._dispatch_tasks.discard)

    async def start(self, on_message: MessageHandler) -> None:
        """Register `on_message` and start consuming messages queued on `incoming_queue`."""
        self._on_message = on_message
        if self._consumer_task is None or self._consumer_task.done():
            self._consumer_task = asyncio.create_task(self._consume_loop())

    async def stop(self) -> None:
        """Stop the queue consumer and cancel any in-flight dispatch tasks cleanly."""
        if self._consumer_task is not None and not self._consumer_task.done():
            self._consumer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._consumer_task
        self._consumer_task = None

        for task in list(self._dispatch_tasks):
            if not task.done():
                task.cancel()
        for task in list(self._dispatch_tasks):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._dispatch_tasks.clear()
        self._on_message = None

    async def send(self, outgoing: OutgoingMessage) -> None:
        """Record `outgoing` into `sent_messages` and `outgoing_queue`."""
        self.sent_messages.append(outgoing)
        await self.outgoing_queue.put(outgoing)

    async def enqueue(self, message: IncomingMessage) -> None:
        """Push an inbound message onto `incoming_queue` for async consumption."""
        await self.incoming_queue.put(message)

    async def inject(
        self,
        chat_id: str,
        text: str,
        *,
        user_id: str = "local",
        metadata: dict[str, Any] | None = None,
    ) -> OutgoingMessage | None:
        """Synchronously dispatch a message through the active `on_message` handler."""
        if self._on_message is None:
            raise RuntimeError("LoopbackAdapter must be started before calling inject().")
        incoming = IncomingMessage(
            platform=self.name,
            chat_id=chat_id,
            user_id=user_id,
            text=text,
            metadata=dict(metadata or {}),
        )
        reply = await self._on_message(incoming)
        if reply is not None:
            await self.send(reply)
        return reply


__all__ = ["LoopbackAdapter"]
