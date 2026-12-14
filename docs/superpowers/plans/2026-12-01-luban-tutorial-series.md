# Luban 源码学习与 Agent 实战教程系列 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Write a 9-chapter, code-grounded tutorial series under `docs/tutorial/` (`00-README.md` through `08-build-your-own-agent.md`) plus a top-level index link in `README.md` so developers can master Luban's real implementation and build their own production-grade AI Agents independently.

**Architecture:** Organize the 9 documents into 4 cohesive writing batches (2–3 chapters per task). Each writer reads the exact target `luban/` source files before drafting so every file link, class name, function signature, and code excerpt is 100% verified against the current codebase. Task 4 concludes with an automated Python verification check confirming zero broken relative links and valid Mermaid syntax across all 9 documents.

**Tech Stack:** Markdown, GitHub Flavored Markdown, Mermaid (`flowchart` / `sequenceDiagram`), Python (for automated link/syntax verification).

**Spec:** `docs/superpowers/specs/2026-12-01-luban-tutorial-series-design.md`

## Global Constraints

- Do NOT modify or delete any existing `docs/00`–`07` historical documents or any `luban/` source code.
- Every file link in `docs/tutorial/*.md` MUST use relative paths (e.g. `../../luban/runtime/session.py`, `./01-request-lifecycle.md`) and point to a real existing file in this repository.
- Every symbol name, config key, CLI command, API route, and code snippet MUST be verified by reading the current `luban/` source files (zero stale `deepagents_hermes` / `dhermes` paths).
- Each topic chapter (`02`–`07`) MUST follow the 4-part structure: (1) 为什么这样设计（原理与权衡）, (2) Mermaid 调用链/架构图, (3) 核心源码精读（10–30 行关键片段 + 解读 + 精确路径）, (4) 动手小实验 & 迁移到新 Agent 要点.
- Target length: ~180–280 lines per chapter (concise, high-signal, no whole-file dumps).
- Mermaid diagrams: ONLY `flowchart` / `sequenceDiagram`, quote node labels containing parentheses or special characters, zero HTML tags.

## Review Focus

1. **Stale paths or symbol names:** Copying old `src/deepagents_hermes/` paths or obsolete `dhermes` references from legacy `docs/00`–`05` → verify every path against `luban/` via link checker. (Pinned in Task 4)
2. **Broken relative links:** Using `../luban/...` instead of `../../luban/...` from `docs/tutorial/` → caught by automated relative-link verifier. (Pinned in Task 4)
3. **Mermaid syntax errors:** Unquoted parentheses/brackets or `<br/>` HTML tags inside Mermaid node labels → caught by automated Mermaid lint check. (Pinned in Task 4)
4. **Missing hands-on experiments or migration takeaways:** Writing pure description without concrete runnable verification commands (`pytest` / CLI / curl) and transferable Agent design rules → checked in every task's self-review and task review. (Pinned in Tasks 1–4)
5. **Overlong code dumps:** Pasting >40-line raw blocks instead of focused 10–30 line excerpts with commentary → checked in task review. (Pinned in Tasks 1–4)

---

### Task 1: Overview, Request Lifecycle & Config/Architecture (`00`–`02`)

**Files:**
- Create: `docs/tutorial/00-README.md`
- Create: `docs/tutorial/01-request-lifecycle.md`
- Create: `docs/tutorial/02-config-and-architecture.md`

**Interfaces:**
- Consumes: Current source files `luban/cli/app.py`, `luban/cli/repl.py`, `luban/web/server.py`, `luban/runtime/session.py`, `luban/runtime/events.py`, `luban/config/{schema,paths,loader,logging}.py`, `luban/runtime/input_expander.py`.
- Produces:
  - `docs/tutorial/00-README.md` linking to `./01` through `./08` with consistent filenames.
  - `docs/tutorial/01-request-lifecycle.md` with end-to-end `sequenceDiagram` from CLI & Web `/v1/chat` to `AgentSessionRuntime.run_turn()` and SSE/TUI streaming.
  - `docs/tutorial/02-config-and-architecture.md` covering 6-layer dependency direction, `HermesConfig` (`LoopConfig`, `MemoryConfig`, etc.), `0600` `.env` secret separation, `redact_secrets`, and the `input_expander.py` circular-import case study.

- [ ] **Step 1: Read target source files for `00`–`02` to verify exact symbols and line numbers**
- [ ] **Step 2: Write `docs/tutorial/00-README.md`, `docs/tutorial/01-request-lifecycle.md`, and `docs/tutorial/02-config-and-architecture.md`**
- [ ] **Step 3: Verify relative links and line counts (~180–280 lines each)**

Run: `.venv/bin/python -c "import re, pathlib; ..."` checking all `../../luban/...` links in `00`–`02` exist.
Expected: 0 broken links.

- [ ] **Step 4: Commit**

```bash
git add docs/tutorial/00-README.md docs/tutorial/01-request-lifecycle.md docs/tutorial/02-config-and-architecture.md
git commit -m "docs(tutorial): add chapters 00-02 (overview, lifecycle, config & architecture)"
```

---

### Task 2: Agent Assembly, Middleware, Tools, MCP & Security (`03`–`04`)

**Files:**
- Create: `docs/tutorial/03-agent-assembly-and-middleware.md`
- Create: `docs/tutorial/04-tools-mcp-and-security.md`

**Interfaces:**
- Consumes: `luban/agent/{factory,backend,models}.py`, `luban/middleware/context.py`, `luban/tools/{registry,mcp_loader,web_tools}.py`, `luban/security/{command_detector,approval,threat_scanner}.py`, `luban/middleware/command_deny.py`.
- Produces:
  - `docs/tutorial/03-agent-assembly-and-middleware.md`: `build_hermes_agent` middleware stack order, slot replacement (`FilesystemMiddleware`, `SkillsMiddleware`), `CompositeBackend` virtual paths, `create_chat_model` / `unwrap_chat_model`.
  - `docs/tutorial/04-tools-mcp-and-security.md`: `ToolsetRegistry` narrow-waist + `check_fn`, `MCPLoader` & live hot-reload (`/v1/mcp`), SSRF-guarded `web_fetch`, `CommandDetector` + `ApprovalPolicy` HITL vs `CommandDenyMiddleware`.

- [ ] **Step 1: Read target source files for `03`–`04` to verify exact symbols and line numbers**
- [ ] **Step 2: Write `docs/tutorial/03-agent-assembly-and-middleware.md` and `docs/tutorial/04-tools-mcp-and-security.md`**
- [ ] **Step 3: Verify relative links and line counts**
- [ ] **Step 4: Commit**

```bash
git add docs/tutorial/03-agent-assembly-and-middleware.md docs/tutorial/04-tools-mcp-and-security.md
git commit -m "docs(tutorial): add chapters 03-04 (agent assembly, middleware, tools, MCP, security)"
```

---

### Task 3: Memory, Skills, Learning Nudge, Archive & Reliable Runtime (`05`–`06`)

**Files:**
- Create: `docs/tutorial/05-memory-skills-and-archive.md`
- Create: `docs/tutorial/06-reliable-runtime-and-reviewer.md`

**Interfaces:**
- Consumes: `luban/memory/{store,formatter}.py`, `luban/middleware/{memory,learning_nudge,skills,session_archive,loop_guard}.py`, `luban/skills/manager.py`, `luban/storage/{models,session_archive}.py`, `luban/runtime/{session,commands}.py`, `luban/agent/subagents.py`, `luban/tools/git_readonly_tool.py`.
- Produces:
  - `docs/tutorial/05-memory-skills-and-archive.md`: Prompt Cache conservation across frozen memory (`MEMORY.md`/`USER.md`, `flock`, atomic write, Drift Guard), `LearningNudgeMiddleware`, `SKILL.md` progressive disclosure + same-session pin, and SQLite FTS5 `SessionArchive` with lineage deduplication.
  - `docs/tutorial/06-reliable-runtime-and-reviewer.md`: `LoopGuardMiddleware` (`ContextVar` isolation, `max_iterations`, `GraphBubbleUp` passthrough, `execute` exit-code detection), `run_turn` HITL-paused timeout & `_repair_interrupted_turn`, isolated read-only `reviewer` + `git_inspect` + `/review`, and `runs` telemetry table.

- [ ] **Step 1: Read target source files for `05`–`06` to verify exact symbols and line numbers**
- [ ] **Step 2: Write `docs/tutorial/05-memory-skills-and-archive.md` and `docs/tutorial/06-reliable-runtime-and-reviewer.md`**
- [ ] **Step 3: Verify relative links and line counts**
- [ ] **Step 4: Commit**

```bash
git add docs/tutorial/05-memory-skills-and-archive.md docs/tutorial/06-reliable-runtime-and-reviewer.md
git commit -m "docs(tutorial): add chapters 05-06 (memory, skills, archive, reliable runtime & reviewer)"
```

---

### Task 4: CLI/Web Workbench, Build-Your-Own-Agent Guide, `README.md` Index & Full Verification (`07`–`08`)

**Files:**
- Create: `docs/tutorial/07-cli-and-web-workbench.md`
- Create: `docs/tutorial/08-build-your-own-agent.md`
- Modify: `README.md` (add top-row entry to `docs/tutorial/00-README.md` in section 4)

**Interfaces:**
- Consumes: `luban/cli/{repl,tui}.py`, `luban/runtime/input_expander.py`, `luban/web/{server,web_ui,providers}.py`, `luban/web/static/{app,sidebar,composer,inspector,providers,markdown}.js`, plus all chapters `00`–`06`.
- Produces:
  - `docs/tutorial/07-cli-and-web-workbench.md`: Shared runtime + `input_expander`, CLI REPL (`@`/`!`/TUI picker), zero-build 6-module SPA (`window.DH`, rAF zero-flicker SSE, unified Settings Center & `/v1/config`).
  - `docs/tutorial/08-build-your-own-agent.md`: Reusable 6-step Agent blueprint distilled from Luban + concrete non-coding vertical Agent walkthrough (Local Document Research & Report Assistant).
  - Updated `README.md` linking to `docs/tutorial/00-README.md`.

- [ ] **Step 1: Read target source files for `07` to verify exact symbols and line numbers**
- [ ] **Step 2: Write `docs/tutorial/07-cli-and-web-workbench.md`, `docs/tutorial/08-build-your-own-agent.md`, and update `README.md`**
- [ ] **Step 3: Run automated link, Mermaid, and stale-path verification across all 9 chapters**

Run:
```bash
.venv/bin/python -c '
import pathlib, re, sys
root = pathlib.Path("docs/tutorial")
files = sorted(root.glob("*.md"))
assert len(files) == 9, f"Expected 9 tutorial files, got {len(files)}"
errors = []
for f in files:
    text = f.read_text(encoding="utf-8")
    for m in re.finditer(r"\]\(([^)#]+)", text):
        href = m.group(1).strip()
        if href.startswith(("http://", "https://", "mailto:")):
            continue
        target = (f.parent / href).resolve()
        if not target.exists():
            errors.append(f"{f}: broken link -> {href}")
    for bad in ("src/deepagents_hermes", "dhermes "):
        if bad in text:
            errors.append(f"{f}: stale reference -> {bad}")
    for block in re.findall(r"```mermaid\n(.*?)```", text, re.S):
        if "<br" in block:
            errors.append(f"{f}: HTML <br> tag in mermaid block")
if errors:
    print("\n".join(errors))
    sys.exit(1)
print(f"Verified {len(files)} tutorial chapters: 0 broken links, 0 stale refs, 0 mermaid HTML tags.")
'
```
Expected: `Verified 9 tutorial chapters: 0 broken links, 0 stale refs, 0 mermaid HTML tags.`

- [ ] **Step 4: Commit**

```bash
git add docs/tutorial/07-cli-and-web-workbench.md docs/tutorial/08-build-your-own-agent.md README.md
git commit -m "docs(tutorial): add chapters 07-08 (CLI/Web, build-your-own-agent) and link in README"
```
