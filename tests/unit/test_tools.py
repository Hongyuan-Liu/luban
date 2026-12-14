"""Unit tests for ToolsetRegistry, built-in domain tools, web SSRF guard, and MCPLoader."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
from pathlib import Path
from typing import Any, Self

import httpx
import pytest
from langchain_core.tools import BaseTool, tool
from pydantic import ValidationError

from luban.config import LubanConfig, MCPServerConfig
from luban.memory import CuratedMemoryStore
from luban.skills import SkillManager
from luban.storage import SessionArchive
from luban.tools import (
    TOOLSETS,
    MCPLoader,
    ToolContext,
    build_default_registry,
    create_memory_tool,
    create_session_search_tool,
    create_skill_manage_tool,
    create_web_fetch_tool,
)


def _make_tool_context(
    tmp_path: Path,
    cfg: LubanConfig,
    *,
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
        current_thread_id=current_thread_id,
    )


def test_toolset_registry_and_check_fn(tmp_path: Path) -> None:
    cfg = LubanConfig()
    ctx = _make_tool_context(tmp_path, cfg)
    disabled_cfg = LubanConfig()
    disabled_cfg.memory.enabled = False
    disabled_ctx = _make_tool_context(tmp_path, disabled_cfg)
    try:
        registry = build_default_registry()

        assert set(TOOLSETS) == {"learning", "web", "mcp", "full"}

        default_names = {t.name for t in registry.build_tools(ctx, enabled_toolsets=["learning"])}
        assert default_names == {"memory", "skill_manage", "session_search"}

        # check_fn gates memory when memory.enabled is False
        full_names = {t.name for t in registry.build_tools(disabled_ctx, enabled_toolsets=["full"])}
        assert "memory" not in full_names
        assert {"skill_manage", "session_search", "web_fetch"} <= full_names

        catalog = {entry["name"]: entry for entry in registry.describe_catalog(disabled_cfg)}
        assert catalog["memory"]["available"] is False
        assert catalog["skill_manage"]["enabled"] is True

        @tool
        def custom_extra(x: str) -> str:
            """Custom extra tool."""
            return x

        with_extra = {
            t.name
            for t in registry.build_tools(ctx, enabled_toolsets=["web"], extra_tools=[custom_extra])
        }
        assert with_extra == {"web_fetch", "custom_extra"}
    finally:
        ctx.session_archive.close()
        disabled_ctx.session_archive.close()


def test_memory_skill_and_search_tools_invoke_cleanly(tmp_path: Path) -> None:
    ctx = _make_tool_context(tmp_path, LubanConfig(), current_thread_id="thread-current")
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
            self.encoding = "utf-8"

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

        def iter_bytes(self, chunk_size: int = 16_384) -> Any:
            data = self.text.encode("utf-8")
            for i in range(0, len(data), chunk_size):
                yield data[i : i + chunk_size]

    calls: list[str] = []

    def _fake_redirect_stream(method: str, url: str, **kwargs: Any) -> _FakeResponse:
        del method, kwargs
        calls.append(url)
        return _FakeResponse(302, headers={"location": "http://127.0.0.1:9000/internal"}, url=url)

    monkeypatch.setattr(httpx, "stream", _fake_redirect_stream)
    redir_out = json.loads(tool.invoke({"url": "https://public.example.com/start"}))
    assert redir_out["success"] is False and "blocked" in redir_out["error"].lower()
    assert calls == ["https://public.example.com/start"]

    # Successful public fetch
    monkeypatch.setattr(
        httpx,
        "stream",
        lambda method, url, **kwargs: _FakeResponse(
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
            "luban.tools.mcp_loader.MultiServerMCPClient",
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


def test_git_inspect_tool_readonly_and_non_git_dir(tmp_path: Path) -> None:
    from luban.tools.git_readonly_tool import create_git_inspect_tool

    # Non-git directory returns graceful notice without raising
    non_git = tmp_path / "plain"
    non_git.mkdir()
    plain_tool = create_git_inspect_tool(non_git)
    assert plain_tool.name == "git_inspect"
    notice = plain_tool.invoke({"action": "status"})
    assert isinstance(notice, str)
    assert "git" in notice.lower()

    # Invalid action is rejected
    with pytest.raises(ValidationError):
        plain_tool.invoke({"action": "push"})

    # Initialized git repository returns status, diff, staged_diff, and log cleanly
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "initial commit"],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    # Create both an unstaged change and a staged change
    (repo / "app.py").write_text("print('v2')\n", encoding="utf-8")
    (repo / "staged.py").write_text("x = 42\n", encoding="utf-8")
    subprocess.run(["git", "add", "staged.py"], cwd=repo, check=True, capture_output=True)

    git_tool = create_git_inspect_tool(repo)
    status_out = git_tool.invoke({"action": "status"})
    assert "app.py" in status_out
    assert "staged.py" in status_out

    diff_out = git_tool.invoke({"action": "diff"})
    assert "v2" in diff_out

    staged_out = git_tool.invoke({"action": "staged_diff"})
    assert "x = 42" in staged_out

    log_out = git_tool.invoke({"action": "log"})
    assert "initial commit" in log_out


def test_reviewer_subagent_readonly_and_subagent_loop_guard(tmp_path: Path) -> None:
    from deepagents.backends import FilesystemBackend

    from luban.agent.subagents import build_default_subagents, build_general_purpose_subagent
    from luban.middleware import LoopGuardMiddleware
    from luban.security import ApprovalPolicy
    from tests.conftest import ScriptedFakeChatModel

    cfg = LubanConfig()
    ctx = _make_tool_context(tmp_path, cfg)
    fake_llm = ScriptedFakeChatModel(responses=[])
    backend = FilesystemBackend(root_dir=tmp_path, virtual_mode=True)
    try:
        subs = build_default_subagents(
            ctx,
            model=fake_llm,
            backend=backend,
            workspace_dir=tmp_path,
            enable_fork_worker=True,
            max_consecutive_tool_failures=4,
        )
        by_name = {s["name"]: s for s in subs}
        assert "reviewer" in by_name
        reviewer = by_name["reviewer"]
        assert reviewer["mode"] == "isolated"
        assert [t.name for t in reviewer["tools"]] == ["git_inspect"]  # type: ignore[union-attr]
        assert len(reviewer["middleware"]) == 2
        fs_mw = reviewer["middleware"][0]
        assert fs_mw.name == "FilesystemMiddleware"
        assert isinstance(reviewer["middleware"][1], LoopGuardMiddleware)
        assert {t.name for t in fs_mw.tools} == {"ls", "read_file", "glob", "grep"}  # type: ignore[attr-defined]
        assert "PASS" in reviewer["system_prompt"]
        assert "REVISE" in reviewer["system_prompt"]
        assert "UNCERTAIN" in reviewer["system_prompt"]

        worker = by_name["worker"]
        worker_guards = [
            m for m in worker.get("middleware", []) if isinstance(m, LoopGuardMiddleware)
        ]
        assert len(worker_guards) == 1
        assert worker_guards[0]._raise_on_trip is False
        assert worker_guards[0]._max_consecutive_failures == 4

        gp = build_general_purpose_subagent(
            model=fake_llm,
            backend=backend,
            skill_sources=[],
            approval_policy=ApprovalPolicy(cfg.security),
            max_consecutive_tool_failures=5,
        )
        gp_guards = [m for m in gp.get("middleware", []) if isinstance(m, LoopGuardMiddleware)]
        assert len(gp_guards) == 1
        assert gp_guards[0]._raise_on_trip is False
        assert gp_guards[0]._max_consecutive_failures == 5
    finally:
        ctx.session_archive.close()
