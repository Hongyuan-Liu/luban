"""Unit tests for config paths, schema, loader, logging, and ScriptedFakeChatModel."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import tool

from deepagents_hermes.config import (
    HermesConfig,
    create_profile,
    delete_profile,
    get_config_value,
    list_profiles,
    load_config,
    load_env_secrets,
    redact_secrets,
    resolve_paths,
    save_config,
    set_config_value,
    setup_logging,
)


def test_resolve_paths_default_and_profile_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEEPAGENTS_HERMES_HOME", str(tmp_path))
    default_paths = resolve_paths()
    work_paths = resolve_paths(profile="work")
    assert default_paths.home == tmp_path
    assert work_paths.home == tmp_path / "profiles" / "work"
    assert work_paths.memories_dir == work_paths.home / "memories"
    assert work_paths.archive_db == work_paths.home / "state" / "archive.sqlite"
    assert work_paths.checkpoints_db == work_paths.home / "state" / "checkpoints.sqlite"
    assert work_paths.cron_jobs_file == work_paths.home / "cron" / "jobs.json"
    assert work_paths.cron_lock_file == work_paths.home / "cron" / ".tick.lock"
    assert work_paths.cron_outputs_dir == work_paths.home / "cron" / "outputs"
    assert work_paths.gateway_routes_file == work_paths.home / "state" / "gateway_routes.json"


def test_profile_validation_create_list_clone_and_delete(tmp_path: Path) -> None:
    base = resolve_paths(base_dir=tmp_path)
    base.ensure_dirs()
    set_config_value(base, "memory.memory_char_limit", 1800)
    base.soul_file.write_text("Stay curious.", encoding="utf-8")
    base.archive_db.write_text("do-not-copy", encoding="utf-8")

    cloned = create_profile("dev", clone_from="default", base_dir=tmp_path)
    assert load_config(cloned).memory.memory_char_limit == 1800
    assert cloned.soul_file.read_text(encoding="utf-8") == "Stay curious."
    assert not cloned.archive_db.exists()
    assert "dev" in list_profiles(base_dir=tmp_path)

    with pytest.raises(ValueError):
        create_profile("default", base_dir=tmp_path)
    with pytest.raises(ValueError):
        create_profile("../escape", base_dir=tmp_path)
    with pytest.raises(ValueError):
        delete_profile("default", base_dir=tmp_path)

    delete_profile("dev", base_dir=tmp_path)
    assert "dev" not in list_profiles(base_dir=tmp_path)


def test_config_defaults_roundtrip_and_secret_rejection(tmp_path: Path) -> None:
    defaults = HermesConfig()
    assert defaults.memory.memory_char_limit == 2200
    assert defaults.memory.user_char_limit == 1375
    assert defaults.context.max_file_chars == 20000
    assert defaults.learning.nudge_min_tool_calls == 5
    assert defaults.learning.nudge_interval_turns == 3
    assert defaults.security.approval_mode == "prompt"
    assert defaults.cron.tick_seconds == 60
    assert defaults.toolsets.enabled == ["core", "learning", "automation"]

    paths = resolve_paths(base_dir=tmp_path)
    paths.ensure_dirs()
    cfg = set_config_value(paths, "model.primary", "openai:gpt-4o-mini")
    assert get_config_value(cfg, "model.primary") == "openai:gpt-4o-mini"
    assert load_config(paths).model.primary == "openai:gpt-4o-mini"

    # Allowing *_env metadata keys is permitted; storing raw secrets is rejected.
    cfg_env = set_config_value(paths, "model.api_key_env", "OPENAI_API_KEY")
    assert cfg_env.model.api_key_env == "OPENAI_API_KEY"

    with pytest.raises(ValueError, match="secret"):
        set_config_value(paths, "model.api_key", "sk-secret1234567890")
    with pytest.raises(ValueError, match="secret"):
        set_config_value(paths, "gateway.token", "tok-123456")

    save_config(paths, cfg_env)
    assert load_config(paths).model.api_key_env == "OPENAI_API_KEY"


def test_load_env_secrets_and_redact_secrets(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path)
    paths.ensure_dirs()
    assert load_env_secrets(paths) == {}

    paths.env_file.write_text(
        'OPENAI_API_KEY=sk-proj-testvalue123456\nCUSTOM_SECRET="my-very-secret-value"\n',
        encoding="utf-8",
    )
    secrets = load_env_secrets(paths)
    assert secrets["OPENAI_API_KEY"] == "sk-proj-testvalue123456"
    assert secrets["CUSTOM_SECRET"] == "my-very-secret-value"

    redacted = redact_secrets(
        "key=sk-ant-api03-abcdef1234567890 token=ghp_1234567890abcdef1234567890 "
        "custom=my-very-secret-value",
        extra_secrets=list(secrets.values()),
    )
    assert "abcdef1234567890" not in redacted
    assert "1234567890abcdef" not in redacted
    assert "my-very-secret-value" not in redacted
    assert "[REDACTED]" in redacted


def test_logging_creates_profile_log_files_and_redacts(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path)
    paths.ensure_dirs()
    paths.env_file.write_text("BOT_TOKEN=super-secret-env-token-999\n", encoding="utf-8")

    logger = setup_logging(paths, include_gateway=True)
    logger.info("started session with token %s", "super-secret-env-token-999")
    logger.warning("leaked sk-1234567890abcdef1234567890")

    for handler in logger.handlers:
        handler.flush()

    agent_log = (paths.logs_dir / "agent.log").read_text(encoding="utf-8")
    errors_log = (paths.logs_dir / "errors.log").read_text(encoding="utf-8")
    gateway_log = (paths.logs_dir / "gateway.log").read_text(encoding="utf-8")

    assert "super-secret-env-token-999" not in agent_log
    assert "[REDACTED]" in agent_log
    assert "1234567890abcdef" not in errors_log
    assert "[REDACTED]" in errors_log
    assert "started session" in gateway_log
    assert logging.getLogger("deepagents_hermes").level == logging.INFO


def test_logging_redacts_secrets_in_exception_tracebacks_across_all_handlers(
    tmp_path: Path,
) -> None:
    paths = resolve_paths(base_dir=tmp_path)
    paths.ensure_dirs()
    paths.env_file.write_text("API_SECRET=env-exception-secret-42\n", encoding="utf-8")

    logger = setup_logging(paths, include_gateway=True)
    try:
        raise RuntimeError(
            "upstream failure with sk-1234567890abcdef1234567890 and env-exception-secret-42"
        )
    except RuntimeError:
        logger.exception("request failed")

    for handler in logger.handlers:
        handler.flush()

    for filename in ("agent.log", "errors.log", "gateway.log"):
        content = (paths.logs_dir / filename).read_text(encoding="utf-8")
        assert "RuntimeError:" in content
        assert "1234567890abcdef" not in content
        assert "env-exception-secret-42" not in content
        assert "[REDACTED]" in content


def test_scripted_fake_chat_model_records_calls_and_bound_tools() -> None:
    from tests.conftest import ScriptedFakeChatModel

    @tool
    def echo_tool(text: str) -> str:
        """Echo input text."""
        return text

    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"id": "call_1", "name": "echo_tool", "args": {"text": "hi"}}],
            ),
            AIMessage(content="done"),
        ]
    )
    bound = llm.bind_tools([echo_tool])
    assert "echo_tool" in llm.bound_tool_names

    msg1 = bound.invoke([SystemMessage(content="sys"), HumanMessage(content="hello")])
    msg2 = asyncio.run(bound.ainvoke([SystemMessage(content="sys"), HumanMessage(content="next")]))

    assert isinstance(msg1, AIMessage) and msg1.tool_calls[0]["name"] == "echo_tool"
    assert isinstance(msg2, AIMessage) and msg2.content == "done"
    assert len(llm.recorded_calls) == 2
    assert llm.recorded_calls[0][0].content == "sys"
    assert llm.recorded_calls[1][1].content == "next"
