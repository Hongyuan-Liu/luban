"""Unit tests for ToolsetRegistry, built-in domain tools, web SSRF guard, and MCPLoader."""

from __future__ import annotations

import asyncio
import json
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from langchain_core.tools import BaseTool, tool

from deepagents_hermes.config import HermesConfig, MCPServerConfig
from deepagents_hermes.memory import CuratedMemoryStore
from deepagents_hermes.skills import SkillManager
from deepagents_hermes.storage import SessionArchive
from deepagents_hermes.tools import (
    TOOLSETS,
    CronStoreProtocol,
    MCPLoader,
    ToolContext,
    build_default_registry,
    create_cron_tool,
    create_memory_tool,
    create_session_search_tool,
    create_skill_manage_tool,
    create_todo_tool,
    create_web_fetch_tool,
)


def _make_tool_context(
    tmp_path: Path,
    cfg: HermesConfig,
    *,
    cron_store: Any | None = None,
    current_thread_id: str | None = None,
) -> ToolContext:
    memory_store = CuratedMemoryStore(
        tmp_path / "memories",
        memory_char_limit=cfg.memory.memory_char_limit,
        user_char_limit=cfg.memory.user_char_limit,
    )
    skill_manager = SkillManager(
        tmp_path / "skills",
        guard_agent_created=cfg.skills.guard_agent_created,
    )
    session_archive = SessionArchive(tmp_path / "state" / "archive.sqlite")
    return ToolContext(
        config=cfg,
        memory_store=memory_store,
        skill_manager=skill_manager,
        session_archive=session_archive,
        cron_store=cron_store,
        current_thread_id=current_thread_id,
    )


def test_toolset_registry_narrow_waist_and_check_fn(tmp_path: Path) -> None:
    cfg = HermesConfig()
    ctx = _make_tool_context(tmp_path, cfg)
    disabled_cfg = HermesConfig()
    disabled_cfg.cron.enabled = False
    disabled_cfg.memory.enabled = False
    disabled_ctx = _make_tool_context(tmp_path, disabled_cfg)
    try:
        registry = build_default_registry()

        assert set(TOOLSETS) >= {
            "core",
            "learning",
            "automation",
            "web",
            "mcp",
            "webhook_safe",
            "full",
        }

        default_names = {t.name for t in registry.build_tools(ctx, enabled_toolsets=["learning"])}
        assert default_names == {"memory", "skill_manage", "session_search"}

        webhook_names = {
            t.name for t in registry.build_tools(ctx, enabled_toolsets=["webhook_safe"])
        }
        assert "cronjob" not in webhook_names
        assert "skill_manage" not in webhook_names
        assert "memory" not in webhook_names
        assert "todo" in webhook_names

        # Combined webhook_safe still acts as a narrow-waist guard (no learning/automation leaks)
        combined_webhook = {
            t.name for t in registry.build_tools(ctx, enabled_toolsets=["learning", "webhook_safe"])
        }
        assert "cronjob" not in combined_webhook
        assert "skill_manage" not in combined_webhook
        assert "memory" not in combined_webhook
        assert "session_search" not in combined_webhook
        assert combined_webhook == {"todo", "web_fetch"}

        # check_fn gates cronjob when config.cron.enabled is False and memory when memory.enabled is False
        full_names = {t.name for t in registry.build_tools(disabled_ctx, enabled_toolsets=["full"])}
        assert "cronjob" not in full_names
        assert "memory" not in full_names
        assert {"todo", "skill_manage", "session_search", "web_fetch"} <= full_names

        catalog = {entry["name"]: entry for entry in registry.describe_catalog(disabled_cfg)}
        assert catalog["cronjob"]["available"] is False
        assert catalog["memory"]["available"] is False
        assert catalog["todo"]["enabled"] is True

        @tool
        def custom_extra(x: str) -> str:
            """Custom extra tool."""
            return x

        with_extra = {
            t.name
            for t in registry.build_tools(
                ctx, enabled_toolsets=["core"], extra_tools=[custom_extra]
            )
        }
        assert with_extra == {"todo", "custom_extra"}

        # webhook_safe must also block extra_tools (such as MCP tools)
        webhook_with_extra = {
            t.name
            for t in registry.build_tools(
                ctx, enabled_toolsets=["webhook_safe"], extra_tools=[custom_extra]
            )
        }
        assert "custom_extra" not in webhook_with_extra
        assert webhook_with_extra == {"todo", "web_fetch"}
        combined_webhook_extra = {
            t.name
            for t in registry.build_tools(
                ctx, enabled_toolsets=["full", "webhook_safe"], extra_tools=[custom_extra]
            )
        }
        assert "custom_extra" not in combined_webhook_extra
        assert combined_webhook_extra == {"todo", "web_fetch"}
    finally:
        ctx.session_archive.close()
        disabled_ctx.session_archive.close()


def test_memory_skill_search_and_todo_tools_invoke_cleanly(tmp_path: Path) -> None:
    ctx = _make_tool_context(tmp_path, HermesConfig(), current_thread_id="thread-current")
    try:
        mem_tool = create_memory_tool(ctx.memory_store)
        out = json.loads(
            mem_tool.invoke(
                {"action": "add", "target": "user", "content": "Prefers concise Chinese"}
            )
        )
        assert out["success"] is True
        rep = json.loads(
            mem_tool.invoke(
                {
                    "action": "replace",
                    "target": "user",
                    "old_text": "concise Chinese",
                    "content": "Prefers concise English",
                }
            )
        )
        assert rep["success"] is True
        rem = json.loads(
            mem_tool.invoke({"action": "remove", "target": "user", "old_text": "concise English"})
        )
        assert rem["success"] is True and rem["entries"] == []

        bad_mem_action = json.loads(mem_tool.invoke({"action": "bogus", "target": "user"}))
        assert bad_mem_action["success"] is False
        assert "unsupported" in bad_mem_action["error"].lower()

        bad_mem_target = json.loads(
            mem_tool.invoke({"action": "add", "target": "unknown", "content": "hi"})
        )
        assert bad_mem_target["success"] is False
        assert "invalid memory target" in bad_mem_target["error"].lower()

        skill_tool = create_skill_manage_tool(ctx.skill_manager)
        s_out = json.loads(
            skill_tool.invoke(
                {
                    "action": "create",
                    "name": "triage-logs",
                    "content": "---\nname: triage-logs\ndescription: Triage logs\n---\n\nCheck errors.log\n",
                }
            )
        )
        assert s_out["success"] is True
        listed = json.loads(skill_tool.invoke({"action": "list"}))
        assert listed["success"] is True and len(listed["skills"]) == 1
        patched = json.loads(
            skill_tool.invoke(
                {
                    "action": "patch",
                    "name": "triage-logs",
                    "old_text": "Check errors.log",
                    "new_text": "Check errors.log and metrics",
                }
            )
        )
        assert patched["success"] is True
        read_out = json.loads(skill_tool.invoke({"action": "read", "name": "triage-logs"}))
        assert read_out["success"] is True and "metrics" in read_out["content"]

        # Populate archive to verify browse, discover, and scroll modes
        ctx.session_archive.create_session("sess-old", "thread-old", title="Deploy checklist")
        m1 = ctx.session_archive.append_message("sess-old", "user", "How do we rollback nginx?")
        ctx.session_archive.append_message("sess-old", "assistant", "Run nginx -t then reload.")
        ctx.session_archive.create_session("sess-cur", "thread-current", title="Current chat")
        ctx.session_archive.append_message("sess-cur", "user", "nginx in current thread")

        search_tool = create_session_search_tool(
            ctx.session_archive, current_thread_id="thread-current"
        )
        browse_out = json.loads(search_tool.invoke({}))
        assert browse_out["mode"] == "browse" and browse_out["success"] is True
        assert len(browse_out["sessions"]) == 2

        discover_out = json.loads(search_tool.invoke({"query": "nginx"}))
        assert discover_out["mode"] == "discover"
        assert [h["session_id"] for h in discover_out["hits"]] == ["sess-old"]

        # Dynamic RunnableConfig thread_id overrides static fallback
        override_out = json.loads(
            search_tool.invoke(
                {"query": "nginx"},
                config={"configurable": {"thread_id": "thread-old"}},
            )
        )
        assert [h["session_id"] for h in override_out["hits"]] == ["sess-cur"]

        scroll_out = json.loads(
            search_tool.invoke({"session_id": "sess-old", "around_message_id": m1, "window": 2})
        )
        assert scroll_out["mode"] == "scroll"
        assert len(scroll_out["messages"]) == 2

        todo_tool = create_todo_tool()
        # Thread-scoped todo isolation
        assert "config" not in (todo_tool.args_schema.model_fields if todo_tool.args_schema else {})
        todo_tool.invoke(
            {"action": "add", "content": "Thread A task"},
            config={"configurable": {"thread_id": "thread-a"}},
        )
        todo_b_get = json.loads(
            todo_tool.invoke({"action": "get"}, config={"configurable": {"thread_id": "thread-b"}})
        )
        assert todo_b_get["items"] == []
        todo_a_get = json.loads(
            todo_tool.invoke({"action": "get"}, config={"configurable": {"thread_id": "thread-a"}})
        )
        assert [i["content"] for i in todo_a_get["items"]] == ["Thread A task"]
        t_out = json.loads(
            todo_tool.invoke(
                {
                    "action": "set",
                    "items": [{"id": "1", "content": "Write tests", "status": "in_progress"}],
                }
            )
        )
        assert t_out["items"][0]["status"] == "in_progress"
        u_out = json.loads(todo_tool.invoke({"action": "update", "id": "1", "status": "completed"}))
        assert u_out["items"][0]["status"] == "completed"
        c_out = json.loads(todo_tool.invoke({"action": "clear"}))
        assert c_out["items"] == []

        # Non-sequential IDs must not collide when adding without explicit IDs
        todo_tool.invoke({"action": "set", "items": [{"id": "2", "content": "Existing item #2"}]})
        added_single = json.loads(todo_tool.invoke({"action": "add", "content": "Next item"}))
        assert added_single["success"] is True
        assert [item["id"] for item in added_single["items"]] == ["2", "3"]

        added_batch = json.loads(
            todo_tool.invoke(
                {
                    "action": "add",
                    "items": [{"content": "Batch A"}, {"content": "Batch B"}],
                }
            )
        )
        assert added_batch["success"] is True
        ids = [item["id"] for item in added_batch["items"]]
        assert len(ids) == 4 and len(set(ids)) == 4
    finally:
        ctx.session_archive.close()


def test_web_fetch_rejects_private_loopback_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    tool = create_web_fetch_tool()

    blocked_urls = [
        "http://127.0.0.1:8000/secret",
        "http://[::1]:8000/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/admin",
        "http://192.168.1.10/status",
        "http://localhost:8080/health",
        "file:///etc/passwd",
        "ftp://example.com/file.txt",
    ]
    for url in blocked_urls:
        out = json.loads(tool.invoke({"url": url}))
        assert out["success"] is False
        assert "blocked" in out["error"].lower(), f"Expected blocked error for {url}: {out}"

    # DNS resolving to private/loopback IP must also be blocked
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.2", 0)),
        ],
    )
    dns_out = json.loads(tool.invoke({"url": "https://rebind.example.test/"}))
    assert dns_out["success"] is False and "blocked" in dns_out["error"].lower()

    # Public DNS + redirect to loopback must be blocked before fetching redirect target
    def _public_dns(host: str, port: Any, type: int = 0) -> list[Any]:
        if host == "public.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _public_dns)

    class _FakeResponse:
        def __init__(
            self,
            status_code: int,
            text: str = "",
            headers: dict[str, str] | None = None,
            url: str = "https://public.example.com/",
        ) -> None:
            self.status_code = status_code
            self.text = text
            self.headers = headers or {}
            self.url = url

    calls: list[str] = []

    def _fake_redirect_get(url: str, **kwargs: Any) -> _FakeResponse:
        calls.append(url)
        return _FakeResponse(302, headers={"location": "http://127.0.0.1:9000/internal"}, url=url)

    monkeypatch.setattr(httpx, "get", _fake_redirect_get)
    redir_out = json.loads(tool.invoke({"url": "https://public.example.com/start"}))
    assert redir_out["success"] is False and "blocked" in redir_out["error"].lower()
    assert calls == ["https://public.example.com/start"]

    # Successful public fetch
    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, **kwargs: _FakeResponse(
            200,
            text="Hello public world",
            headers={"content-type": "text/plain"},
            url=url,
        ),
    )
    ok_out = json.loads(tool.invoke({"url": "https://public.example.com/doc", "max_chars": 5}))
    assert ok_out["success"] is True
    assert ok_out["content"] == "Hello"
    assert ok_out["truncated"] is True


def test_cron_tool_protocol_and_operations(tmp_path: Path) -> None:
    unconfigured = create_cron_tool(None)
    err_out = json.loads(unconfigured.invoke({"action": "list"}))
    assert err_out["success"] is False and "not configured" in err_out["error"].lower()

    @dataclass
    class _FakeJob:
        job_id: str
        name: str
        schedule: str
        prompt: str
        delivery_target: str
        enabled: bool

    class _FakeCronStore:
        def __init__(self) -> None:
            self._jobs: dict[str, _FakeJob] = {}

        def list_jobs(self) -> list[_FakeJob]:
            return list(self._jobs.values())

        def get_job(self, job_id: str) -> _FakeJob | None:
            return self._jobs.get(job_id)

        def create_job(
            self,
            *,
            name: str,
            schedule: str,
            prompt: str,
            delivery_target: str = "local",
            enabled: bool = True,
        ) -> _FakeJob:
            job = _FakeJob(
                job_id="job-1",
                name=name,
                schedule=schedule,
                prompt=prompt,
                delivery_target=delivery_target,
                enabled=enabled,
            )
            self._jobs[job.job_id] = job
            return job

        def update_job(self, job_id: str, **updates: Any) -> _FakeJob | None:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            for key, val in updates.items():
                setattr(job, key, val)
            return job

        def remove_job(self, job_id: str) -> bool:
            return self._jobs.pop(job_id, None) is not None

    store = _FakeCronStore()
    assert isinstance(store, CronStoreProtocol)
    tool = create_cron_tool(store)

    created = json.loads(
        tool.invoke(
            {
                "action": "create",
                "name": "daily-summary",
                "schedule": "0 9 * * *",
                "prompt": "Summarize yesterday",
            }
        )
    )
    assert created["success"] is True and created["job"]["job_id"] == "job-1"

    listed = json.loads(tool.invoke({"action": "list"}))
    assert listed["success"] is True and len(listed["jobs"]) == 1

    updated = json.loads(tool.invoke({"action": "update", "job_id": "job-1", "enabled": False}))
    assert updated["success"] is True and updated["job"]["enabled"] is False

    removed = json.loads(tool.invoke({"action": "remove", "job_id": "job-1"}))
    assert removed["success"] is True and removed["removed"] is True

    # Registry passes config.cron.default_delivery_target to cron_tool
    cfg_target = HermesConfig()
    cfg_target.cron.default_delivery_target = "telegram:777"
    target_ctx = _make_tool_context(tmp_path, cfg_target, cron_store=store)
    try:
        reg_tools = {
            t.name: t
            for t in build_default_registry().build_tools(
                target_ctx, enabled_toolsets=["automation"]
            )
        }
        cfg_created = json.loads(
            reg_tools["cronjob"].invoke(
                {
                    "action": "create",
                    "name": "cfg-target-job",
                    "schedule": "0 8 * * *",
                    "prompt": "Check",
                }
            )
        )
        assert cfg_created["success"] is True
        assert cfg_created["job"]["delivery_target"] == "telegram:777"
    finally:
        target_ctx.session_archive.close()


def test_mcp_loader_empty_and_configured_servers(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _run() -> None:
        async with MCPLoader({}) as empty_loader:
            assert await empty_loader.load_tools() == []

        disabled_only = {
            "disabled_srv": MCPServerConfig(transport="stdio", command="echo", enabled=False),
        }
        async with MCPLoader(disabled_only) as disabled_loader:
            assert await disabled_loader.load_tools() == []

        captured_connections: list[dict[str, Any]] = []

        @tool
        def mcp_ping(msg: str) -> str:
            """Ping MCP."""
            return msg

        class _FakeMCPClient:
            def __init__(self, connections: dict[str, Any]) -> None:
                captured_connections.append(connections)

            async def get_tools(self) -> list[BaseTool]:
                return [mcp_ping]

        monkeypatch.setattr(
            "deepagents_hermes.tools.mcp_loader.MultiServerMCPClient",
            _FakeMCPClient,
        )

        servers = {
            "fs": MCPServerConfig(
                transport="stdio",
                command="npx",
                args=["-y", "@modelcontextprotocol/server-filesystem"],
                env={"NODE_ENV": "production"},
            ),
            "remote": MCPServerConfig(
                transport="streamable_http",
                url="https://mcp.example.com/mcp",
                headers={"Authorization": "Bearer test"},
            ),
            "skip": MCPServerConfig(transport="sse", url="https://skip.example.com", enabled=False),
        }
        async with MCPLoader(servers) as loader:
            loaded = await loader.load_tools()

        assert [t.name for t in loaded] == ["mcp_ping"]
        assert len(captured_connections) == 1
        conns = captured_connections[0]
        assert set(conns) == {"fs", "remote"}
        assert conns["fs"]["transport"] == "stdio"
        assert conns["fs"]["command"] == "npx"
        assert conns["remote"]["transport"] == "streamable_http"
        assert conns["remote"]["url"] == "https://mcp.example.com/mcp"

    asyncio.run(_run())
