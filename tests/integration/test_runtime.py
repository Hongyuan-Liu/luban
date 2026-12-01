"""Integration tests for `AgentSessionRuntime`, events, slash commands, HITL, undo & compress."""

from __future__ import annotations

import asyncio
import warnings
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import tool

from luban.config import LoopConfig, LubanConfig, SecurityConfig, load_config, resolve_paths
from luban.runtime import (
    AgentSessionRuntime,
    ApprovalDecision,
    ApprovalRequired,
    RuntimeEvent,
    SlashCommandResult,
    StatusNotice,
    TextDelta,
    ToolCallResult,
    ToolCallStart,
    TurnCompleted,
    TurnError,
)
from luban.storage import SessionArchive, open_checkpointer
from tests.conftest import ScriptedFakeChatModel


class StreamingFakeChatModel(ScriptedFakeChatModel):
    """Streaming fake chat model emitting token chunks for `TextDelta` assertions."""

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
            for part in (text[:mid], text[mid:]):
                if part:
                    yield ChatGenerationChunk(message=AIMessageChunk(content=part))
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


def test_runtime_slash_commands_undo_retry_and_empty_undo(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)
    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Reply one"),
            AIMessage(content="Reply two"),
            AIMessage(content="Retried two"),
            AIMessage(content="Reply only"),
            AIMessage(content="Retried only"),
        ]
    )

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(),
                paths,
                ws,
                checkpointer,
                model_override=llm,
            )
            try:
                assert "没有可回退" in await runtime.undo_last_turn("empty-thread")
                empty_retry = await runtime.handle_slash_command("empty-thread", "/retry")
                assert empty_retry.handled and empty_retry.forwarded_prompt is None

                await runtime.run_turn("t1", "first")
                await runtime.run_turn("t1", "second")

                undo_msg = await runtime.undo_last_turn("t1")
                assert "已回退" in undo_msg
                st_after_undo = await runtime.bundle.graph.aget_state(
                    {"configurable": {"thread_id": "t1"}}
                )
                assert [m.content for m in st_after_undo.values["messages"]] == [
                    "first",
                    "Reply one",
                ]

                retry_res = await runtime.handle_slash_command("t1", "/retry")
                assert isinstance(retry_res, SlashCommandResult)
                assert retry_res.handled and retry_res.forwarded_prompt == "second"
                await runtime.run_turn("t1", retry_res.forwarded_prompt or "")

                # Direct /retry without prior /undo should undo the latest turn and return its prompt.
                direct_retry = await runtime.handle_slash_command("t1", "/retry")
                assert direct_retry.handled and direct_retry.forwarded_prompt == "second"

                # Single-turn thread undo -> empty messages -> subsequent undo returns nothing to undo.
                await runtime.run_turn("single", "only-turn")
                single_undo = await runtime.undo_last_turn("single")
                assert "已回退" in single_undo
                st_single = await runtime.bundle.graph.aget_state(
                    {"configurable": {"thread_id": "single"}}
                )
                assert st_single.values.get("messages", []) == []
                assert "没有可回退" in await runtime.undo_last_turn("single")
                single_retry = await runtime.handle_slash_command("single", "/retry")
                assert single_retry.handled and single_retry.forwarded_prompt == "only-turn"
                await runtime.run_turn("single", single_retry.forwarded_prompt or "")
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_manual_compress_updates_summarization_event_and_splits_archive(
    tmp_path: Path,
) -> None:
    paths, ws = _make_env(tmp_path)
    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Answer one"),
            AIMessage(content="Answer two"),
            AIMessage(content="User discussed turns one and two."),
            AIMessage(content="Answer three"),
            AIMessage(content="Answer after undo"),
        ]
    )

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(),
                paths,
                ws,
                checkpointer,
                model_override=llm,
            )
            try:
                assert "没有可压缩" in await runtime.compress_thread("empty")

                await runtime.run_turn("t1", "turn one")
                await runtime.run_turn("t1", "turn two")
                msg = await runtime.compress_thread("t1")
                assert "已压缩" in msg

                state = await runtime.bundle.graph.aget_state({"configurable": {"thread_id": "t1"}})
                event = state.values.get("_summarization_event")
                assert event is not None
                assert "[CONTEXT SUMMARY]:" in str(event["summary_message"].content)

                sessions = runtime.session_archive.browse_sessions(limit=10)
                assert any(s.end_reason == "compression" for s in sessions)
                assert any(s.parent_session_id is not None for s in sessions)

                # Turn 3 sees the compressed summary instead of old raw turns.
                await runtime.run_turn("t1", "turn three")
                turn3_msgs = [str(m.content) for m in llm.recorded_calls[-1][1:]]
                assert any("[CONTEXT SUMMARY]:" in text for text in turn3_msgs)
                assert not any(text == "turn one" for text in turn3_msgs)

                # Undo turn 3 preserves _summarization_event across the turn boundary.
                assert "已回退" in await runtime.undo_last_turn("t1")
                st_post_undo3 = await runtime.bundle.graph.aget_state(
                    {"configurable": {"thread_id": "t1"}}
                )
                assert st_post_undo3.values.get("_summarization_event") is not None

                # Second undo crosses the /compress boundary back to turn 1 and clears _summarization_event.
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    assert "已回退" in await runtime.undo_last_turn("t1")
                    st_post_undo2 = await runtime.bundle.graph.aget_state(
                        {"configurable": {"thread_id": "t1"}}
                    )
                    assert st_post_undo2.values.get("_summarization_event") is None
                    res = await runtime.run_turn("t1", "replacement turn")
                    assert res.final_text == "Answer after undo"
                    assert not caught, f"Unexpected warnings: {[str(w.message) for w in caught]}"
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_hitl_approval_handler_session_allowlist_resume(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)
    keep_dir = ws / "keepme"
    keep_dir.mkdir()
    (keep_dir / "file.txt").write_text("safe", encoding="utf-8")

    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c1", "name": "execute", "args": {"command": "rm -rf nope-one"}}
                ],
            ),
            AIMessage(content="First danger completed."),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c2", "name": "execute", "args": {"command": "rm -rf nope-one"}}
                ],
            ),
            AIMessage(content="Second danger auto-allowed."),
            AIMessage(
                content="",
                tool_calls=[{"id": "c3", "name": "execute", "args": {"command": "rm -rf keepme"}}],
            ),
            AIMessage(content="Edited command ran."),
            AIMessage(
                content="",
                tool_calls=[{"id": "c4", "name": "execute", "args": {"command": "rm -rf keepme"}}],
            ),
            AIMessage(content="Rejected without handler."),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "c5", "name": "execute", "args": {"command": "rm -rf perm-target"}}
                ],
            ),
            AIMessage(content="Permanently approved."),
        ]
    )

    calls: list[ApprovalRequired] = []
    events: list[RuntimeEvent] = []

    async def session_handler(req: ApprovalRequired) -> ApprovalDecision:
        calls.append(req)
        return ApprovalDecision(decision="approve_session")

    async def edit_handler(req: ApprovalRequired) -> ApprovalDecision:
        del req
        return ApprovalDecision(decision="edit", edited_command="echo edited-safe")

    async def perm_handler(req: ApprovalRequired) -> ApprovalDecision:
        del req
        return ApprovalDecision(decision="approve_permanent")

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(security=SecurityConfig(approval_mode="prompt")),
                paths,
                ws,
                checkpointer,
                model_override=llm,
            )
            try:
                res1 = await runtime.run_turn(
                    "t1",
                    "run danger 1",
                    on_event=events.append,
                    approval_handler=session_handler,
                )
                res2 = await runtime.run_turn(
                    "t1",
                    "run danger 2",
                    approval_handler=session_handler,
                )
                assert len(calls) == 1
                assert res1.final_text == "First danger completed."
                assert res2.final_text == "Second danger auto-allowed."
                assert any(isinstance(e, ApprovalRequired) for e in events)
                assert any(isinstance(e, ToolCallStart) and e.name == "execute" for e in events)
                assert any(isinstance(e, ToolCallResult) and e.name == "execute" for e in events)
                assert any(isinstance(e, TurnCompleted) for e in events)

                # Edit decision replaces dangerous command with safe command; keepme remains intact.
                edit_res = await runtime.run_turn(
                    "t-edit", "run edited", approval_handler=edit_handler
                )
                assert edit_res.final_text == "Edited command ran."
                assert keep_dir.exists()

                # None approval_handler defaults to reject cleanly.
                no_handler_res = await runtime.run_turn("t-none", "run without handler")
                assert no_handler_res.final_text == "Rejected without handler."
                assert keep_dir.exists()

                # approve_permanent persists pattern to config.yaml.
                perm_res = await runtime.run_turn(
                    "t-perm", "run perm", approval_handler=perm_handler
                )
                assert perm_res.final_text == "Permanently approved."
                persisted = load_config(paths)
                assert "rm -rf perm-target" in persisted.security.allowed_command_patterns
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_skill_slash_command_pins_and_runs(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)
    llm = ScriptedFakeChatModel(responses=[AIMessage(content="Pinned skill applied.")])

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(),
                paths,
                ws,
                checkpointer,
                model_override=llm,
            )
            try:
                res = await runtime.handle_slash_command(
                    "t1", "/skill-creator help me make a skill"
                )
                assert res.handled
                assert res.pinned_skills == ["skill-creator"]
                assert res.forwarded_prompt == "help me make a skill"

                turn_res = await runtime.run_turn(
                    "t1",
                    res.forwarded_prompt or "",
                    pinned_skills=res.pinned_skills,
                )
                assert turn_res.final_text == "Pinned skill applied."
                assert any("skill-creator" in str(m.content) for m in llm.recorded_calls[0][1:])

                skills_list = await runtime.handle_slash_command("t1", "/skills")
                assert skills_list.handled and "skill-creator" in skills_list.output

                path_input = await runtime.handle_slash_command("t1", "/etc/hosts")
                assert path_input.handled is False

                unknown = await runtime.handle_slash_command("t1", "/no-such-cmd")
                assert unknown.handled is True and "未知命令" in unknown.output
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_streaming_commands_model_read_only_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths, ws = _make_env(tmp_path)
    streaming_llm = StreamingFakeChatModel(
        responses=[
            AIMessage(
                content="Checking ",
                tool_calls=[
                    {
                        "id": "m1",
                        "name": "memory",
                        "args": {"action": "add", "target": "user", "content": "Inspect runtime"},
                    }
                ],
                usage_metadata={"input_tokens": 12, "output_tokens": 5, "total_tokens": 17},
            ),
            AIMessage(
                content="All ready!",
                usage_metadata={"input_tokens": 20, "output_tokens": 8, "total_tokens": 28},
            ),
            AIMessage(content="Fresh thread reply!"),
        ]
    )
    switched_llm = ScriptedFakeChatModel(
        model_name="switched-fake",
        responses=[AIMessage(content="Switched model reply.")],
    )
    monkeypatch.setattr(
        "luban.agent.models.init_chat_model",
        lambda spec, **kwargs: switched_llm,
    )

    events: list[RuntimeEvent] = []

    async def on_event_async(ev: RuntimeEvent) -> None:
        events.append(ev)

    async def _run() -> None:
        archive = SessionArchive(paths.archive_db)
        try:
            async with open_checkpointer(paths.checkpoints_db) as checkpointer:
                runtime = AgentSessionRuntime(
                    LubanConfig(),
                    paths,
                    ws,
                    checkpointer,
                    model_override=streaming_llm,
                    session_archive=archive,
                )
                turn1 = await runtime.run_turn("t1", "do todo", on_event=on_event_async)
                assert turn1.thread_id == "t1"
                assert turn1.final_text == "All ready!"
                deltas = [e.text for e in events if isinstance(e, TextDelta)]
                assert "".join(deltas) == "Checking All ready!"
                assert any(isinstance(e, ToolCallStart) and e.name == "memory" for e in events)
                assert any(isinstance(e, ToolCallResult) and e.name == "memory" for e in events)

                usage_res = await runtime.handle_slash_command("t1", "/usage")
                assert usage_res.handled and "32" in usage_res.output

                help_res = await runtime.handle_slash_command("t1", "/help")
                assert (
                    help_res.handled
                    and "/compress" in help_res.output
                    and "/undo" in help_res.output
                )

                new_res = await runtime.handle_slash_command("t1", "/new")
                assert new_res.handled and new_res.new_thread_id and new_res.new_thread_id != "t1"
                old_session = archive.get_active_session_for_thread("t1")
                assert old_session is None  # ended with user_reset

                await runtime.run_turn(new_res.new_thread_id, "fresh?")
                assert "Inspect runtime" in str(streaming_llm.recorded_calls[-1][0].content)

                model_res = await runtime.handle_slash_command("t1", "/model openai:gpt-4o-mini")
                assert model_res.handled and "gpt-4o-mini" in model_res.output
                switched_turn = await runtime.run_turn(new_res.new_thread_id, "ping switched")
                assert switched_turn.final_text == "Switched model reply."

                # Pre-flight ruling: read_only_backend=True forwarded to build_luban_agent
                ro_llm = ScriptedFakeChatModel(responses=[AIMessage(content="Read-only ok.")])
                ro_runtime = AgentSessionRuntime(
                    LubanConfig(),
                    paths,
                    ws,
                    checkpointer,
                    model_override=ro_llm,
                    session_archive=archive,
                    read_only_backend=True,
                )
                await ro_runtime.run_turn("ro-t1", "inspect")
                assert "execute" not in ro_llm.bound_tool_names
                ro_runtime.close()

                # Cancellation & TurnError emission
                started_event = asyncio.Event()

                class _SlowModel(ScriptedFakeChatModel):
                    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
                        started_event.set()
                        await asyncio.sleep(5)
                        return await super()._agenerate(*args, **kwargs)

                slow_llm = _SlowModel()
                cancel_runtime = AgentSessionRuntime(
                    LubanConfig(),
                    paths,
                    ws,
                    checkpointer,
                    model_override=slow_llm,
                    session_archive=archive,
                )
                cancel_events: list[RuntimeEvent] = []
                task = asyncio.create_task(
                    cancel_runtime.run_turn("cancel-t1", "slow", on_event=cancel_events.append)
                )
                await started_event.wait()
                stop_res = await cancel_runtime.handle_slash_command("cancel-t1", "/stop")
                assert stop_res.handled
                with pytest.raises(asyncio.CancelledError):
                    await task
                assert any(isinstance(e, StatusNotice) for e in cancel_events)

                class _BrokenModel(ScriptedFakeChatModel):
                    def _next_message(self, messages: list[Any]) -> AIMessage:
                        raise RuntimeError("boom")

                err_runtime = AgentSessionRuntime(
                    LubanConfig(),
                    paths,
                    ws,
                    checkpointer,
                    model_override=_BrokenModel(),
                    session_archive=archive,
                )
                err_events: list[RuntimeEvent] = []
                with pytest.raises(RuntimeError, match="boom"):
                    await err_runtime.run_turn("err-t1", "fail", on_event=err_events.append)
                assert any(isinstance(e, TurnError) and "boom" in e.error for e in err_events)

                # Caller-owned archive must remain open after runtime.close()
                runtime.close()
                assert archive.browse_sessions(limit=5)
        finally:
            archive.close()

    asyncio.run(_run())


def test_runtime_hitl_batched_mixed_approve_session_and_reject(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)
    (ws / "batch-a").mkdir()
    (ws / "batch-b").mkdir()
    (ws / "batch-b" / "keep.txt").write_text("safe", encoding="utf-8")

    llm = ScriptedFakeChatModel(
        responses=[
            # Distinct batched dangerous commands: #1 approve_session, #2 reject.
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "d1", "name": "execute", "args": {"command": "rm -rf batch-a"}},
                    {"id": "d2", "name": "execute", "args": {"command": "rm -rf batch-b"}},
                ],
            ),
            AIMessage(content="Distinct batch handled."),
            # Subsequent turn re-uses batch-a -> must auto-approve without re-interrupting.
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "d3", "name": "execute", "args": {"command": "rm -rf batch-a"}},
                ],
            ),
            AIMessage(content="Re-used batch-a auto-approved."),
            # Identical batched dangerous commands: #1 approve_session, #2 reject.
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "s1", "name": "execute", "args": {"command": "rm -rf batch-same"}},
                    {"id": "s2", "name": "execute", "args": {"command": "rm -rf batch-same"}},
                ],
            ),
            AIMessage(content="Identical batch handled."),
            # Subsequent turn re-uses batch-same -> must auto-approve without re-interrupting.
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "s3", "name": "execute", "args": {"command": "rm -rf batch-same"}},
                ],
            ),
            AIMessage(content="Re-used batch-same auto-approved."),
        ]
    )

    distinct_calls: list[ApprovalRequired] = []
    same_calls: list[ApprovalRequired] = []
    distinct_events: list[RuntimeEvent] = []
    same_events: list[RuntimeEvent] = []

    async def distinct_handler(req: ApprovalRequired) -> ApprovalDecision:
        distinct_calls.append(req)
        if req.action_index == 0:
            return ApprovalDecision(decision="approve_session")
        return ApprovalDecision(decision="reject", reason="Do not touch batch-b")

    async def same_handler(req: ApprovalRequired) -> ApprovalDecision:
        same_calls.append(req)
        if req.action_index == 0:
            return ApprovalDecision(decision="approve_session")
        return ApprovalDecision(decision="reject", reason="Reject second identical call")

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(security=SecurityConfig(approval_mode="prompt")),
                paths,
                ws,
                checkpointer,
                model_override=llm,
            )
            try:
                res_d1 = await runtime.run_turn(
                    "t-distinct",
                    "run distinct batch",
                    on_event=distinct_events.append,
                    approval_handler=distinct_handler,
                )
                assert res_d1.final_text == "Distinct batch handled."
                assert not (ws / "batch-a").exists()
                assert (ws / "batch-b").exists()
                d_results = {
                    e.call_id: e.content for e in distinct_events if isinstance(e, ToolCallResult)
                }
                assert "Command succeeded" in d_results["d1"]
                assert "Do not touch batch-b" in d_results["d2"]

                res_d2 = await runtime.run_turn(
                    "t-distinct",
                    "run batch-a again",
                    approval_handler=distinct_handler,
                )
                assert res_d2.final_text == "Re-used batch-a auto-approved."
                assert len(distinct_calls) == 2

                res_s1 = await runtime.run_turn(
                    "t-same",
                    "run identical batch",
                    on_event=same_events.append,
                    approval_handler=same_handler,
                )
                assert res_s1.final_text == "Identical batch handled."
                s_results = {
                    e.call_id: e.content for e in same_events if isinstance(e, ToolCallResult)
                }
                assert "Command succeeded" in s_results["s1"]
                assert "Reject second identical call" in s_results["s2"]

                res_s2 = await runtime.run_turn(
                    "t-same",
                    "run batch-same again",
                    approval_handler=same_handler,
                )
                assert res_s2.final_text == "Re-used batch-same auto-approved."
                assert len(same_calls) == 2
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_undo_recovers_from_hitl_interrupt_and_clears_next_tasks(
    tmp_path: Path,
) -> None:
    paths, ws = _make_env(tmp_path)
    keepdir = ws / "keepdir"
    keepdir.mkdir()
    (keepdir / "data.txt").write_text("important", encoding="utf-8")

    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Safe reply."),
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "e-int", "name": "execute", "args": {"command": "rm -rf keepdir"}}
                ],
            ),
            AIMessage(content="Follow-up reply."),
        ]
    )

    async def cancelling_handler(req: ApprovalRequired) -> ApprovalDecision:
        del req
        raise asyncio.CancelledError

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(security=SecurityConfig(approval_mode="prompt")),
                paths,
                ws,
                checkpointer,
                model_override=llm,
            )
            try:
                await runtime.run_turn("t-int", "safe turn")
                with pytest.raises(asyncio.CancelledError):
                    await runtime.run_turn(
                        "t-int",
                        "danger turn",
                        approval_handler=cancelling_handler,
                    )

                cfg = {"configurable": {"thread_id": "t-int"}}
                interrupted = await runtime.bundle.graph.aget_state(cfg)
                assert interrupted.next != ()
                assert len(interrupted.interrupts) == 1

                undo_msg = await runtime.undo_last_turn("t-int")
                assert "已回退" in undo_msg

                post_undo = await runtime.bundle.graph.aget_state(cfg)
                assert post_undo.next == ()
                assert post_undo.interrupts == ()
                assert [m.content for m in post_undo.values["messages"]] == [
                    "safe turn",
                    "Safe reply.",
                ]
                assert keepdir.exists()

                follow_up = await runtime.run_turn("t-int", "follow-up")
                assert follow_up.final_text == "Follow-up reply."
                assert keepdir.exists()
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_undo_skips_arbitrary_lc_source_and_compress_guards_interrupt_and_model_error(
    tmp_path: Path,
) -> None:
    paths, ws = _make_env(tmp_path)

    class _InterruptAndFailSummaryModel(ScriptedFakeChatModel):
        def _next_message(self, messages: list[Any]) -> AIMessage:
            last = messages[-1]
            if isinstance(last, HumanMessage) and "Conversation to compress:" in str(last.content):
                raise RuntimeError("summarizer unavailable")
            return super()._next_message(messages)

    llm = _InterruptAndFailSummaryModel(
        responses=[
            AIMessage(content="Reply one."),
            AIMessage(content="Reply two."),
            AIMessage(content="Retried real prompt."),
            AIMessage(
                content="",
                tool_calls=[{"id": "e1", "name": "execute", "args": {"command": "rm -rf keepme"}}],
            ),
        ]
    )

    async def cancelling_handler(req: ApprovalRequired) -> ApprovalDecision:
        del req
        raise asyncio.CancelledError

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(security=SecurityConfig(approval_mode="prompt")),
                paths,
                ws,
                checkpointer,
                model_override=llm,
            )
            try:
                # 1. /undo and /retry skip arbitrary synthetic HumanMessages (e.g. read_file_media)
                await runtime.run_turn("t-synth", "real turn 1")
                await runtime.run_turn("t-synth", "real turn 2")
                await runtime.bundle.graph.aupdate_state(
                    {"configurable": {"thread_id": "t-synth"}},
                    {
                        "messages": [
                            HumanMessage(
                                content="<image url='/tmp/x.png'/>",
                                additional_kwargs={"lc_source": "read_file_media"},
                            )
                        ]
                    },
                )
                undo_msg = await runtime.undo_last_turn("t-synth")
                assert "real turn 2" in undo_msg
                retry_res = await runtime.handle_slash_command("t-synth", "/retry")
                assert retry_res.forwarded_prompt == "real turn 2"
                await runtime.run_turn("t-synth", retry_res.forwarded_prompt or "")

                # 2. compress_thread falls back cleanly to _fallback_summary when model errors
                comp_msg = await runtime.compress_thread("t-synth")
                assert "已压缩" in comp_msg
                st_comp = await runtime.bundle.graph.aget_state(
                    {"configurable": {"thread_id": "t-synth"}}
                )
                ev = st_comp.values.get("_summarization_event")
                assert ev is not None
                assert "[CONTEXT SUMMARY]:" in str(ev["summary_message"].content)

                # 3. compress_thread refuses cleanly when a HITL approval interrupt is pending
                with pytest.raises(asyncio.CancelledError):
                    await runtime.run_turn(
                        "t-pending-int",
                        "trigger interrupt",
                        approval_handler=cancelling_handler,
                    )
                refusal = await runtime.compress_thread("t-pending-int")
                assert "暂无法压缩" in refusal
                assert "审批中断" in refusal
                st_int = await runtime.bundle.graph.aget_state(
                    {"configurable": {"thread_id": "t-pending-int"}}
                )
                assert st_int.values.get("_summarization_event") is None
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_slash_resume_lists_and_switches_thread(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)
    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Alpha reply"),
            AIMessage(content="Beta reply"),
            AIMessage(content="Alpha continued"),
        ]
    )

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(),
                paths,
                ws,
                checkpointer,
                model_override=llm,
            )
            try:
                # 1. Empty archive
                empty = await runtime.handle_slash_command("thread-fresh", "/resume")
                assert empty.handled and "暂无可恢复" in empty.output
                assert empty.new_thread_id is None

                # 2. Populate two threads
                await runtime.run_turn("thread-alpha", "remember alpha secret")
                await runtime.run_turn("thread-beta", "hello beta")

                listing = await runtime.handle_slash_command("thread-beta", "/resume")
                assert listing.handled and listing.new_thread_id is None
                assert "thread-alpha" in listing.output
                assert "thread-beta (当前)" in listing.output

                # 3. /resume last switches to the latest non-current thread
                res_last = await runtime.handle_slash_command("thread-beta", "/resume last")
                assert res_last.handled and res_last.new_thread_id == "thread-alpha"

                # 4. /resume 1 selects the first listed thread
                res_idx = await runtime.handle_slash_command("thread-fresh", "/resume 1")
                assert res_idx.handled and res_idx.new_thread_id in {"thread-alpha", "thread-beta"}

                # 5. /resume <prefix> matches thread_id prefix and restores checkpoint history
                res_prefix = await runtime.handle_slash_command("thread-beta", "/resume thread-a")
                assert res_prefix.handled and res_prefix.new_thread_id == "thread-alpha"
                cont = await runtime.run_turn(res_prefix.new_thread_id, "what did we discuss?")
                assert cont.final_text == "Alpha continued"
                last_call_texts = [str(m.content) for m in llm.recorded_calls[-1]]
                assert any("remember alpha secret" in t for t in last_call_texts)

                # 6. Invalid index & unknown target
                bad_idx = await runtime.handle_slash_command("thread-beta", "/resume 99")
                assert (
                    bad_idx.handled
                    and bad_idx.new_thread_id is None
                    and "无效序号" in bad_idx.output
                )
                missing = await runtime.handle_slash_command("thread-beta", "/resume nope-xyz")
                assert (
                    missing.handled
                    and missing.new_thread_id is None
                    and "未找到匹配" in missing.output
                )
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_circuit_breaker_repairs_state_and_records_run(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)

    @tool
    def flaky_tool(arg: str) -> str:
        """Always fail with an error prefix to trigger the circuit breaker."""
        return f"Error: synthetic failure for {arg}"

    llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[{"id": "fc1", "name": "flaky_tool", "args": {"arg": "try1"}}],
                usage_metadata={"input_tokens": 10, "output_tokens": 4, "total_tokens": 14},
            ),
            AIMessage(
                content="",
                tool_calls=[{"id": "fc2", "name": "flaky_tool", "args": {"arg": "try2"}}],
                usage_metadata={"input_tokens": 15, "output_tokens": 6, "total_tokens": 21},
            ),
            AIMessage(
                content="Recovered cleanly on next turn.",
                usage_metadata={"input_tokens": 30, "output_tokens": 9, "total_tokens": 39},
            ),
        ]
    )

    events: list[RuntimeEvent] = []

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(loop=LoopConfig(max_consecutive_tool_failures=2)),
                paths,
                ws,
                checkpointer,
                model_override=llm,
                extra_tools=[flaky_tool],
            )
            try:
                res1 = await runtime.run_turn("t-cb", "run flaky", on_event=events.append)
                assert res1.stop_reason == "circuit_breaker"
                assert res1.run_id
                assert res1.tool_calls == 2
                assert "flaky_tool" in res1.final_text
                assert any(isinstance(e, StatusNotice) for e in events)
                assert any(
                    isinstance(e, TurnCompleted) and e.stop_reason == "circuit_breaker"
                    for e in events
                )

                runs_after_1 = runtime.session_archive.list_runs(thread_id="t-cb")
                assert len(runs_after_1) == 1
                assert runs_after_1[0].stop_reason == "circuit_breaker"
                assert runs_after_1[0].run_id == res1.run_id
                assert runs_after_1[0].tool_calls == 2
                assert runs_after_1[0].input_tokens == 25
                assert runs_after_1[0].output_tokens == 10

                # Checkpointer state must have no dangling tool_calls and no pending next tasks.
                st = await runtime.bundle.graph.aget_state({"configurable": {"thread_id": "t-cb"}})
                assert st.next == ()
                msgs = list(st.values.get("messages") or [])
                responded_ids = {
                    m.tool_call_id for m in msgs if isinstance(m, ToolMessage) and m.tool_call_id
                }
                for m in msgs:
                    if isinstance(m, AIMessage) and m.tool_calls:
                        for tc in m.tool_calls:
                            assert tc["id"] in responded_ids
                assert isinstance(msgs[-1], AIMessage)
                assert "flaky_tool" in str(msgs[-1].content)

                # Escalation message must also be archived to SessionArchive.
                transcript = runtime.session_archive.get_thread_transcript("t-cb")
                assert transcript is not None
                _, archived_msgs = transcript
                assert any(
                    m.role == "assistant" and "flaky_tool" in m.content for m in archived_msgs
                )

                # Subsequent turn on the same thread must succeed cleanly.
                res2 = await runtime.run_turn("t-cb", "continue after breaker")
                assert res2.stop_reason == "completed"
                assert res2.final_text == "Recovered cleanly on next turn."
                runs_after_2 = runtime.session_archive.list_runs(thread_id="t-cb")
                assert len(runs_after_2) == 2
                assert runs_after_2[0].stop_reason == "completed"
                assert runs_after_2[0].input_tokens == 30
                assert runs_after_2[0].output_tokens == 9
            finally:
                runtime.close()

    asyncio.run(_run())


def test_runtime_max_iterations_and_timeout_stop_reasons(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)

    @tool
    def ping_tool(n: int) -> str:
        """Return a simple pong response."""
        return f"pong-{n}"

    # 1. GraphRecursionError -> stop_reason == "max_iterations"
    looping_llm = ScriptedFakeChatModel(
        responses=[
            *(
                AIMessage(
                    content="",
                    tool_calls=[{"id": f"p{i}", "name": "ping_tool", "args": {"n": i}}],
                )
                for i in range(1, 20)
            ),
            AIMessage(content="Resumed after recursion limit."),
        ]
    )

    # 2. TimeoutError -> stop_reason == "timeout"
    slow_call_count = 0

    class _SlowOnceModel(ScriptedFakeChatModel):
        async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
            nonlocal slow_call_count
            slow_call_count += 1
            if slow_call_count == 1:
                await asyncio.sleep(1.5)
            return await super()._agenerate(*args, **kwargs)

    slow_llm = _SlowOnceModel(
        responses=[
            AIMessage(content="Resumed after timeout."),
        ]
    )

    # 3. HITL approval wait time must NOT count against max_turn_seconds.
    hitl_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "h1", "name": "execute", "args": {"command": "rm -rf nope-hitl"}}
                ],
            ),
            AIMessage(content="Completed after slow human approval."),
        ]
    )

    async def _slow_approval_handler(req: ApprovalRequired) -> ApprovalDecision:
        del req
        await asyncio.sleep(1.2)
        return ApprovalDecision(decision="reject", reason="no")

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            # --- max_iterations ---
            iter_events: list[RuntimeEvent] = []
            iter_runtime = AgentSessionRuntime(
                LubanConfig(loop=LoopConfig(max_iterations=6, max_consecutive_tool_failures=10)),
                paths,
                ws,
                checkpointer,
                model_override=looping_llm,
                extra_tools=[ping_tool],
            )
            try:
                iter_res = await iter_runtime.run_turn(
                    "t-iter", "loop forever", on_event=iter_events.append
                )
                assert iter_res.stop_reason == "max_iterations"
                assert any(isinstance(e, StatusNotice) for e in iter_events)
                iter_runs = iter_runtime.session_archive.list_runs(thread_id="t-iter")
                assert len(iter_runs) == 1
                assert iter_runs[0].stop_reason == "max_iterations"

                # Thread stays resumable after max_iterations repair.
                looping_llm.responses = [AIMessage(content="Resumed after recursion limit.")]
                looping_llm._cursor[0] = 0
                iter_follow = await iter_runtime.run_turn("t-iter", "are you ok?")
                assert iter_follow.stop_reason == "completed"
                assert iter_follow.final_text == "Resumed after recursion limit."
            finally:
                iter_runtime.close()

            # --- timeout ---
            timeout_events: list[RuntimeEvent] = []
            timeout_runtime = AgentSessionRuntime(
                LubanConfig(loop=LoopConfig(max_turn_seconds=1)),
                paths,
                ws,
                checkpointer,
                model_override=slow_llm,
            )
            try:
                to_res = await timeout_runtime.run_turn(
                    "t-timeout", "take too long", on_event=timeout_events.append
                )
                assert to_res.stop_reason == "timeout"
                assert any(isinstance(e, StatusNotice) for e in timeout_events)
                to_runs = timeout_runtime.session_archive.list_runs(thread_id="t-timeout")
                assert len(to_runs) == 1
                assert to_runs[0].stop_reason == "timeout"

                # Thread stays resumable after timeout repair.
                to_follow = await timeout_runtime.run_turn("t-timeout", "try again")
                assert to_follow.stop_reason == "completed"
                assert to_follow.final_text == "Resumed after timeout."
            finally:
                timeout_runtime.close()

            # --- HITL wait does not eat max_turn_seconds ---
            hitl_runtime = AgentSessionRuntime(
                LubanConfig(
                    security=SecurityConfig(approval_mode="prompt"),
                    loop=LoopConfig(max_turn_seconds=1),
                ),
                paths,
                ws,
                checkpointer,
                model_override=hitl_llm,
            )
            try:
                hitl_res = await hitl_runtime.run_turn(
                    "t-hitl-budget",
                    "run danger",
                    approval_handler=_slow_approval_handler,
                )
                assert hitl_res.stop_reason == "completed"
                assert hitl_res.final_text == "Completed after slow human approval."
            finally:
                hitl_runtime.close()

    asyncio.run(_run())


def test_runtime_exact_max_iterations_step1_archive_and_inner_timeout(tmp_path: Path) -> None:
    paths, ws = _make_env(tmp_path)

    @tool
    def ping_once(n: int) -> str:
        """Return a simple pong response."""
        return f"pong-{n}"

    # 1. max_iterations=1 allows 1 model call cleanly, and stops before model call 2.
    one_shot_llm = ScriptedFakeChatModel(
        responses=[
            AIMessage(content="Single model call completed."),
            AIMessage(
                content="",
                tool_calls=[{"id": "p1", "name": "ping_once", "args": {"n": 1}}],
            ),
            AIMessage(content="Should not run on iteration 2."),
        ]
    )

    # 2. Step-1 timeout must archive BOTH user prompt and assistant escalation in order.
    class _Step1SlowModel(ScriptedFakeChatModel):
        async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
            await asyncio.sleep(1.5)
            return await super()._agenerate(*args, **kwargs)

    slow_llm = _Step1SlowModel(responses=[AIMessage(content="never reached")])

    # 3. Inner non-budget TimeoutError must NOT be misclassified as turn-budget timeout.
    class _InnerTimeoutModel(ScriptedFakeChatModel):
        async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
            raise TimeoutError("upstream provider socket timeout")

    inner_to_llm = _InnerTimeoutModel(responses=[AIMessage(content="never reached")])

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            # --- max_iterations=1 ---
            rt1 = AgentSessionRuntime(
                LubanConfig(loop=LoopConfig(max_iterations=1)),
                paths,
                ws,
                checkpointer,
                model_override=one_shot_llm,
                extra_tools=[ping_once],
            )
            try:
                ok_res = await rt1.run_turn("t-iter-1-ok", "just answer directly")
                assert ok_res.stop_reason == "completed"
                assert ok_res.final_text == "Single model call completed."

                stop_res = await rt1.run_turn("t-iter-1-stop", "call tool then continue")
                assert stop_res.stop_reason == "max_iterations"
                assert stop_res.tool_calls == 1
            finally:
                rt1.close()

            # --- step-1 timeout archive ordering ---
            rt2 = AgentSessionRuntime(
                LubanConfig(loop=LoopConfig(max_turn_seconds=1)),
                paths,
                ws,
                checkpointer,
                model_override=slow_llm,
            )
            try:
                to_res = await rt2.run_turn("t-step1-to", "my first step-1 prompt")
                assert to_res.stop_reason == "timeout"
                transcript = rt2.session_archive.get_thread_transcript("t-step1-to")
                assert transcript is not None
                _, archived_msgs = transcript
                assert len(archived_msgs) == 2
                assert archived_msgs[0].role == "user"
                assert archived_msgs[0].content == "my first step-1 prompt"
                assert archived_msgs[1].role == "assistant"
                assert "time budget" in archived_msgs[1].content
            finally:
                rt2.close()

            # --- non-budget inner TimeoutError ---
            rt3 = AgentSessionRuntime(
                LubanConfig(loop=LoopConfig(max_turn_seconds=30)),
                paths,
                ws,
                checkpointer,
                model_override=inner_to_llm,
            )
            try:
                events: list[RuntimeEvent] = []
                with pytest.raises(TimeoutError, match="upstream provider socket timeout"):
                    await rt3.run_turn("t-inner-to", "call upstream", on_event=events.append)
                assert any(
                    isinstance(e, TurnError) and "upstream provider socket timeout" in e.error
                    for e in events
                )
                runs = rt3.session_archive.list_runs(thread_id="t-inner-to")
                assert len(runs) == 1
                assert runs[0].stop_reason == "error"
            finally:
                rt3.close()

    asyncio.run(_run())


def test_runtime_starts_without_api_key_and_recovers_after_env_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from luban.agent.models import ModelNotConfiguredError

    paths, ws = _make_env(tmp_path)
    ws2 = tmp_path / "ws2"
    ws2.mkdir()
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_ADMIN_KEY", raising=False)

    async def _run() -> None:
        async with open_checkpointer(paths.checkpoints_db) as checkpointer:
            runtime = AgentSessionRuntime(
                LubanConfig(),
                paths,
                ws,
                checkpointer,
            )
            try:
                assert runtime.is_model_configured is False
                assert runtime.unconfigured_reason is not None
                assert "OPENAI_API_KEY" in runtime.unconfigured_reason

                # Switching approval mode and workspace must not fail when unconfigured.
                assert runtime.set_approval_mode("auto_allow") == "auto_allow"
                assert runtime.set_workspace(ws2) == ws2.resolve()
                assert runtime.is_model_configured is False

                # Running a turn raises a clear, user-friendly ModelNotConfiguredError.
                with pytest.raises(ModelNotConfiguredError, match="尚未配置模型"):
                    await runtime.run_turn("t-unconf", "hello")

                # Writing a key to .env allows lazy recovery on next turn without restart.
                paths.env_file.write_text("OPENAI_API_KEY=sk-test-lazy-123\n", encoding="utf-8")
                try:
                    runtime._ensure_model_configured()
                    assert runtime.is_model_configured is True
                finally:
                    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
            finally:
                runtime.close()

            # When default OPENAI_API_KEY is missing but a ready custom provider exists in
            # providers.json + .env, startup must auto-adopt it immediately.
            from luban.config import ProviderStore

            store = ProviderStore(paths.home / "providers.json")
            entry = store.create_provider(
                name="token-plan",
                protocol="openai",
                base_url="https://example.invalid/v1",
                models=["qwen3.7-max", "deepseek-v4-pro"],
            )
            paths.env_file.write_text(
                f"{entry.api_key_env}=sk-token-plan-456\n",
                encoding="utf-8",
            )
            rt_adopted = AgentSessionRuntime(LubanConfig(), paths, ws, checkpointer)
            try:
                assert rt_adopted.is_model_configured is True
                assert rt_adopted.current_model_name() == "openai:qwen3.7-max"
                assert rt_adopted.config.model.api_key_env == entry.api_key_env
            finally:
                rt_adopted.close()
                monkeypatch.delenv(entry.api_key_env, raising=False)

    asyncio.run(_run())
