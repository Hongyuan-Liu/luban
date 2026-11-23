"""Lightweight `httpx` long-polling Telegram Bot API reference `ChannelAdapter`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Sequence

import httpx

from deepagents_hermes.gateway.protocol import IncomingMessage, MessageHandler, OutgoingMessage

logger = logging.getLogger(__name__)

_TELEGRAM_MAX_MESSAGE_CHARS = 4096
_STOP_CMD_RE = re.compile(r"^/stop(?:\s+.*)?$", re.IGNORECASE)


def _chunk_text(text: str, limit: int = _TELEGRAM_MAX_MESSAGE_CHARS) -> list[str]:
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    return [text[idx : idx + limit] for idx in range(0, len(text), limit)]


class TelegramAdapter:
    """Reference long-polling Telegram Bot API adapter using `httpx.AsyncClient`."""

    def __init__(
        self,
        bot_token: str,
        *,
        poll_timeout: int = 20,
        allowed_chat_ids: Sequence[str | int] | None = None,
        api_base_url: str = "https://api.telegram.org",
        client: httpx.AsyncClient | None = None,
        name: str = "telegram",
    ) -> None:
        cleaned_token = bot_token.strip()
        if not cleaned_token:
            raise ValueError("Telegram bot token must not be empty.")
        self.name = name
        self._bot_token = cleaned_token
        self.poll_timeout = max(0, int(poll_timeout))
        self._allowed_chat_ids = (
            {str(cid) for cid in allowed_chat_ids} if allowed_chat_ids is not None else None
        )
        self._api_base_url = api_base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client
        self._offset: int | None = None
        self._stop_event = asyncio.Event()
        self._poll_task: asyncio.Task[None] | None = None
        self._dispatch_tasks: set[asyncio.Task[None]] = set()

    def _ensure_client(self) -> httpx.AsyncClient:
        if self._client is None:
            timeout = float(self.poll_timeout + 10)
            self._client = httpx.AsyncClient(timeout=timeout)
        return self._client

    def _endpoint(self, method: str) -> str:
        return f"{self._api_base_url}/bot{self._bot_token}/{method}"

    def _parse_incoming(self, update: dict[str, object]) -> IncomingMessage | None:
        raw_message = update.get("message") or update.get("edited_message")
        if not isinstance(raw_message, dict):
            return None
        text = raw_message.get("text")
        if not isinstance(text, str) or not text.strip():
            return None
        chat = raw_message.get("chat")
        if not isinstance(chat, dict) or chat.get("id") is None:
            return None
        chat_id = str(chat["id"])
        if self._allowed_chat_ids is not None and chat_id not in self._allowed_chat_ids:
            logger.warning("Ignoring Telegram message from unauthorized chat_id=%s", chat_id)
            return None
        sender = raw_message.get("from")
        user_id = (
            str(sender["id"])
            if isinstance(sender, dict) and sender.get("id") is not None
            else chat_id
        )
        return IncomingMessage(
            platform=self.name,
            chat_id=chat_id,
            user_id=user_id,
            text=text,
            metadata={
                "update_id": update.get("update_id"),
                "message_id": raw_message.get("message_id"),
            },
        )

    async def _fetch_updates(self) -> list[dict[str, object]]:
        client = self._ensure_client()
        params: dict[str, int] = {"timeout": self.poll_timeout}
        if self._offset is not None:
            params["offset"] = self._offset
        response = await client.get(self._endpoint("getUpdates"), params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or not payload.get("ok"):
            return []
        updates = payload.get("result")
        if not isinstance(updates, list):
            return []
        parsed: list[dict[str, object]] = []
        for item in updates:
            if not isinstance(item, dict):
                continue
            update_id = item.get("update_id")
            if isinstance(update_id, int):
                self._offset = max(self._offset or 0, update_id + 1)
            parsed.append(item)
        return parsed

    async def _dispatch_and_reply(
        self,
        on_message: MessageHandler,
        incoming: IncomingMessage,
    ) -> OutgoingMessage | None:
        reply = await on_message(incoming)
        if reply is not None and reply.text:
            await self.send(reply)
        return reply

    async def _dispatch_safely(
        self,
        on_message: MessageHandler,
        incoming: IncomingMessage,
    ) -> None:
        try:
            await self._dispatch_and_reply(on_message, incoming)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Telegram message dispatch failed for chat_id=%s", incoming.chat_id)

    async def poll_once(self, on_message: MessageHandler) -> list[OutgoingMessage]:
        """Execute one `getUpdates` poll cycle and await replies sequentially."""
        replies: list[OutgoingMessage] = []
        for update in await self._fetch_updates():
            incoming = self._parse_incoming(update)
            if incoming is None:
                continue
            reply = await self._dispatch_and_reply(on_message, incoming)
            if reply is not None:
                replies.append(reply)
        return replies

    async def _poll_loop(self, on_message: MessageHandler) -> None:
        while not self._stop_event.is_set():
            try:
                updates = await self._fetch_updates()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Telegram getUpdates poll failed; backing off briefly")
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=2.0)
                except TimeoutError:
                    continue
                break

            for update in updates:
                incoming = self._parse_incoming(update)
                if incoming is None:
                    continue
                if _STOP_CMD_RE.match(incoming.text.strip()):
                    await self._dispatch_safely(on_message, incoming)
                else:
                    task = asyncio.create_task(self._dispatch_safely(on_message, incoming))
                    self._dispatch_tasks.add(task)
                    task.add_done_callback(self._dispatch_tasks.discard)

            if self.poll_timeout == 0 and not updates:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=0.05)
                except TimeoutError:
                    continue

    async def start(self, on_message: MessageHandler) -> None:
        """Start background `getUpdates` long polling."""
        self._ensure_client()
        self._stop_event = asyncio.Event()
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop(on_message))

    async def stop(self) -> None:
        """Stop long polling, cancel in-flight dispatch tasks, and close owned `httpx` client."""
        self._stop_event.set()
        if self._poll_task is not None and not self._poll_task.done():
            self._poll_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._poll_task
        self._poll_task = None

        for task in list(self._dispatch_tasks):
            if not task.done():
                task.cancel()
        for task in list(self._dispatch_tasks):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._dispatch_tasks.clear()

        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None

    async def send(self, outgoing: OutgoingMessage) -> None:
        """Send an outbound message to `outgoing.chat_id`, chunking at Telegram's 4096-char cap."""
        client = self._ensure_client()
        for chunk in _chunk_text(outgoing.text):
            resp = await client.post(
                self._endpoint("sendMessage"),
                json={"chat_id": outgoing.chat_id, "text": chunk},
            )
            resp.raise_for_status()


__all__ = ["TelegramAdapter"]
