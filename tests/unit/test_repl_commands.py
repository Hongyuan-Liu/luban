"""Unit tests for REPL slash commands, `@file/@dir` expansion, `!command` shell, and completers."""

from __future__ import annotations

import asyncio
from pathlib import Path

from langchain_core.messages import AIMessage
from prompt_toolkit.document import Document

from luban.cli.input_expander import expand_at_references, list_workspace_paths, run_local_shell
from luban.cli.repl import run_repl
from luban.cli.tui import HermesSlashCompleter
from luban.config import HermesConfig, resolve_paths
from tests.conftest import ScriptedFakeChatModel


def test_expand_at_references_files_dirs_security_and_emails(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "auth.py").write_text("def login():\n    return True\n", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")

    expanded, labels = expand_at_references(
        "请重构 @src/auth.py 并查看 @src/，联系 dev@example.com 不要展开 @../secret.txt",
        ws,
    )
    assert labels == ["src/auth.py", "src/"]
    assert '<referenced_file path="src/auth.py">' in expanded
    assert "def login():" in expanded
    assert '<referenced_directory path="src/">' in expanded
    assert "auth.py" in expanded
    assert "TOP_SECRET" not in expanded


def test_completer_supports_slash_and_at_workspace_paths(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "pkg").mkdir(parents=True)
    (ws / "pkg" / "demo.py").write_text("x = 1\n", encoding="utf-8")
    (ws / ".git").mkdir()
    (ws / ".git" / "config").write_text("", encoding="utf-8")

    paths = list_workspace_paths(ws)
    assert ("pkg/", True) in paths
    assert ("pkg/demo.py", False) in paths
    assert all(".git" not in p for p, _ in paths)

    completer = HermesSlashCompleter(
        get_skills=lambda: [{"name": "demo-skill", "description": "Demo"}],
        workspace_dir=ws,
    )
    slash_cmds = [c.text for c in completer.get_completions(Document("/in"), None)]
    assert "/init" in slash_cmds

    at_items = [c.text for c in completer.get_completions(Document("check @pkg/de"), None)]
    assert "@pkg/demo.py" in at_items


def test_run_local_shell_captures_output_and_exit_code(tmp_path: Path) -> None:
    code, out = asyncio.run(run_local_shell("echo hello-luban", tmp_path))
    assert code == 0
    assert out == "hello-luban"

    code_err, _ = asyncio.run(run_local_shell("exit 7", tmp_path))
    assert code_err == 7


def test_repl_new_slash_commands_at_ref_and_bang_shell(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "hello.py").write_text("print('hi')\n", encoding="utf-8")

    seen_prompts: list[str] = []

    class CapturingFakeChatModel(ScriptedFakeChatModel):
        async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
            for m in reversed(messages):
                if getattr(m, "type", "") == "human":
                    seen_prompts.append(str(m.content))
                    break
            return await super()._agenerate(messages, stop=stop, run_manager=run_manager, **kwargs)

    fake_llm = CapturingFakeChatModel(
        responses=[
            AIMessage(content="Got shell output and hello.py!"),
            AIMessage(content="AGENTS.md drafted."),
        ]
    )

    inputs = iter(
        [
            "/status",
            "/context",
            "/memory add Prefer ruff format",
            "/memory user Likes concise Chinese",
            "/memory",
            "/cost",
            "!echo bang-marker-42",
            "分析 @hello.py 和上面的命令输出",
            "/init 重点说明测试命令",
            "/clear",
            "/exit",
        ]
    )
    outputs: list[str] = []
    final_thread = asyncio.run(
        run_repl(
            config=HermesConfig(),
            paths=paths,
            workspace_dir=ws,
            model_override=fake_llm,
            thread_id="thread-initial-1",
            input_fn=lambda _: next(inputs),
            output_fn=outputs.append,
        )
    )
    joined = "\n".join(outputs)
    assert "Luban 版本" in joined
    assert "上下文拆解" in joined
    assert "已写入 MEMORY.md" in joined
    assert "已写入 USER.md" in joined
    assert "Prefer ruff format" in joined
    assert "Likes concise Chinese" in joined
    assert "bang-marker-42" in joined
    assert "[ref] hello.py" in joined
    assert "Got shell output and hello.py!" in joined
    assert "AGENTS.md drafted." in joined
    assert "已清空上下文并开启新会话线程" in joined
    assert final_thread != "thread-initial-1"

    # First LLM turn must contain both `!` shell output and `@hello.py` file contents
    assert len(seen_prompts) == 2
    assert "bang-marker-42" in seen_prompts[0]
    assert '<referenced_file path="hello.py">' in seen_prompts[0]
    assert "print('hi')" in seen_prompts[0]
    # Second LLM turn came from `/init`
    assert "AGENTS.md" in seen_prompts[1]
    assert "重点说明测试命令" in seen_prompts[1]


def test_review_slash_command_enabled_and_disabled(tmp_path: Path) -> None:
    from luban.runtime.commands import BUILTIN_SLASH_CATALOG, dispatch_slash_command
    from luban.storage import SessionArchive

    assert any(cmd == "/review" for cmd, _ in BUILTIN_SLASH_CATALOG)

    archive = SessionArchive(tmp_path / "archive.sqlite")
    try:

        class _StubRuntime:
            def __init__(self, cfg: HermesConfig) -> None:
                self.config = cfg
                self.session_archive = archive

            def rotate_session_thread(self, thread_id: str) -> str:
                return thread_id

            def switch_model(self, model_spec: str) -> str:
                return model_spec

            def discover_skills(self) -> list[dict[str, str]]:
                return []

            def cancel_turn(self, thread_id: str) -> bool:
                return False

            def current_model_name(self) -> str:
                return "test"

            async def compress_thread(self, thread_id: str, *, focus: str | None = None) -> str:
                return ""

            async def undo_last_turn(self, thread_id: str) -> str:
                return ""

            async def retry_last_turn(self, thread_id: str) -> tuple[str, str | None]:
                return ("", None)

        enabled_cfg = HermesConfig()
        enabled_cfg.toolsets.subagents_enabled = True
        enabled_rt = _StubRuntime(enabled_cfg)

        res = asyncio.run(dispatch_slash_command(enabled_rt, "t1", "/review check auth"))
        assert res.handled is True
        assert res.forwarded_prompt is not None
        assert "reviewer" in res.forwarded_prompt
        assert "check auth" in res.forwarded_prompt

        res_no_focus = asyncio.run(dispatch_slash_command(enabled_rt, "t1", "/review"))
        assert res_no_focus.handled is True
        assert res_no_focus.forwarded_prompt is not None
        assert "reviewer" in res_no_focus.forwarded_prompt

        disabled_cfg = HermesConfig()
        disabled_cfg.toolsets.subagents_enabled = False
        disabled_rt = _StubRuntime(disabled_cfg)

        disabled_res = asyncio.run(dispatch_slash_command(disabled_rt, "t1", "/review check auth"))
        assert disabled_res.handled is True
        assert disabled_res.forwarded_prompt is None
        assert "subagents_enabled" in disabled_res.output or "子代理" in disabled_res.output
    finally:
        archive.close()
