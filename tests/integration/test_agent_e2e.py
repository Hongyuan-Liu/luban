"""End-to-end integration tests for Hermes agent assembly, cache, HITL, and learning."""

from __future__ import annotations

import asyncio
import warnings
from pathlib import Path
from typing import Any

import pytest
from deepagents.backends.composite import CompositeBackend
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.types import Command

from deepagents_hermes.agent import (
    HermesAgentBundle,
    ModelFactory,
    build_default_subagents,
    build_hermes_agent,
    build_hermes_backend,
    create_chat_model,
)
from deepagents_hermes.config import (
    HermesConfig,
    LearningConfig,
    ModelConfig,
    SecurityConfig,
    SkillsConfig,
    resolve_paths,
)
from deepagents_hermes.memory import CuratedMemoryStore
from deepagents_hermes.skills import SkillManager
from deepagents_hermes.storage import SessionArchive, open_checkpointer
from deepagents_hermes.tools import ToolContext
from tests.conftest import ScriptedFakeChatModel


def test_e2e_frozen_prompt_cache_and_next_session_memory_refresh(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    paths.soul_file.write_text("Stay pragmatic and concise.", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()

    fake_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "c1",
                        "name": "memory",
                        "args": {"action": "add", "target": "user", "content": "Prefers pytest"},
                    }
                ],
            ),
            AIMessage(content="Saved your preference."),
            AIMessage(content="Got it."),
            AIMessage(content="Welcome back."),
        ]
    )

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            bundle = build_hermes_agent(
                HermesConfig(),
                paths,
                workspace_dir=ws,
                checkpointer=checkpointer,
                model=fake_llm,
                personality="concise",
            )
            try:
                assert isinstance(bundle, HermesAgentBundle)
                assert isinstance(bundle.backend, CompositeBackend)
                await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Remember I prefer pytest")]},
                    config={"configurable": {"thread_id": "t1"}},
                )
                await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Thanks")]},
                    config={"configurable": {"thread_id": "t1"}},
                )
                await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Hello again")]},
                    config={"configurable": {"thread_id": "t2"}},
                )
            finally:
                bundle.session_archive.close()

    asyncio.run(_run())

    assert len(fake_llm.recorded_calls) == 4
    sys_prompts = [call[0].content for call in fake_llm.recorded_calls]
    assert sys_prompts[0] == sys_prompts[1] == sys_prompts[2]
    assert "Stay pragmatic and concise." in str(sys_prompts[0])
    assert "Prefers pytest" not in str(sys_prompts[2])
    assert "Prefers pytest" in str(sys_prompts[3])
    assert "Prefers pytest" in paths.user_file.read_text(encoding="utf-8")


def test_e2e_skill_create_cache_invariance_and_same_session_pin(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir()

    skill_md = (
        "---\n"
        "name: fresh-skill\n"
        "description: Run fresh project diagnostics\n"
        "---\n\n"
        "# Fresh Skill\n\n"
        "Step A: run pytest on the module.\n"
    )
    fake_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "s1",
                        "name": "skill_manage",
                        "args": {
                            "action": "create",
                            "name": "fresh-skill",
                            "content": skill_md,
                        },
                    }
                ],
            ),
            AIMessage(content="Created fresh-skill."),
            AIMessage(content="Executed fresh-skill steps."),
            AIMessage(content="New session ready."),
        ]
    )

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            bundle = build_hermes_agent(
                HermesConfig(),
                paths,
                workspace_dir=ws,
                checkpointer=checkpointer,
                model=fake_llm,
            )
            try:
                await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Create fresh-skill")]},
                    config={"configurable": {"thread_id": "t1"}},
                )
                await bundle.graph.ainvoke(
                    {
                        "messages": [HumanMessage(content="Now run fresh-skill")],
                        "pinned_skills": ["fresh-skill"],
                    },
                    config={"configurable": {"thread_id": "t1"}},
                )
                await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Start a fresh session")]},
                    config={"configurable": {"thread_id": "t2"}},
                )
            finally:
                bundle.session_archive.close()

    asyncio.run(_run())

    assert len(fake_llm.recorded_calls) == 4
    sys_prompts_t1 = [fake_llm.recorded_calls[0][0].content, fake_llm.recorded_calls[1][0].content]
    turn2_call = fake_llm.recorded_calls[2]
    turn3_sys_prompt = fake_llm.recorded_calls[3][0].content

    assert sys_prompts_t1[0] == sys_prompts_t1[-1] == turn2_call[0].content
    assert "fresh-skill" not in str(sys_prompts_t1[0])
    assert "skill-creator" in str(sys_prompts_t1[0])
    assert any(
        "fresh-skill" in str(m.content) and "Step A: run pytest on the module." in str(m.content)
        for m in turn2_call[1:]
    )
    assert "fresh-skill" in str(turn3_sys_prompt)


def test_e2e_hitl_dangerous_execute_interrupt_and_resume(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir()
    tmpdir = ws / "tmpdir"
    tmpdir.mkdir()
    (tmpdir / "keep.txt").write_text("important", encoding="utf-8")

    prompt_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "exec_safe",
                        "name": "execute",
                        "args": {"command": "echo safe-ok"},
                    }
                ],
            ),
            AIMessage(content="Safe command succeeded."),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "exec1",
                        "name": "execute",
                        "args": {"command": "rm -rf tmpdir"},
                    }
                ],
            ),
            AIMessage(content="Deletion was rejected."),
        ]
    )
    deny_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "exec2",
                        "name": "execute",
                        "args": {"command": "rm -rf tmpdir"},
                    }
                ],
            ),
            AIMessage(content="Command was blocked by policy."),
        ]
    )

    async def _run() -> tuple[Any, Any, dict[str, Any]]:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            prompt_bundle = build_hermes_agent(
                HermesConfig(security=SecurityConfig(approval_mode="prompt")),
                paths,
                workspace_dir=ws,
                checkpointer=checkpointer,
                model=prompt_llm,
            )
            deny_bundle = build_hermes_agent(
                HermesConfig(security=SecurityConfig(approval_mode="deny_dangerous")),
                paths,
                workspace_dir=ws,
                checkpointer=checkpointer,
                model=deny_llm,
                session_archive=prompt_bundle.session_archive,
            )
            try:
                safe_cfg = {"configurable": {"thread_id": "hitl-safe"}}
                safe_result = await prompt_bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Run safe command")]},
                    config=safe_cfg,
                )
                safe_state = await prompt_bundle.graph.aget_state(safe_cfg)
                assert safe_state.interrupts == ()
                safe_tool_msgs = [m for m in safe_result["messages"] if isinstance(m, ToolMessage)]
                assert "safe-ok" in str(safe_tool_msgs[0].content)

                prompt_cfg = {"configurable": {"thread_id": "hitl-prompt"}}
                await prompt_bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Delete tmpdir")]},
                    config=prompt_cfg,
                )
                interrupted_state = await prompt_bundle.graph.aget_state(prompt_cfg)

                await prompt_bundle.graph.ainvoke(
                    Command(resume={"decisions": [{"type": "reject", "message": "Denied"}]}),
                    config=prompt_cfg,
                )
                resumed_state = await prompt_bundle.graph.aget_state(prompt_cfg)
                assert resumed_state.interrupts == ()

                deny_cfg = {"configurable": {"thread_id": "hitl-deny"}}
                deny_result = await deny_bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Delete tmpdir")]},
                    config=deny_cfg,
                )
                deny_state = await deny_bundle.graph.aget_state(deny_cfg)
                return interrupted_state, deny_state, deny_result
            finally:
                prompt_bundle.session_archive.close()

    interrupted_state, deny_state, deny_result = asyncio.run(_run())

    assert len(interrupted_state.interrupts) == 1
    deleted = not tmpdir.exists()
    assert not deleted
    assert deny_state.interrupts == ()
    tool_msgs = [m for m in deny_result["messages"] if isinstance(m, ToolMessage)]
    assert len(tool_msgs) == 1
    assert "denied" in str(tool_msgs[0].content).lower()


def test_e2e_session_archive_recall_and_learning_nudge(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir()

    cfg = HermesConfig(
        learning=LearningConfig(nudge_min_tool_calls=2, nudge_interval_turns=1, enabled=True)
    )
    fake_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "td1",
                        "name": "todo",
                        "args": {"action": "add", "content": "Inspect quantum-pickle part 1"},
                    },
                    {
                        "id": "td2",
                        "name": "todo",
                        "args": {"action": "add", "content": "Inspect quantum-pickle part 2"},
                    },
                ],
            ),
            AIMessage(content="Finished quantum-pickle analysis."),
            AIMessage(content="No further updates needed."),
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "ss1",
                        "name": "session_search",
                        "args": {"query": "quantum-pickle"},
                    }
                ],
            ),
            AIMessage(content="Recalled quantum-pickle from previous session."),
        ]
    )

    search_tool_result = ""

    async def _run() -> None:
        nonlocal search_tool_result
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            bundle = build_hermes_agent(
                cfg,
                paths,
                workspace_dir=ws,
                checkpointer=checkpointer,
                model=fake_llm,
            )
            try:
                await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Investigate quantum-pickle")]},
                    config={"configurable": {"thread_id": "s1"}},
                )
                await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Anything else?")]},
                    config={"configurable": {"thread_id": "s1"}},
                )
                s2_res = await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="What did we learn about quantum-pickle?")]},
                    config={"configurable": {"thread_id": "s2"}},
                )
                tool_msgs = [m for m in s2_res["messages"] if isinstance(m, ToolMessage)]
                search_tool_result = "\n".join(str(m.content) for m in tool_msgs)

                # Verify transient nudge was NOT persisted into SessionArchive
                hits = bundle.session_archive.search_discover("Learning Check")
                assert hits == []
            finally:
                bundle.session_archive.close()

    asyncio.run(_run())

    assert len(fake_llm.recorded_calls) == 5
    next_turn_call = fake_llm.recorded_calls[2]
    assert fake_llm.recorded_calls[0][0].content == next_turn_call[0].content
    assert any("learning_nudge" in str(m.additional_kwargs) for m in next_turn_call)
    assert "quantum-pickle" in search_tool_result


def test_e2e_read_only_backend_omits_execute_and_enforces_permissions(tmp_path: Path) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir()

    ro_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "w1",
                        "name": "write_file",
                        "args": {"file_path": "/blocked.txt", "content": "nope"},
                    }
                ],
            ),
            AIMessage(content="Read-only write blocked."),
        ]
    )
    rw_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": "w2",
                        "name": "write_file",
                        "args": {"file_path": "/memories/MEMORY.md", "content": "bypass"},
                    }
                ],
            ),
            AIMessage(content="Direct memory write blocked."),
        ]
    )

    async def _run() -> tuple[dict[str, Any], dict[str, Any]]:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            ro_bundle = build_hermes_agent(
                HermesConfig(),
                paths,
                workspace_dir=ws,
                checkpointer=checkpointer,
                model=ro_llm,
                read_only_backend=True,
            )
            rw_bundle = build_hermes_agent(
                HermesConfig(),
                paths,
                workspace_dir=ws,
                checkpointer=checkpointer,
                model=rw_llm,
                session_archive=ro_bundle.session_archive,
                read_only_backend=False,
            )
            try:
                ro_res = await ro_bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Try writing")]},
                    config={"configurable": {"thread_id": "ro-1"}},
                )
                rw_res = await rw_bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Try writing to /memories/")]},
                    config={"configurable": {"thread_id": "rw-1"}},
                )
                return ro_res, rw_res
            finally:
                ro_bundle.session_archive.close()

    ro_res, rw_res = asyncio.run(_run())

    assert "execute" not in ro_llm.bound_tool_names
    assert "execute" in rw_llm.bound_tool_names
    assert not (ws / "blocked.txt").exists()
    assert not paths.memory_file.exists()

    ro_tool_msgs = [m for m in ro_res["messages"] if isinstance(m, ToolMessage)]
    rw_tool_msgs = [m for m in rw_res["messages"] if isinstance(m, ToolMessage)]
    assert "permission denied" in str(ro_tool_msgs[0].content).lower()
    assert "permission denied" in str(rw_tool_msgs[0].content).lower()

    # Direct verification of build_hermes_backend permissions & routing
    backend, perms = build_hermes_backend(ws, paths, read_only=True)
    assert "/memories/" in backend.routes
    assert "/skills/" in backend.routes
    assert "/builtin-skills/" in backend.routes
    denied_paths = {p for rule in perms if rule.mode == "deny" for p in rule.paths}
    assert {"/memories/**", "/skills/**", "/builtin-skills/**", "/**"}.issubset(denied_paths)


def test_agent_models_fallbacks_and_subagents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = resolve_paths(base_dir=tmp_path / "home")
    paths.ensure_dirs()
    ws = tmp_path / "ws"
    ws.mkdir()

    init_calls: list[tuple[str, dict[str, Any]]] = []
    fake_models: dict[str, ScriptedFakeChatModel] = {
        "openai:primary-fake": ScriptedFakeChatModel(model_name="primary-fake"),
        "openai:fallback-fake": ScriptedFakeChatModel(
            model_name="fallback-fake",
            responses=[AIMessage(content="Fallback answered.")],
        ),
    }

    def _fake_init_chat_model(model_name: str, **kwargs: Any) -> ScriptedFakeChatModel:
        init_calls.append((model_name, kwargs))
        return fake_models[model_name]

    monkeypatch.setenv("FAKE_API_KEY", "secret-val")
    monkeypatch.setattr("deepagents_hermes.agent.models.init_chat_model", _fake_init_chat_model)

    m_cfg = ModelConfig(
        primary="openai:primary-fake",
        fallbacks=["openai:fallback-fake"],
        base_url="https://api.example.invalid/v1",
        api_key_env="FAKE_API_KEY",
        temperature=0.1,
        max_tokens=512,
        reasoning_effort="low",
    )
    chained = create_chat_model(m_cfg)
    assert len(init_calls) == 2
    assert init_calls[0][0] == "openai:primary-fake"
    assert init_calls[0][1]["base_url"] == "https://api.example.invalid/v1"
    assert init_calls[0][1]["api_key"] == "secret-val"
    assert init_calls[0][1]["temperature"] == 0.1
    assert init_calls[0][1]["max_tokens"] == 512
    assert init_calls[0][1]["reasoning_effort"] == "low"
    assert hasattr(chained, "fallbacks")

    # model_override replaces primary while omitting fallbacks when none configured
    single = ModelFactory(ModelConfig(primary="openai:primary-fake")).create(
        model_override="openai:fallback-fake"
    )
    assert single is fake_models["openai:fallback-fake"]

    # Verify build_hermes_agent unwraps RunnableWithFallbacks cleanly via ModelFallbackMiddleware
    class _FailingPrimary(ScriptedFakeChatModel):
        def _next_message(self, messages: list[Any]) -> AIMessage:
            raise RuntimeError("upstream 503")

    failing_primary = _FailingPrimary(model_name="failing")
    fallback_ok = ScriptedFakeChatModel(
        model_name="backup",
        responses=[AIMessage(content="Recovered via fallback!")],
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")

        async def _run_fallback() -> dict[str, Any]:
            async with open_checkpointer(paths.checkpoints_db) as checkpointer:
                bundle = build_hermes_agent(
                    HermesConfig(),
                    paths,
                    workspace_dir=ws,
                    checkpointer=checkpointer,
                    model=failing_primary.with_fallbacks([fallback_ok]),  # type: ignore[arg-type]
                )
                try:
                    return await bundle.graph.ainvoke(
                        {"messages": [HumanMessage(content="Ping")]},
                        config={"configurable": {"thread_id": "fb-1"}},
                    )
                finally:
                    bundle.session_archive.close()

        fb_res = asyncio.run(_run_fallback())
        assert not caught, f"Unexpected warnings: {[str(w.message) for w in caught]}"
    assert fb_res["messages"][-1].content == "Recovered via fallback!"

    # Verify build_default_subagents isolated & fork modes
    cfg_web = HermesConfig()
    cfg_web.toolsets.enabled = ["core", "learning", "web"]
    store = CuratedMemoryStore(paths.memories_dir)
    sm = SkillManager(paths.skills_dir)
    archive = SessionArchive(paths.archive_db)
    try:
        ctx = ToolContext(
            config=cfg_web, memory_store=store, skill_manager=sm, session_archive=archive
        )
        default_subs = build_default_subagents(ctx, model=fallback_ok, enable_fork_worker=False)
        assert [s["name"] for s in default_subs] == ["researcher"]
        assert default_subs[0]["mode"] == "isolated"
        assert {t.name for t in default_subs[0]["tools"]} == {"session_search", "web_fetch"}  # type: ignore[union-attr]

        with_fork = build_default_subagents(ctx, model=fallback_ok, enable_fork_worker=True)
        assert [s["name"] for s in with_fork] == ["researcher", "worker"]
        assert with_fork[1]["mode"] == "fork"
        assert "skills" not in with_fork[1]
    finally:
        archive.close()

    # Verify disabled_skills and extra_dirs wiring in build_hermes_agent
    extra_dir = tmp_path / "extra-skills"
    (extra_dir / "custom-extra").mkdir(parents=True)
    (extra_dir / "custom-extra" / "SKILL.md").write_text(
        "---\nname: custom-extra\ndescription: Extra skill\n---\n\nExtra body\n",
        encoding="utf-8",
    )
    skills_cfg = HermesConfig(
        skills=SkillsConfig(extra_dirs=[str(extra_dir)], disabled=["skill-creator"])
    )
    skills_llm = ScriptedFakeChatModel(responses=[AIMessage(content="Checked skills.")])

    async def _run_skills_cfg() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            bundle = build_hermes_agent(
                skills_cfg,
                paths,
                workspace_dir=ws,
                checkpointer=checkpointer,
                model=skills_llm,
            )
            try:
                await bundle.graph.ainvoke(
                    {"messages": [HumanMessage(content="Check skills")]},
                    config={"configurable": {"thread_id": "sk-cfg"}},
                )
            finally:
                bundle.session_archive.close()

    asyncio.run(_run_skills_cfg())
    sys_text = str(skills_llm.recorded_calls[0][0].content)
    assert "custom-extra" in sys_text
    assert "skill-creator" not in sys_text
