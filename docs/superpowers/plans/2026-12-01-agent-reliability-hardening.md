# Agent Reliability Hardening Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Align Luban's core agent runtime with `docs/GEMINI_zh.md` by adding bounded loop budgets & consecutive-tool-failure circuit breaking, an isolated read-only `reviewer` subagent with `/review`, and per-turn SQLite `runs` observability surfaced in Web UI.

**Architecture:** Deterministic runtime guards (`LoopConfig` + `LoopGuardMiddleware` + `run_turn` timeout/recursion/state-repair) wrap the LangGraph agent loop without adding LLM calls or mutating frozen Prompt Cache prefixes. An isolated read-only `reviewer` subagent (read-only FS + restricted `git_inspect` tool) enforces separation between generation and review via `/review [focus]`. A new `runs` table in `archive.sqlite` records `run_id`, `latency_ms`, `stop_reason`, and per-turn token/tool counts, streamed via `TurnCompleted` / SSE `done` and queryable at `GET /v1/threads/{thread_id}/runs`.

**Tech Stack:** Python 3.11+, Pydantic v2, LangGraph / DeepAgents `AgentMiddleware`, SQLite3, FastAPI, Vanilla JS (Zero-Build SPA), pytest, ruff.

**Spec:** `docs/superpowers/specs/2026-12-01-agent-reliability-hardening-design.md`

## Global Constraints

- Zero extra LLM calls in normal turns; never mutate `SystemMessage` (Prompt Cache must stay byte-identical across turns).
- `reviewer` subagent MUST be `mode="isolated"` and strictly read-only (no write tools, no arbitrary shell `execute`).
- Every guard abort (`max_iterations`, `timeout`, `circuit_breaker`) MUST repair any dangling `AIMessage.tool_calls` in LangGraph checkpointer and archive the escalation `AIMessage` so the next turn on the same `thread_id` succeeds without HTTP 400.
- Secrets MUST be redacted via `redact_secrets` before writing `error_message` to `runs`.
- All new config fields MUST have backward-compatible defaults in `HermesConfig` and be exposed in `GET/PUT /v1/config` + Web「⚙ 设置 → 运行与安全」.
- All Python files pass `.venv/bin/ruff check luban tests` and `.venv/bin/ruff format --check luban tests`; all JS files pass `node --check`.

## Review Focus

1. **Dangling `tool_calls` on guard abort:** Aborting mid-tool-call via timeout, recursion limit, or circuit breaker leaves unclosed `tool_calls` in checkpointer → must append synthetic `ToolMessage`s + escalation `AIMessage` so the next turn does not fail with HTTP 400. (Pinned in Task 3)
2. **Subagent circuit breaker isolation:** A writable subagent (`general-purpose` / `worker`) tripping `LoopGuardMiddleware` must return a structured error string to the parent agent rather than aborting the entire parent turn. (Pinned in Task 1 & Task 4)
3. **Non-git workspace `/review`:** Running `git_inspect` in a directory that is not a git repository must return a clear structured message without crashing or hanging. (Pinned in Task 4)
4. **`/review` when `subagents_enabled=False`:** Must return a helpful notice instructing the user to enable subagents in settings rather than forwarding a broken delegation prompt. (Pinned in Task 4)
5. **Sensitive tokens in `runs.error_message`:** Any exception containing `sk-...` or secret tokens must be redacted before persisting to `archive.sqlite`. (Pinned in Task 2)

---

### Task 1: `LoopConfig` & `LoopGuardMiddleware`

**Files:**
- Modify: `luban/config/schema.py:80-91`
- Modify: `luban/config/__init__.py`
- Create: `luban/middleware/loop_guard.py`
- Modify: `luban/middleware/__init__.py`
- Test: `tests/unit/test_middleware.py`

**Interfaces:**
- Produces:
  - `LoopConfig(max_iterations: int = 30, max_turn_seconds: int = 300, max_consecutive_tool_failures: int = 3)` in `luban.config.schema` & `luban.config`
  - `HermesConfig.loop: LoopConfig`
  - `LoopCircuitBreakerError(RuntimeError)` with attributes `tool_name: str`, `failure_count: int`, `last_error: str` in `luban.middleware.loop_guard`
  - `LoopGuardState(AgentState)` and `LoopGuardMiddleware(max_consecutive_failures: int = 3, raise_on_trip: bool = True)` in `luban.middleware.loop_guard` & `luban.middleware`

- [ ] **Step 1: Write failing unit tests in `tests/unit/test_middleware.py`**

```python
def test_loop_guard_config_defaults_and_circuit_breaker() -> None:
    from luban.config import HermesConfig, LoopConfig
    from luban.middleware import LoopCircuitBreakerError, LoopGuardMiddleware

    cfg = HermesConfig()
    assert isinstance(cfg.loop, LoopConfig)
    assert cfg.loop.max_iterations == 30
    assert cfg.loop.max_turn_seconds == 300
    assert cfg.loop.max_consecutive_tool_failures == 3

    mw = LoopGuardMiddleware(max_consecutive_failures=2, raise_on_trip=True)
    req = _make_tool_call_request("execute", {"command": "false"}, call_id="c1")
    err_msg = ToolMessage(content="Error: exit code 1", tool_call_id="c1", status="error")

    # Failure 1 passes through
    res1 = mw.wrap_tool_call(req, lambda _r: err_msg)
    assert res1 is err_msg

    # Failure 2 on same tool trips circuit breaker
    with pytest.raises(LoopCircuitBreakerError) as exc_info:
        mw.wrap_tool_call(req, lambda _r: err_msg)
    assert exc_info.value.tool_name == "execute"
    assert exc_info.value.failure_count == 2

    # Subagent mode (raise_on_trip=False) returns structured ToolMessage instead of raising
    sub_mw = LoopGuardMiddleware(max_consecutive_failures=2, raise_on_trip=False)
    sub_mw.wrap_tool_call(req, lambda _r: err_msg)
    tripped_msg = sub_mw.wrap_tool_call(req, lambda _r: err_msg)
    assert isinstance(tripped_msg, ToolMessage)
    assert "circuit breaker" in str(tripped_msg.content).lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/unit/test_middleware.py::test_loop_guard_config_defaults_and_circuit_breaker -v`
Expected: FAIL with `ImportError`

- [ ] **Step 3: Implement `LoopConfig` in `luban/config/schema.py` (re-export in `luban/config/__init__.py`) and `LoopGuardMiddleware` in `luban/middleware/loop_guard.py` (re-export in `luban/middleware/__init__.py`)**

- `LoopGuardMiddleware`:
  - `before_agent` / `abefore_agent`: resets per-turn in-memory failure counter (`self._failures = 0`, `self._last_tool = None`) and private state.
  - `wrap_tool_call` / `awrap_tool_call`: treats raised exceptions, `ToolMessage(status="error")`, or text starting with `("Error:", "Command blocked", "Exit code")` (non-zero) as failures; resets counter on any successful tool result or when a different tool succeeds; increments when same tool fails consecutively; at `>= max_consecutive_failures`: raises `LoopCircuitBreakerError` if `raise_on_trip=True`, else returns a `ToolMessage(status="error", content="Circuit breaker tripped: ...")`.

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv/bin/pytest tests/unit/test_middleware.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add luban/config/schema.py luban/config/__init__.py luban/middleware/loop_guard.py luban/middleware/__init__.py tests/unit/test_middleware.py
git commit -m "feat: add LoopConfig and LoopGuardMiddleware circuit breaker"
```

---

### Task 2: SQLite `runs` Observability & `TurnCompleted` Metadata

**Files:**
- Modify: `luban/storage/models.py:14-95`
- Modify: `luban/storage/session_archive.py`
- Modify: `luban/storage/__init__.py`
- Modify: `luban/runtime/events.py:60-67`
- Test: `tests/unit/test_storage.py`

**Interfaces:**
- Produces:
  - `ArchivedRun(run_id, thread_id, session_id, source, model, started_at, ended_at, latency_ms, stop_reason, input_tokens, output_tokens, cache_read_tokens, tool_calls, error_message)` in `luban.storage.models` & `luban.storage`
  - `SessionArchive.record_run(...) -> ArchivedRun` and `SessionArchive.list_runs(*, thread_id: str | None = None, limit: int = 20) -> list[ArchivedRun]`
  - `TurnCompleted(thread_id: str, final_text: str, run_id: str = "", latency_ms: int = 0, stop_reason: str = "completed", tool_calls: int = 0)`

- [ ] **Step 1: Write failing unit test in `tests/unit/test_storage.py`**

```python
def test_session_archive_record_and_list_runs_redacts_secrets(tmp_path: Path) -> None:
    archive = SessionArchive(tmp_path / "archive.sqlite")
    run = archive.record_run(
        run_id="run-1",
        thread_id="thread-a",
        session_id="sess-1",
        source="web",
        model="openai:gpt-4o",
        started_at="2026-12-01T00:00:00Z",
        ended_at="2026-12-01T00:00:02Z",
        latency_ms=2000,
        stop_reason="circuit_breaker",
        input_tokens=120,
        output_tokens=40,
        cache_read_tokens=80,
        tool_calls=3,
        error_message="Failed with key sk-1234567890abcdef1234567890",
    )
    assert run.stop_reason == "circuit_breaker"
    assert "sk-1234567890abcdef1234567890" not in (run.error_message or "")

    rows = archive.list_runs(thread_id="thread-a", limit=10)
    assert len(rows) == 1
    assert rows[0].run_id == "run-1"
    assert rows[0].latency_ms == 2000
    archive.close()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/unit/test_storage.py::test_session_archive_record_and_list_runs_redacts_secrets -v`
Expected: FAIL with `AttributeError: 'SessionArchive' object has no attribute 'record_run'`

- [ ] **Step 3: Implement `runs` table in `SCHEMA_SQL`, `ArchivedRun` dataclass, `record_run` (redacting `error_message` via `redact_secrets`), `list_runs`, and extend `TurnCompleted`**

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv/bin/pytest tests/unit/test_storage.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add luban/storage/models.py luban/storage/session_archive.py luban/storage/__init__.py luban/runtime/events.py tests/unit/test_storage.py
git commit -m "feat: add SQLite runs observability table and TurnCompleted metadata"
```

---

### Task 3: Bounded `run_turn()`, State Repair & Factory Wiring

**Files:**
- Modify: `luban/agent/factory.py:218-265`
- Modify: `luban/runtime/session.py:245-390`
- Test: `tests/integration/test_runtime.py`

**Interfaces:**
- Consumes: `LoopConfig`, `LoopGuardMiddleware`, `LoopCircuitBreakerError`, `SessionArchive.record_run`, `TurnCompleted`
- Produces:
  - Bounded `AgentSessionRuntime.run_turn()` returning `TurnCompleted(thread_id, final_text, run_id, latency_ms, stop_reason, tool_calls)` and persisting a `runs` row on every turn (normal or guard-stopped)
  - Automatic dangling `tool_calls` checkpointer repair (`_repair_interrupted_turn`) so the thread stays resumable after `circuit_breaker` / `timeout` / `max_iterations`

- [ ] **Step 1: Write failing integration tests in `tests/integration/test_runtime.py`**

Tests to add:
1. `test_runtime_circuit_breaker_repairs_state_and_records_run`: scripted model calls a failing tool twice with `max_consecutive_tool_failures=2` → turn completes gracefully with `stop_reason == "circuit_breaker"`, `runs` table has 1 row with `stop_reason == "circuit_breaker"`, AND a subsequent `run_turn()` on the same `thread_id` succeeds cleanly (proving no dangling `tool_calls` in checkpointer).
2. `test_runtime_max_iterations_and_timeout_stop_reasons`: verify `GraphRecursionError` yields `stop_reason == "max_iterations"` and `TimeoutError` yields `stop_reason == "timeout"`, both recording `runs` and emitting `StatusNotice`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/integration/test_runtime.py -k "circuit_breaker or max_iterations" -v`
Expected: FAIL

- [ ] **Step 3: Wire `LoopGuardMiddleware` in `luban/agent/factory.py` and implement bounded execution, state repair, and `record_run` in `luban/runtime/session.py`**

- In `factory.py`: mount `LoopGuardMiddleware(max_consecutive_failures=config.loop.max_consecutive_tool_failures, raise_on_trip=True)` on the main agent.
- In `session.py`:
  - Pass `"recursion_limit": self.config.loop.max_iterations * 2 + 4` in `RunnableConfig`.
  - Track wall-clock remaining budget (`max_turn_seconds`) around `astream` iterations (pausing budget while waiting for `approval_handler`).
  - Catch `LoopCircuitBreakerError`, `GraphRecursionError`, `TimeoutError`: set `stop_reason`, run `_repair_interrupted_turn(thread_id, escalation_text, stop_reason)` using `graph.aget_state` + `graph.aupdate_state` to close any unresponded `tool_calls` with synthetic `ToolMessage`s and append the escalation `AIMessage`, emit `StatusNotice` + `TurnCompleted`, and call `session_archive.record_run(...)` in `finally`.

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv/bin/pytest tests/integration/test_runtime.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add luban/agent/factory.py luban/runtime/session.py tests/integration/test_runtime.py
git commit -m "feat: enforce bounded loop budgets, state repair, and run telemetry in runtime"
```

---

### Task 4: Read-Only `git_inspect` Tool, Isolated `reviewer` Subagent & `/review` Command

**Files:**
- Create: `luban/tools/git_readonly_tool.py`
- Modify: `luban/agent/subagents.py`
- Modify: `luban/agent/factory.py:172-193`
- Modify: `luban/runtime/commands.py`
- Test: `tests/unit/test_repl_commands.py`
- Test: `tests/unit/test_tools.py`

**Interfaces:**
- Produces:
  - `create_git_inspect_tool(workspace_dir: Path) -> BaseTool` in `luban.tools.git_readonly_tool` supporting `action: Literal["status", "diff", "staged_diff", "log"]`, strictly read-only, 10s timeout, 24k-char output cap, graceful error string on non-git directories
  - `reviewer` `SubAgent` in `build_default_subagents(..., workspace_dir: Path | None = None)` with `mode="isolated"`, read-only FS + `git_inspect`, Rubric system prompt from `GEMINI_zh.md` §15
  - `general-purpose` and `worker` subagents mount `LoopGuardMiddleware(max_consecutive_failures=..., raise_on_trip=False)`
  - `/review [focus]` slash command in `luban.runtime.commands` (returns notice if `not runtime.config.toolsets.subagents_enabled`, otherwise sets `forwarded_prompt` invoking `reviewer`)

- [ ] **Step 1: Write failing unit tests in `tests/unit/test_tools.py` and `tests/unit/test_repl_commands.py`**

1. `test_git_inspect_tool_readonly_and_non_git_dir(tmp_path)`: verifies non-git directory returns graceful notice (no crash); initialized git repo returns status/diff/log cleanly; invalid action is rejected.
2. `test_review_slash_command_enabled_and_disabled(tmp_path)`: verifies `/review check auth` produces `forwarded_prompt` referencing `reviewer` and `check auth`; when `subagents_enabled=False`, returns `handled=True, forwarded_prompt=None` with clear enablement guidance.
3. Verify `reviewer` subagent is present in `build_default_subagents(...)` with `mode="isolated"` and has only read-only FS tools + `git_inspect`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/pytest tests/unit/test_tools.py -k git_inspect -v && .venv/bin/pytest tests/unit/test_repl_commands.py -k review -v`
Expected: FAIL

- [ ] **Step 3: Implement `git_readonly_tool.py`, add `reviewer` + subagent `LoopGuardMiddleware` in `subagents.py` / `factory.py`, and add `/review` in `commands.py`**

- [ ] **Step 4: Run tests to verify pass**

Run: `.venv/bin/pytest tests/unit/test_tools.py tests/unit/test_repl_commands.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add luban/tools/git_readonly_tool.py luban/agent/subagents.py luban/agent/factory.py luban/runtime/commands.py tests/unit/test_tools.py tests/unit/test_repl_commands.py
git commit -m "feat: add read-only git_inspect tool, isolated reviewer subagent, and /review command"
```

---

### Task 5: Web API, Settings Center & Minimalist UI Telemetry

**Files:**
- Modify: `luban/web/server.py` (`_serialize_event` `done` metadata + `GET /v1/threads/{thread_id}/runs`)
- Modify: `luban/web/web_ui.py` (`LoopSettingsUpdate` in `ConfigUpdateRequest` & `_config_payload`)
- Modify: `luban/web/static/app.js` (capture `latency_ms` / `stop_reason` from SSE `done`, render in `.msg-footer`)
- Modify: `luban/web/static/composer.js` (add `/review` to `SLASH_COMMANDS`)
- Modify: `luban/web/static/providers.js` (add 3 loop budget inputs in「运行与安全」)
- Modify: `luban/web/static/index.html` (bump static asset cache query to `?v=40`)
- Test: `tests/integration/test_web_ui.py`

**Interfaces:**
- Consumes: `LoopConfig`, `TurnCompleted` metadata, `SessionArchive.list_runs`
- Produces:
  - `GET /v1/threads/{thread_id}/runs` returning `{"runs": [...]}`
  - `GET /v1/config` & `PUT /v1/config` supporting `loop: {max_iterations, max_turn_seconds, max_consecutive_tool_failures}`
  - SSE `done` payload containing `thread_id`, `text`, `run_id`, `latency_ms`, `stop_reason`, `tool_calls`

- [ ] **Step 1: Add failing assertions in `tests/integration/test_web_ui.py`**

- Assert `GET /v1/config` returns `loop.max_iterations == 30`.
- Assert `PUT /v1/config` with `{"loop": {"max_iterations": 12, "max_turn_seconds": 120, "max_consecutive_tool_failures": 2}}` persists to `config.yaml` and hot-reloads `runtime.config.loop`.
- Assert `GET /v1/threads/web-1/runs` returns `200` with at least 1 recorded run containing `run_id`, `latency_ms`, `stop_reason == "completed"`.

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/integration/test_web_ui.py -v`
Expected: FAIL

- [ ] **Step 3: Implement backend endpoints (`server.py`, `web_ui.py`) and frontend updates (`app.js`, `composer.js`, `providers.js`, `index.html`)**

- [ ] **Step 4: Run full verification suite**

Run: `for f in luban/web/static/*.js; do node --check "$f" || exit 1; done && .venv/bin/ruff check luban tests && .venv/bin/ruff format --check luban tests && .venv/bin/pytest -q`
Expected: All JS syntax checks pass, `ruff check` & `ruff format --check` pass, all tests pass.

- [ ] **Step 5: Commit**

```bash
git add luban/web/server.py luban/web/web_ui.py luban/web/static/app.js luban/web/static/composer.js luban/web/static/providers.js luban/web/static/index.html tests/integration/test_web_ui.py
git commit -m "feat: expose loop budgets, run telemetry API, and /review in Web UI"
```
