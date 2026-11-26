"""Unit tests for regex-capable grep backend, subagents toggle, and incremental archiving."""

from __future__ import annotations

from pathlib import Path

from langchain_core.messages import AIMessage, HumanMessage

from deepagents_hermes.agent import build_hermes_agent, build_hermes_backend
from deepagents_hermes.config import HermesConfig, resolve_paths
from deepagents_hermes.middleware import SessionArchiveMiddleware
from deepagents_hermes.storage import SessionArchive
from tests.conftest import ScriptedFakeChatModel


def test_regex_grep_backend_supports_regex_and_host_absolute_paths(tmp_path: Path) -> None:
    """Verify `grep` supports regex alternation (`|`) and normalizes host absolute paths."""
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    (ws / "pkg").mkdir(parents=True)
    (ws / "pkg" / "sample.py").write_text(
        "def alpha():\n    raise ValueError('bad')\n\ndef beta():\n    assert True\n",
        encoding="utf-8",
    )

    backend, _ = build_hermes_backend(ws, paths)
    res = backend.grep(r"ValueError|assert\s+True", path="/pkg")
    assert res.error is None
    assert res.matches is not None
    assert len(res.matches) == 2
    assert {m["path"] for m in res.matches} == {"/pkg/sample.py"}

    # Host absolute path inside workspace is transparently normalized instead of failing
    res_abs = backend.grep(r"def (alpha|beta)", path=str(ws / "pkg"))
    assert res_abs.error is None
    assert res_abs.matches is not None
    assert len(res_abs.matches) == 2

    # Invalid regex falls back safely to literal search
    res_lit = backend.grep("ValueError('bad", path="/pkg")
    assert res_lit.error is None
    assert res_lit.matches is not None
    assert len(res_lit.matches) == 1


def test_subagents_enabled_false_omits_task_tool(tmp_path: Path) -> None:
    """Verify `toolsets.subagents_enabled=False` removes `task` from the compiled agent."""
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir()

    cfg = HermesConfig.model_validate(
        {"toolsets": {"enabled": ["learning"], "subagents_enabled": False}}
    )
    fake_llm = ScriptedFakeChatModel(responses=[AIMessage(content="ok")])
    bundle = build_hermes_agent(cfg, paths, workspace_dir=ws, model=fake_llm)
    try:
        tools_node = bundle.graph.nodes.get("tools")
        assert tools_node is not None
        bound_tools = getattr(tools_node.bound, "tools_by_name", {})
        assert "task" not in bound_tools
        assert "grep" in bound_tools
        assert "regular expressions" in bound_tools["grep"].description
    finally:
        bundle.session_archive.close()


def test_session_archive_incremental_after_model_no_double_counting(tmp_path: Path) -> None:
    """Verify `after_model` persists usage incrementally and `after_agent` does not double count."""
    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:
        mw = SessionArchiveMiddleware(archive, source="cli", model_name="fake")
        cfg = {"configurable": {"thread_id": "t-inc"}}

        msg1 = HumanMessage(content="Fix bug", id="h1")
        ai1 = AIMessage(
            content="",
            id="a1",
            tool_calls=[{"id": "tc1", "name": "grep", "args": {"pattern": "foo"}}],
            usage_metadata={
                "input_tokens": 1000,
                "output_tokens": 50,
                "total_tokens": 1050,
                "input_token_details": {"cache_read": 800},
            },
        )
        state = {"messages": [msg1, ai1]}
        upd1 = mw.after_model(state, config=cfg)
        assert upd1 is not None
        state.update(upd1)

        totals_mid = archive.get_usage_totals()
        assert totals_mid.input_tokens == 1000
        assert totals_mid.cache_read_tokens == 800
        assert totals_mid.tool_calls == 1

        # Running after_agent with the same state must not double-count
        upd2 = mw.after_agent(state, config=cfg)
        assert upd2 is None
        totals_end = archive.get_usage_totals()
        assert totals_end.input_tokens == 1000
        assert totals_end.tool_calls == 1
    finally:
        archive.close()
