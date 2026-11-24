"""Integration tests for Gateway protocol, SessionRouter, HTTP/Webhook, Loopback, Telegram & Host."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from langgraph.checkpoint.memory import InMemorySaver

from deepagents_hermes.config import HermesConfig, SecurityConfig, resolve_paths
from deepagents_hermes.cron import CronJob, CronScheduler, CronStore, build_cron_runner
from deepagents_hermes.gateway import (
    ChannelAdapter,
    GatewayHost,
    HttpWebhookAdapter,
    IncomingMessage,
    LoopbackAdapter,
    OutgoingMessage,
    SessionRouter,
    TelegramAdapter,
    build_gateway_runtimes,
    create_http_app,
)
from deepagents_hermes.storage import SessionArchive, open_checkpointer
from tests.conftest import ScriptedFakeChatModel


class StreamingGatewayFakeModel(ScriptedFakeChatModel):
    """Streaming-capable scripted chat model for SSE gateway assertions."""

    async def _astream(
        self,
        messages: list[Any],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        del stop, run_manager, kwargs
        msg = self._next_message(messages)
        text = str(msg.content)
        if text:
            mid = max(1, len(text) // 2)
            for chunk in (text[:mid], text[mid:]):
                if chunk:
                    yield ChatGenerationChunk(message=AIMessageChunk(content=chunk))
        if msg.tool_calls or msg.usage_metadata:
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    tool_calls=msg.tool_calls,
                    usage_metadata=msg.usage_metadata,
                )
            )


def _make_env(tmp_path: Path) -> tuple[Any, Path]:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return paths, ws


def test_gateway_http_chat_webhook_auth_sse_and_safe_toolset(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)
    danger_dir = ws / "danger-dir"
    danger_dir.mkdir()
    (danger_dir / "keep.txt").write_text("protected", encoding="utf-8")

    # Even if config says prompt, gateway runtimes MUST enforce deny_dangerous.
    cfg = HermesConfig(security=SecurityConfig(approval_mode="prompt"))
    chat_llm = StreamingGatewayFakeModel(
        responses=[
            AIMessage(content="Hello from gateway chat."),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "gw-exec-1",
                        "name": "execute",
                        "args": {"command": "rm -rf danger-dir"},
                    }
                ],
            ),
            AIMessage(content="Dangerous command was safely denied."),
            AIMessage(content="Streamed SSE reply!"),
        ]
    )
    webhook_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Webhook PR checked safely."),
            AIMessage(content="Webhook generic JSON checked."),
        ]
    )

    archive = SessionArchive(paths.archive_db)
    checkpointer = InMemorySaver()
    runtimes = build_gateway_runtimes(
        cfg,
        paths,
        ws,
        checkpointer,
        session_archive=archive,
        model_override=chat_llm,
        webhook_model_override=webhook_llm,
    )
    try:
        router = SessionRouter(
            paths.gateway_routes_file,
            runtimes.runtime,
            webhook_runtime=runtimes.webhook_runtime,
        )
        app = create_http_app(router, archive, bearer_token="secret-tok")

        with TestClient(app) as client:
            health = client.get("/health")
            assert health.status_code == 200
            assert health.json()["status"] == "ok"

            assert client.post("/v1/chat", json={"chat_id": "c1", "text": "hi"}).status_code == 401
            assert (
                client.post(
                    "/v1/chat",
                    headers={"Authorization": "Bearer wrong-tok"},
                    json={"chat_id": "c1", "text": "hi"},
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/v1/chat",
                    headers={"Authorization": "Basic secret-tok"},
                    json={"chat_id": "c1", "text": "hi"},
                ).status_code
                == 401
            )
            assert (
                client.post(
                    "/v1/webhook/github",
                    json={"event": "pr", "text": "check"},
                ).status_code
                == 401
            )
            assert client.get("/v1/sessions").status_code == 401

            ok = client.post(
                "/v1/chat",
                headers={"Authorization": "Bearer secret-tok"},
                json={"chat_id": "c1", "text": "hi"},
            )
            assert ok.status_code == 200
            ok_data = ok.json()
            assert ok_data["reply"] == "Hello from gateway chat."
            assert ok_data["thread_id"]

            # Dangerous command on /v1/chat is denied inline (no interrupt hang, dir intact).
            deny_res = client.post(
                "/v1/chat",
                headers={"Authorization": "Bearer secret-tok"},
                json={"chat_id": "c1", "text": "delete danger-dir"},
            )
            assert deny_res.status_code == 200
            assert "denied" in deny_res.json()["reply"].lower()
            assert (danger_dir / "keep.txt").exists()
            tool_msgs = [m for m in chat_llm.recorded_calls[-1] if isinstance(m, ToolMessage)]
            assert any("denied" in str(m.content).lower() for m in tool_msgs)

            # SSE streaming mode
            sse_resp = client.post(
                "/v1/chat",
                headers={"Authorization": "Bearer secret-tok"},
                json={"chat_id": "c1", "text": "stream please", "stream": True},
            )
            assert sse_resp.status_code == 200
            assert sse_resp.headers["content-type"].startswith("text/event-stream")
            sse_body = sse_resp.text
            assert "event: text_delta" in sse_body
            assert "event: done" in sse_body
            assert "Streamed SSE reply!" in sse_body

            # Webhook endpoint uses narrow-waist webhook_safe + read_only_backend
            wh = client.post(
                "/v1/webhook/github",
                headers={"Authorization": "Bearer secret-tok"},
                json={"event": "pr", "text": "check"},
            )
            assert wh.status_code == 200
            assert wh.json()["reply"] == "Webhook PR checked safely."
            assert "execute" not in webhook_llm.bound_tool_names
            assert "write_file" not in webhook_llm.bound_tool_names
            assert "edit_file" not in webhook_llm.bound_tool_names
            assert "delete" not in webhook_llm.bound_tool_names
            assert "session_search" not in webhook_llm.bound_tool_names
            assert "memory" not in webhook_llm.bound_tool_names
            assert "skill_manage" not in webhook_llm.bound_tool_names
            assert "cronjob" not in webhook_llm.bound_tool_names
            assert {"web_fetch", "todo", "read_file"}.issubset(webhook_llm.bound_tool_names)

            # Arbitrary JSON webhook payload without explicit "text" field still succeeds.
            wh_generic = client.post(
                "/v1/webhook/github",
                headers={"Authorization": "Bearer secret-tok"},
                json={"action": "opened", "number": 42},
            )
            assert wh_generic.status_code == 200
            assert wh_generic.json()["reply"] == "Webhook generic JSON checked."

            # Sessions listing reflects gateway-tagged sessions.
            sess_resp = client.get(
                "/v1/sessions",
                headers={"Authorization": "Bearer secret-tok"},
            )
            assert sess_resp.status_code == 200
            sessions = sess_resp.json()["sessions"]
            assert any(s["source"] == "gateway" for s in sessions)
    finally:
        runtimes.close()
        archive.close()


def test_gateway_webhook_fails_closed_without_webhook_runtime(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)
    chat_llm = ScriptedFakeChatModel(responses=[AIMessage(content="should not run")])
    archive = SessionArchive(paths.archive_db)
    runtimes = build_gateway_runtimes(
        HermesConfig(),
        paths,
        ws,
        InMemorySaver(),
        session_archive=archive,
        model_override=chat_llm,
    )
    try:
        router = SessionRouter(paths.gateway_routes_file, runtimes.runtime, webhook_runtime=None)
        app = create_http_app(router, archive)
        with TestClient(app) as client:
            resp = client.post("/v1/webhook/github", json={"event": "push", "text": "run shell"})
            assert resp.status_code == 503
            assert chat_llm.recorded_calls == []
    finally:
        runtimes.close()
        archive.close()


def test_session_router_route_persistence_and_slash_commands(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)
    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Turn 1 reply"),
            AIMessage(content="Pinned skill reply"),
            AIMessage(content="Literal path reply"),
            AIMessage(content="Fresh thread reply"),
        ]
    )

    async def _run() -> None:
        archive = SessionArchive(paths.archive_db)
        try:
            async with open_checkpointer(paths.checkpoints_db) as checkpointer:
                with build_gateway_runtimes(
                    HermesConfig(),
                    paths,
                    ws,
                    checkpointer,
                    session_archive=archive,
                    model_override=llm,
                ) as runtimes:
                    router = SessionRouter(
                        paths.gateway_routes_file,
                        runtimes.runtime,
                        webhook_runtime=runtimes.webhook_runtime,
                    )

                    t1 = router.get_or_create_thread("loopback", "chat-1")
                    assert router.get_or_create_thread("loopback", "chat-1") == t1
                    assert paths.gateway_routes_file.is_file()

                    # Reloading router from persisted gateway_routes.json preserves thread mapping.
                    reloaded = SessionRouter(paths.gateway_routes_file, runtimes.runtime)
                    assert reloaded.get_or_create_thread("loopback", "chat-1") == t1

                    out1 = await router.dispatch(
                        IncomingMessage("loopback", "chat-1", "u1", "hello")
                    )
                    assert out1.text == "Turn 1 reply"

                    skills_out = await router.dispatch(
                        IncomingMessage("loopback", "chat-1", "u1", "/skills")
                    )
                    assert "skill-creator" in skills_out.text

                    pinned_out = await router.dispatch(
                        IncomingMessage(
                            "loopback",
                            "chat-1",
                            "u1",
                            "/skill-creator help me make a skill",
                        )
                    )
                    assert pinned_out.text == "Pinned skill reply"
                    assert any("skill-creator" in str(m.content) for m in llm.recorded_calls[1][1:])

                    usage_out = await router.dispatch(
                        IncomingMessage("loopback", "chat-1", "u1", "/usage")
                    )
                    assert "archive totals" in usage_out.text.lower()

                    path_out = await router.dispatch(
                        IncomingMessage("loopback", "chat-1", "u1", "/etc/hosts")
                    )
                    assert path_out.text == "Literal path reply"

                    idle_stop = await router.dispatch(
                        IncomingMessage("loopback", "chat-1", "u1", "/stop")
                    )
                    assert "no active turn" in idle_stop.text.lower()

                    new_out = await router.dispatch(
                        IncomingMessage("loopback", "chat-1", "u1", "/new")
                    )
                    t2 = router.get_or_create_thread("loopback", "chat-1")
                    assert t2 != t1
                    assert t2 in new_out.text
                    persisted_routes = json.loads(
                        paths.gateway_routes_file.read_text(encoding="utf-8")
                    )
                    assert persisted_routes["loopback:chat-1"] == t2

                    fresh_out = await router.dispatch(
                        IncomingMessage("loopback", "chat-1", "u1", "after reset")
                    )
                    assert fresh_out.text == "Fresh thread reply"
        finally:
            archive.close()

    asyncio.run(_run())


def test_session_router_per_chat_serialization_and_stop_releases_lock(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)

    async def _run() -> None:
        started_event = asyncio.Event()
        second_started_event = asyncio.Event()
        chat_a_running = False
        overlap_detected = False

        class _ControllableModel(ScriptedFakeChatModel):
            async def _agenerate(
                self,
                messages: list[Any],
                stop: list[str] | None = None,
                run_manager: AsyncCallbackManagerForLLMRun | None = None,
                **kwargs: Any,
            ) -> Any:
                nonlocal chat_a_running, overlap_detected
                del stop, run_manager, kwargs
                last_text = str(messages[-1].content)
                if "slow-cancel-1" in last_text:
                    started_event.set()
                    await asyncio.sleep(5)
                elif "slow-cancel-2" in last_text:
                    second_started_event.set()
                    await asyncio.sleep(5)
                elif "serial-1" in last_text:
                    chat_a_running = True
                    await asyncio.sleep(0.05)
                    chat_a_running = False
                    return self._wrap_msg(AIMessage(content="serial-1-done"), messages)
                elif "serial-2" in last_text:
                    if chat_a_running:
                        overlap_detected = True
                    return self._wrap_msg(AIMessage(content="serial-2-done"), messages)
                elif "other-chat" in last_text:
                    return self._wrap_msg(AIMessage(content="chat-b-done"), messages)
                elif "raise-boom" in last_text:
                    raise RuntimeError("boom")
                return self._wrap_msg(AIMessage(content=f"ok:{last_text}"), messages)

            def _wrap_msg(self, msg: AIMessage, messages: list[Any]) -> Any:
                from langchain_core.outputs import ChatGeneration, ChatResult

                self.recorded_calls.append(list(messages))
                return ChatResult(generations=[ChatGeneration(message=msg)])

        llm = _ControllableModel()
        archive = SessionArchive(paths.archive_db)
        try:
            async with open_checkpointer(paths.checkpoints_db) as checkpointer:
                with build_gateway_runtimes(
                    HermesConfig(),
                    paths,
                    ws,
                    checkpointer,
                    session_archive=archive,
                    model_override=llm,
                ) as runtimes:
                    router = SessionRouter(
                        paths.gateway_routes_file,
                        runtimes.runtime,
                        webhook_runtime=runtimes.webhook_runtime,
                    )

                    # 1. Per-chat lock serializes same chat without blocking other chats.
                    t_a1 = asyncio.create_task(
                        router.dispatch(IncomingMessage("loopback", "chat-a", "u1", "serial-1"))
                    )
                    t_a2 = asyncio.create_task(
                        router.dispatch(IncomingMessage("loopback", "chat-a", "u1", "serial-2"))
                    )
                    t_b = asyncio.create_task(
                        router.dispatch(IncomingMessage("loopback", "chat-b", "u2", "other-chat"))
                    )
                    res_a1, res_a2, res_b = await asyncio.gather(t_a1, t_a2, t_b)
                    assert res_a1.text == "serial-1-done"
                    assert res_a2.text == "serial-2-done"
                    assert res_b.text == "chat-b-done"
                    assert not overlap_detected

                    # 2. cancel_active cancels slow turn and releases per-chat lock for follow-up.
                    slow_task = asyncio.create_task(
                        router.dispatch(
                            IncomingMessage("loopback", "chat-a", "u1", "slow-cancel-1")
                        )
                    )
                    await started_event.wait()
                    assert await router.cancel_active("loopback", "chat-a") is True
                    cancelled_out = await asyncio.wait_for(slow_task, timeout=2.0)
                    assert cancelled_out.metadata.get("cancelled") is True

                    follow_up = await asyncio.wait_for(
                        router.dispatch(IncomingMessage("loopback", "chat-a", "u1", "fast")),
                        timeout=2.0,
                    )
                    assert "fast" in follow_up.text

                    # 3. /stop via dispatch bypasses per-chat lock immediately and releases lock.
                    slow_task_2 = asyncio.create_task(
                        router.dispatch(
                            IncomingMessage("loopback", "chat-a", "u1", "slow-cancel-2")
                        )
                    )
                    await second_started_event.wait()
                    stop_out = await asyncio.wait_for(
                        router.dispatch(IncomingMessage("loopback", "chat-a", "u1", "/stop")),
                        timeout=1.0,
                    )
                    assert "cancellation" in stop_out.text.lower()
                    await asyncio.wait_for(slow_task_2, timeout=2.0)
                    follow_up_2 = await asyncio.wait_for(
                        router.dispatch(IncomingMessage("loopback", "chat-a", "u1", "after-stop")),
                        timeout=2.0,
                    )
                    assert "after-stop" in follow_up_2.text

                    # 4. Exceptions also release per-chat lock cleanly.
                    with pytest.raises(RuntimeError, match="boom"):
                        await router.dispatch(
                            IncomingMessage("loopback", "chat-a", "u1", "raise-boom")
                        )
                    follow_up_3 = await asyncio.wait_for(
                        router.dispatch(IncomingMessage("loopback", "chat-a", "u1", "recovered")),
                        timeout=2.0,
                    )
                    assert "recovered" in follow_up_3.text
        finally:
            archive.close()

    asyncio.run(_run())


def test_gateway_host_cron_delivery_loopback_and_lifecycle(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)

    class _GatewayHostFakeModel(ScriptedFakeChatModel):
        def _next_message(self, messages: list[Any]) -> AIMessage:
            self.recorded_calls.append(list(messages))
            last_text = str(messages[-1].content)
            if "summarize status" in last_text:
                return AIMessage(content="Cron job completed report.")
            return AIMessage(content="Loopback echo reply.")

    llm = _GatewayHostFakeModel()

    async def _run() -> None:
        cron_store = CronStore(paths.cron_jobs_file, paths.cron_outputs_dir)
        job = cron_store.create_job(
            "ops-report",
            "* * * * *",
            "summarize status",
            delivery_target="loopback:ops",
        )
        cron_store.update_job(
            job.id,
            next_run_at=(datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
        )
        sample_job = CronJob(
            id="cron-sample",
            name="daily",
            schedule="0 9 * * *",
            prompt="report",
            delivery_target="loopback:ops",
        )

        archive = SessionArchive(paths.archive_db)
        try:
            async with open_checkpointer(paths.checkpoints_db) as checkpointer:
                with build_gateway_runtimes(
                    HermesConfig(),
                    paths,
                    ws,
                    checkpointer,
                    session_archive=archive,
                    cron_store=cron_store,
                    model_override=llm,
                ) as runtimes:
                    router = SessionRouter(
                        paths.gateway_routes_file,
                        runtimes.runtime,
                        webhook_runtime=runtimes.webhook_runtime,
                    )
                    loopback = LoopbackAdapter()
                    assert isinstance(loopback, ChannelAdapter)

                    cron_runner = build_cron_runner(
                        HermesConfig(),
                        paths,
                        ws,
                        checkpointer,
                        archive,
                        model_override=llm,
                        cron_store=cron_store,
                    )
                    scheduler = CronScheduler(
                        cron_store,
                        paths.cron_lock_file,
                        cron_runner,
                        tick_seconds=3600,
                    )
                    host = GatewayHost(router, [loopback], cron_scheduler=scheduler)
                    await host.start()
                    try:
                        # Direct CronDeliverer delivery to loopback adapter
                        await host.deliver("loopback:ops", "daily report ok", job=sample_job)
                        assert loopback.sent_messages[-1].chat_id == "ops"
                        assert "daily report ok" in loopback.sent_messages[-1].text

                        # Local and unknown targets fall back cleanly without raising
                        await host.deliver("local", "local log message", job=sample_job)
                        await host.deliver("unknown:room", "ignored target", job=sample_job)

                        # Embedded CronScheduler.run_forever delivers due job to loopback:ops
                        for _ in range(40):
                            if any(
                                m.chat_id == "ops" and "Cron job completed report." in m.text
                                for m in loopback.sent_messages
                            ):
                                break
                            await asyncio.sleep(0.05)
                        assert any(
                            m.chat_id == "ops" and "Cron job completed report." in m.text
                            for m in loopback.sent_messages
                        )

                        # Interactive LoopbackAdapter injection routes through GatewayHost
                        reply = await loopback.inject("user-chat", "ping loopback")
                        assert isinstance(reply, OutgoingMessage)
                        assert reply.text == "Loopback echo reply."
                        assert loopback.sent_messages[-1].chat_id == "user-chat"
                    finally:
                        await host.stop()
        finally:
            archive.close()

    asyncio.run(_run())


def test_gateway_live_http_adapter_and_telegram_reference_adapter(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)

    class _PromptMatchedModel(ScriptedFakeChatModel):
        def _next_message(self, messages: list[Any]) -> AIMessage:
            self.recorded_calls.append(list(messages))
            last_text = str(messages[-1].content)
            if "hello live" in last_text:
                return AIMessage(content="Live HTTP reply.")
            if "hello bot" in last_text:
                return AIMessage(content="Telegram " + ("long-" * 900))
            return AIMessage(content="default")

    llm = _PromptMatchedModel()

    telegram_requests: list[tuple[str, str, dict[str, Any] | None]] = []
    polled_once = False

    def _telegram_handler(request: httpx.Request) -> httpx.Response:
        nonlocal polled_once
        path = request.url.path
        if path.endswith("/getUpdates"):
            telegram_requests.append(("GET", path, dict(request.url.params)))
            if not polled_once:
                polled_once = True
                return httpx.Response(
                    200,
                    json={
                        "ok": True,
                        "result": [
                            {
                                "update_id": 100,
                                "message": {
                                    "message_id": 1,
                                    "chat": {"id": 999},
                                    "from": {"id": 111},
                                    "text": "blocked chat",
                                },
                            },
                            {
                                "update_id": 101,
                                "message": {
                                    "message_id": 2,
                                    "chat": {"id": 42},
                                    "from": {"id": 777},
                                    "text": "hello bot",
                                },
                            },
                        ],
                    },
                )
            return httpx.Response(200, json={"ok": True, "result": []})
        if path.endswith("/sendMessage"):
            body = json.loads(request.content.decode("utf-8"))
            telegram_requests.append(("POST", path, body))
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 9}})
        return httpx.Response(404, json={"ok": False})

    async def _run() -> None:
        archive = SessionArchive(paths.archive_db)
        try:
            async with open_checkpointer(paths.checkpoints_db) as checkpointer:
                with build_gateway_runtimes(
                    HermesConfig(),
                    paths,
                    ws,
                    checkpointer,
                    session_archive=archive,
                    model_override=llm,
                ) as runtimes:
                    router = SessionRouter(
                        paths.gateway_routes_file,
                        runtimes.runtime,
                        webhook_runtime=runtimes.webhook_runtime,
                    )
                    http_adapter = HttpWebhookAdapter(
                        router,
                        archive,
                        host="127.0.0.1",
                        port=0,
                        bearer_token="live-tok",
                    )
                    tg_client = httpx.AsyncClient(transport=httpx.MockTransport(_telegram_handler))
                    tg_adapter = TelegramAdapter(
                        "fake-tg-token",
                        poll_timeout=0,
                        allowed_chat_ids=["42"],
                        client=tg_client,
                    )
                    assert isinstance(http_adapter, ChannelAdapter)
                    assert isinstance(tg_adapter, ChannelAdapter)

                    host = GatewayHost(router, [http_adapter, tg_adapter])
                    await host.start()
                    try:
                        # Live uvicorn HTTP server responds on bound ephemeral port.
                        base_url = f"http://127.0.0.1:{http_adapter.bound_port}"
                        async with httpx.AsyncClient(base_url=base_url, trust_env=False) as client:
                            health = await client.get("/health")
                            assert health.status_code == 200
                            chat_resp = await client.post(
                                "/v1/chat",
                                headers={"Authorization": "Bearer live-tok"},
                                json={"chat_id": "live-1", "text": "hello live"},
                            )
                            assert chat_resp.status_code == 200
                            assert chat_resp.json()["reply"] == "Live HTTP reply."

                        # Wait briefly for Telegram poll loop to process update_id=101 and send chunked reply.
                        for _ in range(40):
                            if (
                                sum(1 for method, _, _ in telegram_requests if method == "POST")
                                >= 2
                            ):
                                break
                            await asyncio.sleep(0.05)

                        sent_calls = [
                            body
                            for method, _, body in telegram_requests
                            if method == "POST" and body is not None
                        ]
                        assert len(sent_calls) >= 2  # Chunked >4096 char reply
                        assert all(str(call["chat_id"]) == "42" for call in sent_calls)
                        assert all(len(str(call["text"])) <= 4096 for call in sent_calls)
                        assert not any(str(call["chat_id"]) == "999" for call in sent_calls)

                        # Direct CronDeliverer target to telegram:42
                        cron_job = CronJob(
                            id="cron-tg",
                            name="tg-notify",
                            schedule="0 9 * * *",
                            prompt="ping",
                            delivery_target="telegram:42",
                        )
                        await host.deliver("telegram:42", "cron tg alert", job=cron_job)
                        assert any(
                            body is not None and body.get("text") == "cron tg alert"
                            for method, _, body in telegram_requests
                            if method == "POST"
                        )
                    finally:
                        await host.stop()
                        await tg_client.aclose()
        finally:
            archive.close()

    asyncio.run(_run())


def test_gateway_rejects_shared_mutations_strips_webhook_metadata_and_isolates_todos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, ws = _make_env(tmp_path)
    chat_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Normal HTTP reply despite spoofed metadata."),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "ta1",
                        "name": "todo",
                        "args": {"action": "add", "content": "Chat A secret todo"},
                    }
                ],
            ),
            AIMessage(content="Chat A saved todo."),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "tb1", "name": "todo", "args": {"action": "get"}},
                ],
            ),
            AIMessage(content="Chat B has no todos."),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "ta2", "name": "todo", "args": {"action": "get"}},
                ],
            ),
            AIMessage(content="New thread has no todos."),
        ]
    )

    archive = SessionArchive(paths.archive_db)
    checkpointer = InMemorySaver()
    runtimes = build_gateway_runtimes(
        HermesConfig(),
        paths,
        ws,
        checkpointer,
        session_archive=archive,
        model_override=chat_llm,
    )
    try:
        # Leave webhook_runtime=None so spoofed metadata={"webhook": true} would 500 if trusted.
        router = SessionRouter(paths.gateway_routes_file, runtimes.runtime, webhook_runtime=None)
        app = create_http_app(router, archive)
        initial_model = runtimes.runtime.current_model_name()
        initial_personality = runtimes.runtime.current_personality_name()

        with TestClient(app) as client:
            # 1. Spoofed {"metadata": {"webhook": true}} on /v1/chat must be ignored/stripped.
            spoof = client.post(
                "/v1/chat",
                json={
                    "chat_id": "chat-spoof",
                    "text": "hello",
                    "metadata": {"webhook": True, "note": "keep"},
                },
            )
            assert spoof.status_code == 200
            assert spoof.json()["reply"] == "Normal HTTP reply despite spoofed metadata."

            # 2. /model and /personality are rejected cleanly on gateway without mutating runtime.
            for cmd in ("/model openai:gpt-3.5-turbo", "/model", "/personality pirate"):
                resp = client.post("/v1/chat", json={"chat_id": "chat-cmd", "text": cmd})
                assert resp.status_code == 200
                assert "disabled" in resp.json()["reply"].lower()
                assert runtimes.runtime.current_model_name() == initial_model
                assert runtimes.runtime.current_personality_name() == initial_personality

            # 3. Unexpected exception inside handle_slash_command returns clean message, not 500.
            async def _boom(tid: str, raw: str) -> Any:
                del tid, raw
                raise RuntimeError("boom in command")

            monkeypatch.setattr(runtimes.runtime, "handle_slash_command", _boom)
            err_resp = client.post("/v1/chat", json={"chat_id": "chat-cmd", "text": "/help"})
            assert err_resp.status_code == 200
            assert "boom in command" in err_resp.json()["reply"]
            monkeypatch.undo()

            # 4. Todo state is isolated per thread_id across chats and across /new.
            res_a = client.post("/v1/chat", json={"chat_id": "chat-a", "text": "add todo"})
            assert res_a.status_code == 200
            res_b = client.post("/v1/chat", json={"chat_id": "chat-b", "text": "get todos"})
            assert res_b.status_code == 200
            chat_b_tool_msgs = [m for m in chat_llm.recorded_calls[4] if isinstance(m, ToolMessage)]
            assert len(chat_b_tool_msgs) == 1
            assert json.loads(str(chat_b_tool_msgs[0].content))["items"] == []

            new_resp = client.post("/v1/chat", json={"chat_id": "chat-a", "text": "/new"})
            assert new_resp.status_code == 200
            res_a_new = client.post("/v1/chat", json={"chat_id": "chat-a", "text": "get todos"})
            assert res_a_new.status_code == 200
            chat_a_new_tool_msgs = [
                m for m in chat_llm.recorded_calls[6] if isinstance(m, ToolMessage)
            ]
            assert len(chat_a_new_tool_msgs) == 1
            assert json.loads(str(chat_a_new_tool_msgs[0].content))["items"] == []
    finally:
        runtimes.close()
        archive.close()
