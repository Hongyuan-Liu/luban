"""Unified `GatewayHost` managing adapters, signal shutdown, and `CronDeliverer` routing."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
from collections.abc import Sequence

from deepagents_hermes.cron import CronJob, CronScheduler
from deepagents_hermes.gateway.protocol import ChannelAdapter, IncomingMessage, OutgoingMessage
from deepagents_hermes.gateway.router import SessionRouter

logger = logging.getLogger(__name__)


class GatewayHost:
    """Single-event-loop host coordinating channel adapters, `SessionRouter`, and cron."""

    def __init__(
        self,
        router: SessionRouter,
        adapters: Sequence[ChannelAdapter],
        *,
        cron_scheduler: CronScheduler | None = None,
    ) -> None:
        self.router = router
        self.adapters = list(adapters)
        self._adapters: dict[str, ChannelAdapter] = {}
        for adapter in self.adapters:
            if adapter.name in self._adapters:
                raise ValueError(f"Duplicate gateway adapter name: {adapter.name!r}")
            self._adapters[adapter.name] = adapter
        self.cron_scheduler = cron_scheduler
        if self.cron_scheduler is not None and self.cron_scheduler.deliverer is None:
            self.cron_scheduler.deliverer = self
        self._stop_event = asyncio.Event()
        self._cron_task: asyncio.Task[None] | None = None
        self._started = False

    async def handle_incoming(self, message: IncomingMessage) -> OutgoingMessage:
        """Route an inbound message from any channel adapter through `SessionRouter`."""
        return await self.router.dispatch(message)

    async def deliver(self, target: str, text: str, *, job: CronJob) -> None:
        """Implement `CronDeliverer`, routing `'platform:chat_id'` targets to adapters."""
        cleaned = (target or "").strip()
        if not cleaned or cleaned == "local" or ":" not in cleaned:
            logger.info("Cron delivery [%s] (%s): %s", cleaned or "local", job.name, text[:120])
            return

        platform, chat_id = cleaned.split(":", 1)
        adapter = self._adapters.get(platform)
        if adapter is None:
            logger.warning(
                "Cron delivery target %r references unknown adapter %r (job=%s); logging locally: %s",
                cleaned,
                platform,
                job.name,
                text[:120],
            )
            return

        await adapter.send(
            OutgoingMessage(
                platform=platform,
                chat_id=chat_id,
                text=text,
                metadata={"cron_job_id": job.id, "cron_job_name": job.name},
            )
        )

    async def start(self) -> None:
        """Start all registered adapters and the optional embedded `CronScheduler`."""
        if self._started:
            return
        self._stop_event = asyncio.Event()
        started_adapters: list[ChannelAdapter] = []
        try:
            for adapter in self.adapters:
                await adapter.start(self.handle_incoming)
                started_adapters.append(adapter)
            if self.cron_scheduler is not None:
                self._cron_task = asyncio.create_task(
                    self.cron_scheduler.run_forever(self._stop_event)
                )
        except Exception:
            for adapter in reversed(started_adapters):
                with contextlib.suppress(Exception):
                    await adapter.stop()
            raise
        self._started = True

    async def stop(self) -> None:
        """Signal shutdown and gracefully stop cron scheduling and all adapters."""
        self._stop_event.set()
        if self._cron_task is not None:
            if not self._cron_task.done():
                self._cron_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._cron_task
            self._cron_task = None

        for adapter in reversed(self.adapters):
            try:
                await adapter.stop()
            except Exception:
                logger.exception("Error stopping gateway adapter %r", adapter.name)
        self._started = False

    async def serve_forever(self, *, stop_event: asyncio.Event | None = None) -> None:
        """Run the gateway host until `stop_event` or `SIGINT`/`SIGTERM` triggers shutdown."""
        wait_event = stop_event if stop_event is not None else self._stop_event
        loop = asyncio.get_running_loop()
        installed_signals: list[signal.Signals] = []
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, wait_event.set)
                installed_signals.append(sig)
            except (NotImplementedError, RuntimeError):
                continue

        await self.start()
        try:
            await wait_event.wait()
        finally:
            for sig in installed_signals:
                with contextlib.suppress(NotImplementedError, RuntimeError):
                    loop.remove_signal_handler(sig)
            await self.stop()


__all__ = ["GatewayHost"]
