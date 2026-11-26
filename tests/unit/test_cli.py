"""Unit tests for the `dhermes` Click CLI, REPL, HITL prompts, and subcommands."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Self

import pytest
from click.testing import CliRunner
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool, tool

from deepagents_hermes.cli.app import cli, main
from deepagents_hermes.cli.commands.gateway_cmd import start_gateway_host
from deepagents_hermes.cli.repl import run_repl
from deepagents_hermes.config import (
    HermesConfig,
    MCPServerConfig,
    SecurityConfig,
    load_config,
    resolve_paths,
    save_config,
)
from deepagents_hermes.skills import SkillManager
from deepagents_hermes.storage import SessionArchive
from tests.conftest import ScriptedFakeChatModel


def test_cli_profile_config_tools_skills_sessions_and_cron_subcommands(tmp_path: Path) -> None:
    runner = CliRunner()
    env = {"DEEPAGENTS_HERMES_HOME": str(tmp_path)}

    assert runner.invoke(cli, ["config", "init"], env=env).exit_code == 0
    assert (
        runner.invoke(
            cli, ["config", "set", "model.primary", "openai:gpt-4o-mini"], env=env
        ).exit_code
        == 0
    )
    res = runner.invoke(cli, ["config", "get", "model.primary"], env=env)
    assert res.exit_code == 0 and "openai:gpt-4o-mini" in res.output

    # Secret keys cannot be written to config.yaml, and .env secrets are redacted in `config show`.
    secret_res = runner.invoke(
        cli, ["config", "set", "model.api_key", "sk-secretvalue123456789"], env=env
    )
    assert secret_res.exit_code != 0

    paths = resolve_paths(base_dir=tmp_path)
    paths.env_file.write_text("OPENAI_API_KEY=sk-proj-supersecret987654321\n", encoding="utf-8")
    show_res = runner.invoke(cli, ["config", "show"], env=env)
    assert show_res.exit_code == 0
    assert "openai:gpt-4o-mini" in show_res.output
    assert "sk-proj-supersecret987654321" not in show_res.output

    # `config get` must preserve parent key context so nested MCP env/headers stay masked.
    cfg = load_config(paths)
    cfg.mcp_servers["demo"] = MCPServerConfig(
        command="npx",
        env={"DEMO_KEY": "plain-env-secret-value"},
        headers={"Authorization": "Bearer raw-header-secret", "X-Region": "us-east"},
    )
    save_config(paths, cfg)

    get_env_dict = runner.invoke(cli, ["config", "get", "mcp_servers.demo.env"], env=env)
    assert get_env_dict.exit_code == 0
    assert "plain-env-secret-value" not in get_env_dict.output
    assert "[REDACTED]" in get_env_dict.output

    get_env_leaf = runner.invoke(cli, ["config", "get", "mcp_servers.demo.env.DEMO_KEY"], env=env)
    assert get_env_leaf.exit_code == 0
    assert "plain-env-secret-value" not in get_env_leaf.output
    assert "[REDACTED]" in get_env_leaf.output

    get_auth = runner.invoke(
        cli, ["config", "get", "mcp_servers.demo.headers.Authorization"], env=env
    )
    assert get_auth.exit_code == 0
    assert "raw-header-secret" not in get_auth.output
    assert "[REDACTED]" in get_auth.output

    get_region = runner.invoke(cli, ["config", "get", "mcp_servers.demo.headers.X-Region"], env=env)
    assert get_region.exit_code == 0 and "us-east" in get_region.output

    assert (
        runner.invoke(cli, ["profile", "create", "study", "--clone", "default"], env=env).exit_code
        == 0
    )
    list_prof = runner.invoke(cli, ["profile", "list"], env=env)
    assert list_prof.exit_code == 0 and "study" in list_prof.output
    assert runner.invoke(cli, ["profile", "delete", "study"], env=env).exit_code == 0
    assert "study" not in runner.invoke(cli, ["profile", "list"], env=env).output

    tools_res = runner.invoke(cli, ["tools", "list"], env=env)
    assert tools_res.exit_code == 0
    assert "memory" in tools_res.output and "session_search" in tools_res.output

    # Create a custom user skill and verify both built-in and user skills appear.
    SkillManager(paths.skills_dir).create(
        "custom-helper",
        "---\nname: custom-helper\ndescription: Custom CLI test skill\n---\n\n# Custom\n",
    )
    skills_res = runner.invoke(cli, ["skills", "list"], env=env)
    assert skills_res.exit_code == 0
    assert "skill-creator" in skills_res.output
    assert "custom-helper" in skills_res.output

    skill_show = runner.invoke(cli, ["skills", "show", "skill-creator"], env=env)
    assert skill_show.exit_code == 0 and "skill-creator" in skill_show.output

    # Populate SessionArchive and verify sessions list / search / show.
    archive = SessionArchive(paths.archive_db)
    try:
        archive.create_session(
            "sess-cli-1",
            "thread-cli-1",
            source="cli",
            model="openai:gpt-4o-mini",
            title="CLI Session",
        )
        archive.append_message("sess-cli-1", "user", "Explain the quantum flux capacitor")
        archive.append_message("sess-cli-1", "assistant", "It stabilizes temporal pathways.")
    finally:
        archive.close()

    sess_list = runner.invoke(cli, ["sessions", "list"], env=env)
    assert sess_list.exit_code == 0 and "sess-cli-1" in sess_list.output
    sess_search = runner.invoke(cli, ["sessions", "search", "quantum"], env=env)
    assert sess_search.exit_code == 0 and "sess-cli-1" in sess_search.output
    sess_show = runner.invoke(cli, ["sessions", "show", "sess-cli-1"], env=env)
    assert sess_show.exit_code == 0 and "temporal pathways" in sess_show.output

    add_res = runner.invoke(
        cli,
        ["cron", "add", "--name", "ping", "--schedule", "0 9 * * *", "--prompt", "hi"],
        env=env,
    )
    assert add_res.exit_code == 0
    cron_list = runner.invoke(cli, ["cron", "list"], env=env)
    assert cron_list.exit_code == 0 and "ping" in cron_list.output

    # Extract job ID and remove it.
    job_id = next(tok for tok in cron_list.output.split() if tok.startswith("cron-"))
    rm_res = runner.invoke(cli, ["cron", "remove", job_id], env=env)
    assert rm_res.exit_code == 0
    assert "ping" not in runner.invoke(cli, ["cron", "list"], env=env).output


def test_cli_repl_slash_command_and_hitl_approval_prompt(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)

    fake_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c1", "name": "execute", "args": {"command": "rm -rf deny-target"}}
                ],
            ),
            AIMessage(content="Denied as requested."),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c2", "name": "execute", "args": {"command": "rm -rf session-target"}}
                ],
            ),
            AIMessage(content="Session approved done."),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c3", "name": "execute", "args": {"command": "rm -rf perm-target"}}
                ],
            ),
            AIMessage(content="Perm approved done."),
        ]
    )

    inputs = iter(
        [
            "/help",
            "/skills",
            "run danger",
            "n",
            "run danger session",
            "s",
            "run danger permanent",
            "a",
            "/exit",
        ]
    )
    outputs: list[str] = []
    asyncio.run(
        run_repl(
            config=HermesConfig(security=SecurityConfig(approval_mode="prompt")),
            paths=paths,
            workspace_dir=ws,
            model_override=fake_llm,
            input_fn=lambda _: next(inputs),
            output_fn=outputs.append,
        )
    )
    joined = "\n".join(outputs)
    assert "/compress" in joined
    assert "skill-creator" in joined
    assert "approval" in joined.lower()
    assert "[y] allow / [s] session / [a] permanent / [n] deny" in joined
    assert "Denied as requested." in joined
    assert "Session approved done." in joined
    assert "Perm approved done." in joined
    persisted = load_config(paths)
    assert "rm -rf perm-target" in persisted.security.allowed_command_patterns


def test_cli_repl_keyboard_interrupt_cancels_turn_and_eof_exits(tmp_path: Path) -> None:
    import signal

    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)

    class SlowSigintLLM(ScriptedFakeChatModel):
        async def _agenerate(
            self,
            messages: list[Any],
            stop: list[str] | None = None,
            run_manager: Any = None,
            **kwargs: Any,
        ) -> Any:
            del messages, stop, run_manager, kwargs
            os.kill(os.getpid(), signal.SIGINT)
            await asyncio.sleep(5)
            return super()._generate([])

    prompt_count = 0

    def fake_input(_prompt: str) -> str:
        nonlocal prompt_count
        prompt_count += 1
        if prompt_count == 1:
            raise KeyboardInterrupt()
        if prompt_count == 2:
            return "trigger interrupt"
        raise EOFError()

    outputs: list[str] = []
    asyncio.run(
        run_repl(
            config=HermesConfig(),
            paths=paths,
            workspace_dir=ws,
            model_override=SlowSigintLLM(),
            input_fn=fake_input,
            output_fn=outputs.append,
        )
    )
    joined = "\n".join(outputs)
    assert "interrupted" in joined.lower()
    assert "turn cancelled" in joined.lower()
    assert prompt_count == 3


def test_cli_run_oneshot_loads_env_secrets_without_overwriting_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    home = tmp_path / "home"
    paths = resolve_paths(base_dir=home)
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)

    paths.env_file.write_text(
        "CLI_TEST_SECRET_A=from_dotenv\nCLI_TEST_SECRET_B=should_not_override\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("CLI_TEST_SECRET_B", "already_set")
    monkeypatch.delenv("CLI_TEST_SECRET_A", raising=False)

    fake_llm = ScriptedFakeChatModel(responses=[AIMessage(content="One-shot reply ok.")])
    monkeypatch.setattr(
        "deepagents_hermes.agent.factory.create_chat_model", lambda *_a, **_kw: fake_llm
    )

    res = runner.invoke(
        cli,
        ["run", "--workspace", str(ws), "Hello one-shot"],
        env={"DEEPAGENTS_HERMES_HOME": str(home)},
    )
    assert res.exit_code == 0
    assert "One-shot reply ok." in res.output
    assert os.environ.get("CLI_TEST_SECRET_A") == "from_dotenv"
    assert os.environ.get("CLI_TEST_SECRET_B") == "already_set"
    if paths.config_file.exists():
        assert "from_dotenv" not in paths.config_file.read_text(encoding="utf-8")


def test_cli_bare_invocation_routes_to_chat_and_gateway_start_wiring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    home = tmp_path / "home"
    called: dict[str, Any] = {}

    async def fake_run_repl(
        config: HermesConfig, paths: Any, workspace_dir: Path, **kwargs: Any
    ) -> str:
        called["config"] = config
        called["paths"] = paths
        called["workspace_dir"] = workspace_dir
        called["kwargs"] = kwargs
        return "thread-test"

    monkeypatch.setattr("deepagents_hermes.cli.app.run_repl", fake_run_repl)

    res = runner.invoke(cli, ["--profile", "work"], env={"DEEPAGENTS_HERMES_HOME": str(home)})
    assert res.exit_code == 0
    assert called["paths"].home == home / "profiles" / "work"

    # Gateway start wiring test without binding an external port permanently.
    gw_called: dict[str, Any] = {}

    async def fake_serve_forever(self: Any, *, stop_event: Any = None) -> None:
        del stop_event
        gw_called["adapters"] = [a.name for a in self.adapters]
        gw_called["cron"] = self.cron_scheduler is not None

    monkeypatch.setattr(
        "deepagents_hermes.gateway.host.GatewayHost.serve_forever", fake_serve_forever
    )
    fake_llm = ScriptedFakeChatModel(responses=[AIMessage(content="ok")])
    monkeypatch.setattr(
        "deepagents_hermes.agent.factory.create_chat_model", lambda *_a, **_kw: fake_llm
    )

    gw_res = runner.invoke(
        cli,
        ["gateway", "start", "--port", "0", "--no-cron"],
        env={"DEEPAGENTS_HERMES_HOME": str(home)},
    )
    assert gw_res.exit_code == 0
    assert gw_called["adapters"] == ["http"]
    assert gw_called["cron"] is False


def test_cli_cron_tick_and_run_and_module_entrypoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    home = tmp_path / "home"
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    env = {"DEEPAGENTS_HERMES_HOME": str(home)}

    add_res = runner.invoke(
        cli,
        ["cron", "add", "--name", "manual-job", "--schedule", "0 9 * * *", "--prompt", "run check"],
        env=env,
    )
    assert add_res.exit_code == 0
    list_res = runner.invoke(cli, ["cron", "list"], env=env)
    job_id = next(tok for tok in list_res.output.split() if tok.startswith("cron-"))

    fake_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Cron manual output."),
            AIMessage(content="Cron tick output."),
        ]
    )
    monkeypatch.setattr(
        "deepagents_hermes.agent.factory.create_chat_model", lambda *_a, **_kw: fake_llm
    )

    run_res = runner.invoke(cli, ["cron", "run", job_id, "--workspace", str(ws)], env=env)
    assert run_res.exit_code == 0
    assert "Cron manual output." in run_res.output

    tick_res = runner.invoke(cli, ["cron", "tick", "--workspace", str(ws)], env=env)
    assert tick_res.exit_code == 0

    help_res = runner.invoke(cli, ["--help"])
    assert help_res.exit_code == 0 and "chat" in help_res.output and "gateway" in help_res.output
    assert callable(main)

    proc = subprocess.run(
        [sys.executable, "-m", "deepagents_hermes", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "Usage:" in proc.stdout


def test_cli_repl_invalid_model_slash_command_does_not_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)

    def _bad_init(spec: str, **kwargs: Any) -> Any:
        del kwargs
        raise ValueError(f"Unknown model provider: {spec}")

    monkeypatch.setattr("deepagents_hermes.agent.models.init_chat_model", _bad_init)

    inputs = iter(["/model bogus:invalid-model", "/help", "/exit"])
    outputs: list[str] = []
    asyncio.run(
        run_repl(
            config=HermesConfig(),
            paths=paths,
            workspace_dir=ws,
            model_override=ScriptedFakeChatModel(responses=[AIMessage(content="ok")]),
            input_fn=lambda _: next(inputs),
            output_fn=outputs.append,
        )
    )
    joined = "\n".join(outputs)
    assert "[error]" in joined
    assert "Unknown model provider: bogus:invalid-model" in joined
    assert "可用斜杠命令：" in joined


def test_cli_cron_add_uses_configured_default_delivery_target(tmp_path: Path) -> None:
    runner = CliRunner()
    home = tmp_path / "home"
    paths = resolve_paths(base_dir=home)
    paths.ensure_dirs()
    cfg = HermesConfig()
    cfg.cron.default_delivery_target = "telegram:555123"
    save_config(paths, cfg)

    env = {"DEEPAGENTS_HERMES_HOME": str(home)}
    add_res = runner.invoke(
        cli,
        ["cron", "add", "--name", "cfg-job", "--schedule", "0 9 * * *", "--prompt", "hi"],
        env=env,
    )
    assert add_res.exit_code == 0
    list_res = runner.invoke(cli, ["cron", "list"], env=env)
    assert "target=telegram:555123" in list_res.output


def test_cli_and_gateway_wire_mcp_loader_and_exclude_from_webhook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    home = tmp_path / "home"
    paths = resolve_paths(base_dir=home)
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)

    @tool
    def mcp_ping(text: str) -> str:
        """MCP ping tool."""
        return f"pong:{text}"

    loader_calls: list[dict[str, MCPServerConfig]] = []

    class _FakeMCPLoader:
        def __init__(self, servers: dict[str, MCPServerConfig]) -> None:
            loader_calls.append(dict(servers))

        async def __aenter__(self) -> Self:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def load_tools(self) -> list[BaseTool]:
            return [mcp_ping]

    monkeypatch.setattr("deepagents_hermes.cli.app.MCPLoader", _FakeMCPLoader)
    monkeypatch.setattr("deepagents_hermes.cli.repl.MCPLoader", _FakeMCPLoader)
    monkeypatch.setattr("deepagents_hermes.cli.commands.gateway_cmd.MCPLoader", _FakeMCPLoader)

    # 1. When "mcp" is NOT enabled, MCPLoader must not be called.
    disabled_cfg = HermesConfig(
        mcp_servers={"demo": MCPServerConfig(transport="stdio", command="echo")}
    )
    save_config(paths, disabled_cfg)
    oneshot_llm_disabled = ScriptedFakeChatModel(responses=[AIMessage(content="no mcp")])
    monkeypatch.setattr(
        "deepagents_hermes.agent.factory.create_chat_model",
        lambda *_a, **_kw: oneshot_llm_disabled,
    )
    res_no_mcp = runner.invoke(
        cli,
        ["run", "--workspace", str(ws), "hello"],
        env={"DEEPAGENTS_HERMES_HOME": str(home)},
    )
    assert res_no_mcp.exit_code == 0
    assert loader_calls == []
    assert "mcp_ping" not in oneshot_llm_disabled.bound_tool_names

    # 2. When "mcp" IS enabled, oneshot, REPL, and gateway load MCP tools (and exclude from webhook).
    enabled_cfg = HermesConfig(
        mcp_servers={"demo": MCPServerConfig(transport="stdio", command="echo")}
    )
    enabled_cfg.toolsets.enabled = [*enabled_cfg.toolsets.enabled, "mcp"]
    save_config(paths, enabled_cfg)

    oneshot_llm_enabled = ScriptedFakeChatModel(responses=[AIMessage(content="with mcp")])
    monkeypatch.setattr(
        "deepagents_hermes.agent.factory.create_chat_model",
        lambda *_a, **_kw: oneshot_llm_enabled,
    )
    res_mcp = runner.invoke(
        cli,
        ["run", "--workspace", str(ws), "hello"],
        env={"DEEPAGENTS_HERMES_HOME": str(home)},
    )
    assert res_mcp.exit_code == 0
    assert len(loader_calls) == 1
    assert "mcp_ping" in oneshot_llm_enabled.bound_tool_names

    repl_llm = ScriptedFakeChatModel(responses=[AIMessage(content="repl ok")])
    repl_inputs = iter(["hi", "/exit"])
    asyncio.run(
        run_repl(
            enabled_cfg,
            paths,
            ws,
            model_override=repl_llm,
            input_fn=lambda _: next(repl_inputs),
            output_fn=lambda _s: None,
        )
    )
    assert len(loader_calls) == 2
    assert "mcp_ping" in repl_llm.bound_tool_names

    gw_captured: dict[str, Any] = {}

    async def fake_serve_forever(self: Any, *, stop_event: Any = None) -> None:
        del stop_event
        gw_captured["chat_tools"] = {
            t.name
            for t in self.router.runtime.bundle.graph.nodes["tools"].bound.tools_by_name.values()
        }
        gw_captured["webhook_tools"] = {
            t.name
            for t in self.router.webhook_runtime.bundle.graph.nodes[
                "tools"
            ].bound.tools_by_name.values()
        }

    monkeypatch.setattr(
        "deepagents_hermes.gateway.host.GatewayHost.serve_forever", fake_serve_forever
    )
    gw_llm = ScriptedFakeChatModel(responses=[AIMessage(content="gw ok")])
    monkeypatch.setattr(
        "deepagents_hermes.agent.factory.create_chat_model", lambda *_a, **_kw: gw_llm
    )
    asyncio.run(
        start_gateway_host(
            enabled_cfg,
            paths,
            ws,
            port=0,
            enable_cron=False,
        )
    )
    assert len(loader_calls) == 3
    assert "mcp_ping" in gw_captured["chat_tools"]
    assert "mcp_ping" not in gw_captured["webhook_tools"]


def test_tui_render_resumed_session_displays_banner_and_recent_messages(tmp_path: Path) -> None:
    from io import StringIO

    from rich.console import Console

    from deepagents_hermes.cli.tui import TerminalUI
    from deepagents_hermes.storage import SessionArchive

    archive = SessionArchive(tmp_path / "archive.db")
    try:
        sess = archive.create_session(
            "sess-1",
            "thread-resumed",
            source="cli",
            model="openai:qwen4-max",
            title="Refactor auth flow",
        )
        archive.append_message("sess-1", "user", "Let us refactor auth")
        archive.append_message("sess-1", "assistant", "Sure, starting with token checks.")
        transcript = archive.get_session_transcript("sess-1")
        assert transcript is not None
        sess_loaded, msgs = transcript
    finally:
        archive.close()

    buf = StringIO()
    tui = TerminalUI(
        history_file=tmp_path / "hist",
        workspace_dir=tmp_path,
        get_status=lambda: {"model": "openai:qwen4-max", "thread_id": "thread-resumed"},
        get_skills=list,
    )
    tui.console = Console(file=buf, width=100, force_terminal=False)
    tui.render_resumed_session(sess_loaded, msgs)
    rendered = buf.getvalue()
    assert "thread-resumed" in rendered
    assert "Refactor auth flow" in rendered
    assert "Let us refactor auth" in rendered
    assert "Sure, starting with token checks." in rendered
    assert sess.session_id == "sess-1"

    buf_bye = StringIO()
    tui.console = Console(file=buf_bye, width=100, force_terminal=False)
    tui.print_goodbye("thread-resumed")
    bye_text = buf_bye.getvalue()
    assert "dhermes -c" in bye_text
    assert "dhermes --resume thread-resumed" in bye_text


def test_cli_continue_and_resume_flags_resolve_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    home = tmp_path / "home"
    paths = resolve_paths(base_dir=home)
    paths.ensure_dirs()
    archive = SessionArchive(paths.archive_db)
    try:
        archive.create_session("s1", "thread-older-111", source="cli", title="Old")
        archive.create_session("s2", "thread-latest-222", source="cli", title="Latest")
    finally:
        archive.close()

    captured_threads: list[str | None] = []

    async def fake_run_repl(
        config: HermesConfig, paths: Any, workspace_dir: Path, **kwargs: Any
    ) -> str:
        del config, paths, workspace_dir
        captured_threads.append(kwargs.get("thread_id"))
        return str(kwargs.get("thread_id") or "thread-new")

    monkeypatch.setattr("deepagents_hermes.cli.app.run_repl", fake_run_repl)

    res_c = runner.invoke(cli, ["-c"], env={"DEEPAGENTS_HERMES_HOME": str(home)})
    assert res_c.exit_code == 0
    assert captured_threads[-1] == "thread-latest-222"

    res_r = runner.invoke(
        cli, ["--resume", "thread-older"], env={"DEEPAGENTS_HERMES_HOME": str(home)}
    )
    assert res_r.exit_code == 0
    assert captured_threads[-1] == "thread-older-111"
