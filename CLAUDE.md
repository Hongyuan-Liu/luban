# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Luban is a local coding/research agent (CLI + Web) built on `deepagents` + LangChain/LangGraph. Docs, user-facing strings and many docstrings are in Chinese; match the language of the surrounding code.

## Commands

The project `.venv` (Python 3.13) is managed with `uv`; it has no `pip`. pytest and ruff are installed there but not declared in `pyproject.toml`.

```bash
.venv/bin/pytest -q -W error                      # full suite; warnings are failures; offline, no API key
.venv/bin/pytest -q tests/unit/test_tools.py::test_name
.venv/bin/ruff check luban tests
.venv/bin/ruff format --check luban tests         # line length 100
.venv/bin/luban                                   # TUI; also `luban web` (127.0.0.1:8765), `luban run "<prompt>" -w .`
uv build --wheel
```

The SWE-bench harness in `evals/swebench/` runs from a separate `evals/.venv` and has hardcoded paths and names from before the project was renamed (`deepagents_hermes`, `DEEPAGENTS_HERMES_HOME`, `hermes_*` fixtures). Those legacy names are still honored in `config/paths.py` and the tests.

## Tests

- `ScriptedFakeChatModel` in `tests/conftest.py` replays a list of `AIMessage`s and records outgoing calls and bound tool names. Inject it via `model=` (`build_luban_agent`) or `model_override=` (`AgentSessionRuntime`).
- The `hermes_paths` fixture gives an isolated home directory. Without it, code resolves to the real `~/.luban` (override: `LUBAN_HOME`).
- There is no pytest async plugin: async tests are sync functions wrapping `asyncio.run(...)`.

## Architecture

`cli/` and `web/` → `runtime/AgentSessionRuntime` → `agent/build_luban_agent()` → `deepagents.create_deep_agent()`.

**Assembly and hot reload.** `agent/factory.py` wires domain services, backend, model, tools, subagents and middleware into a `LubanAgentBundle`. The compiled graph is never mutated: changing model, config, approval mode or workspace makes the runtime build a new bundle over the same checkpointer, carrying over runtime approvals (`copy_runtime_approvals_from`). `run_turn` captures the bundle at turn start.

**Middleware replaces SDK defaults by `name`.** `create_deep_agent` swaps its built-in middleware for any passed one with the same `.name`. Luban relies on this for `SkillsMiddleware`, `FilesystemMiddleware`, `SummarizationMiddleware`, the read-only subagent filesystem, and a no-op `SubAgentMiddleware` that removes the `task` tool. Renaming one of these silently restores the SDK default. Some code also imports private SDK helpers (e.g. `deepagents.middleware._utils`), so SDK upgrades can break it.

**Prompt-cache invariant.** The system prompt prefix must not change within a session. Context files (`SOUL.md`, `LUBAN.md`, `AGENTS.md`), memory and the skill index are read once on the first turn, frozen into private graph state (`frozen_context`, `frozen_memory_block`, `skills_metadata`), and reused. Mid-session information must be added as messages instead: learning nudges are transient `HumanMessage`s on the request, and `/skill-name` pins insert the skill body as a message. Such synthetic messages carry `additional_kwargs["lc_source"]` so archive and undo don't treat them as user input; a new source goes in `_IGNORED_LC_SOURCES` (`middleware/session_archive.py`).

**Two SQLite stores, kept in sync.** The LangGraph checkpointer (`checkpoints.sqlite`) is the authoritative conversation state, keyed by thread. `SessionArchive` (`archive.sqlite`) is an FTS5 search and telemetry copy where one thread spans several sessions (split on compression or reset). The graph state tracks the archive position (`active_archive_session_id`, `archived_message_count`), so code that rewrites history (undo, compress, interrupted-turn repair) must update both. New middleware state that `/undo` should roll back must be added to `_RESTORABLE_CHANNELS` in `runtime/_state_ops.py`.

**Turn lifecycle.** `run_turn` streams the graph, emits `runtime/events.py` events (the only interface UIs consume), and resolves HITL interrupts in a loop. Iteration, time or consecutive-failure limits end the turn normally with a `stop_reason`, after `_repair_interrupted_turn` closes dangling `tool_calls` so the thread stays resumable. The main agent's `LoopGuardMiddleware` raises on trip; subagents use `raise_on_trip=False` so they can't abort the parent turn.

**Security.**
- `approval_mode`: `prompt` uses LangGraph interrupts, `deny_dangerous` uses `CommandDenyMiddleware`, `auto_allow` does neither. The web server always starts in `deny_dangerous`. Subagents that can run shell need the policy wired in explicitly.
- The virtual filesystem maps `/` to the workspace and mounts `/memories/`, `/skills/`, `/builtin-skills/` with writes denied, so memory and skills change only through the `memory` / `skill_manage` tools (locking, injection scan).
- Read-only mode must use the non-shell backend, since the write-deny rule can't contain `execute`.
- Secrets live only in `~/.luban/.env`; `config set` refuses secret-like keys.

**Web.** One process-wide `AgentSessionRuntime` serves all chats, so switching workspace or model affects every chat. Routes are split between `web/server.py`, `web/web_ui.py` and `web/routes/`. The frontend in `web/static/` is plain JS with no build step.

**Extension points.**
- Tools: register a `ToolSpec` in `tools/registry.py`. Only the `learning` toolset is enabled by default (`web_fetch` is in `web`). `researcher` gets only tools listed in `_RESEARCHER_DOMAIN_TOOLS`.
- Slash commands: add to both `_BUILTIN_COMMANDS` (dispatch) and `BUILTIN_SLASH_CATALOG` (help/completion) in `runtime/commands.py`; shared by CLI and Web.
- `cli/input_expander.py` and `web/providers.py` are re-export shims; edit the originals in `runtime/` and `config/`.

Deeper design notes: `docs/CONTEXT_ENGINEERING.md`, `docs/MAIN_AND_SUBAGENTS.md`.
