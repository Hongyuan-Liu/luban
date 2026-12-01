# 07 · 双端交互层：CLI REPL 与零构建模块化 Web 工作台

> 对应源码：[repl.py](../../luban/cli/repl.py)、[tui.py](../../luban/cli/tui.py)、[input_expander.py](../../luban/runtime/input_expander.py)、[providers.py](../../luban/config/providers.py)、[server.py](../../luban/web/server.py)、[web_ui.py](../../luban/web/web_ui.py)、[workspaces.py](../../luban/web/workspaces.py)、[routes/](../../luban/web/routes/__init__.py)、[app.js](../../luban/web/static/app.js)

做好一个生产级 Agent，后端运行时只完成了 70%，剩下 30% 决定用户愿不愿意天天打开它：**终端里顺不顺手、网页端会不会闪屏、切换模型或改配置要不要重启进程**。本章拆解 Luban 如何让 CLI 与 Web 共享同一套运行时，并在零前端构建工具的前提下做出流畅的三栏工作台。

---

## 1. 为什么这样设计（原理与权衡）

### 1.1 共享运行时与 `input_expander` 下沉

第 02 章强调过 Luban 的单向分层约束：`cli/` 与 `web/` 同属 L6 入口层，彼此不应强耦合业务逻辑。像 `@path/to/file` 上下文展开、工作区文件索引与 `!cmd` 本地执行这类能力，两端都需要——如果放在 `cli/` 里，Web 端就要反向导入 CLI 模块，极易形成循环依赖。

因此 Luban 将它们下沉到 [input_expander.py](../../luban/runtime/input_expander.py)（[luban/cli/input_expander.py](../../luban/cli/input_expander.py) 仅保留 15 行兼容重导出）：
- **路径越界防护**：`expand_at_references()` 先 `resolve()` 再做 `candidate.relative_to(root)`，任何 `@../../etc/passwd` 都会被静默忽略；
- **上下文预算与二进制保护**：单文件截断 12,000 字符、总计 36,000 字符，前 4KB 含 `\x00` 的二进制文件只附带元数据占位，防止把大模型上下文撑爆；
- **Web 端无缝复用**：[server.py](../../luban/web/server.py#L159-L191) 中的 `_build_chat_prompt()` 将前端 `+` 选择器传入的 `context_paths` 拼装成 `@path` 交给同一个 `expand_at_references()`，再把浏览器上传的 `attached_files` 包装为 `<uploaded_attachments>`，保证双端提示词结构完全一致。

### 1.2 CLI REPL：双模式降级、`@`/`!` 语法与内联 TUI Picker

[repl.py](../../luban/cli/repl.py#L104-L108) 通过 `input_fn is input and output_fn is None and sys.stdin.isatty() and sys.stdout.isatty()` 自动决定是否启用 Rich + Prompt Toolkit 的 `TerminalUI`：真实终端下提供完整 TUI 体验，管道调用或单元测试注入自定义 `input_fn`/`output_fn` 时自动退化为纯文本行输出，做到**交互华丽但 100% 可单测**。

在 [tui.py](../../luban/cli/tui.py) 中还有三处高频体验细节：
- **实时双前缀补全**：`LubanSlashCompleter`（[L84-L152](../../luban/cli/tui.py#L84-L152)）同时支持 `/`（内置命令 + 动态发现的技能）与 `@`（工作区文件/目录，带 3 秒内存缓存避免每次按键全盘 `os.walk`）；
- **非全屏内联选择器与 `Shift+Tab` 策略快切**：`/resume`（`select_session`）、`/model`（`select_model`）与 `/mode`（`select_approval_mode`）共用通用 `_run_inline_picker()`（`Application(full_screen=False, erase_when_done=True)`），上下键选中后立即擦除菜单不破坏终端回滚历史；输入框内按 `Shift+Tab` 可直接循环热切换 Shell 安全策略并刷新底部状态栏；
- **双 `Ctrl+C` 逃生舱**：[repl.py](../../luban/cli/repl.py#L455-L478) 首次按下 `SIGINT` 时调用 `runtime.cancel_turn()` 优雅取消并保留 REPL，若子进程卡死则再按一次 `Ctrl+C` 直接 `os._exit(130)` 强制退出。

### 1.3 零构建 6 模块前端 SPA 与 `window.DH` 契约

本地 Python CLI 工具如果捆绑 Node.js / Vite / React，不仅显著拉高贡献门槛，还会让 `uv build --wheel` 打包流程变得脆弱。Luban 选择**零构建原生 JS + 静态资源直出**（[web_ui.py](../../luban/web/web_ui.py#L420-L444) 附带路径穿越防护与 `Cache-Control: no-cache`），并把前端按职责拆成 6 个独立 IIFE 脚本，在 [index.html](../../luban/web/static/index.html#L148-L153) 中按依赖顺序加载：

| 脚本 | 职责 | 跨模块协作方式 |
| :--- | :--- | :--- |
| [markdown.js](../../luban/web/static/markdown.js) | 零依赖 XSS 安全 Markdown 与轻量代码高亮 | 挂载 `window.LubanMarkdown` |
| [app.js](../../luban/web/static/app.js) | 全局 `state`、`apiFetch`、SSE 流式渲染、事件初始化 | 创建并导出 `window.DH` 命名空间 |
| [sidebar.js](../../luban/web/static/sidebar.js) | AGY 风格可折叠项目目录树、本地目录选择器、会话管理与跨项目自动热切换 | 读写 `window.DH.state` 并调用 `/v1/workspaces` 与 `/v1/fs/browse` |
| [composer.js](../../luban/web/static/composer.js) | `/` 补全菜单、`+` 文件/上传、模型与安全 Popover | 消费 `window.DH` 并统一管理弹窗互斥 |
| [inspector.js](../../luban/web/static/inspector.js) | 右侧「记忆 / 技能」工作台（默认折叠、按需展开） | 注册 `window.DH._renderInspector` |
| [providers.js](../../luban/web/static/providers.js) | 统一「⚙ 设置」中心（模型服务、记忆、运行、MCP、鉴权） | 注册 `window.DH._openProviderStudioModal` |

### 1.4 无闪烁 SSE 流式渲染与单一配置源 `/v1/config`

流式对话页面最容易踩的坑是**每收到一个 token 就清空重绘整个消息区**，导致画面闪烁、用户展开的工具 `<details>` 卡片反复合上、手动上滑查看历史时被强行拉回底部。Luban 在 [app.js](../../luban/web/static/app.js) 中组合了三项机制：
1. **`requestAnimationFrame` 合帧节流**：高频 SSE `delta` 只追加内存字符串，每帧最多触发一次 DOM 修补；
2. **增量节点复用与签名去重**：`syncMessageColumn()` 原地复用已有的 `.tools-stack` 与 `.msg-bubble`，`updateToolCard()` 通过 `details.dataset.sig` 避免无变更工具卡重建并保留 `details.open`；
3. **近底才自动滚屏**：`scrollMessagesIfNearBottom()` 仅在距离底部 `< 140px` 时跟随滚动，尊重用户翻阅历史。

后端配置方面，[web_ui.py](../../luban/web/web_ui.py) 与模块化路由 [luban/web/routes/](../../luban/web/routes/__init__.py) 暴露统一的 `GET/PUT /v1/config`、`POST/PUT /v1/providers`（由下沉至配置层的 [luban/config/providers.py](../../luban/config/providers.py) 管理 `providers.json`，彻底消除 `cli -> web` 层反转）、`GET/PUT/DELETE /v1/mcp`（敏感 `env`/`headers` 自动脱敏为 `***`）以及 `/v1/workspaces` + `/v1/fs/browse`（[workspaces.py](../../luban/web/workspaces.py)）。所有修改都遵循**「先校验热生效 → 再原子持久化 `config.yaml` / `0600` `.env`」**，绝不回传明文密钥。

---

## 2. 架构与数据流图

```mermaid
flowchart LR
    subgraph CLI["CLI 入口层 (luban/cli)"]
        REPL["repl.py: run_repl()"]
        TUI["tui.py: TerminalUI & Completer"]
        REPL <--> TUI
    end

    subgraph WEB["Web 入口层 (luban/web)"]
        SPA["零构建 6 模块 SPA (window.DH)"]
        SRV["server.py: /v1/chat SSE & WebSessionManager"]
        UIAPI["web_ui.py: /v1/config /v1/providers /v1/mcp"]
        SPA -- "POST /v1/chat (SSE)" --> SRV
        SPA -- "GET/PUT 设置与面板" --> UIAPI
    end

    subgraph RT["共享运行时层 (luban/runtime)"]
        EXP["input_expander.py (@path / !cmd)"]
        ASR["AgentSessionRuntime.run_turn()"]
        EVT["RuntimeEvent 流"]
    end

    STORE["~/.luban/config.yaml + .env + providers.json"]

    REPL --> EXP
    SRV --> EXP
    EXP --> ASR
    ASR --> EVT
    EVT -- "_on_event 渲染 Markdown/工具卡" --> TUI
    EVT -- "asyncio.Queue -> text/event-stream" --> SRV
    SRV -- "rAF 增量 DOM 修补" --> SPA
    UIAPI -- "热生效 + 原子落盘" --> ASR
    UIAPI --> STORE
```

---

## 3. 核心源码精读

### 3.1 `@path` 越界防护与 Web 复用

见 [luban/runtime/input_expander.py](../../luban/runtime/input_expander.py#L83-L102) 与 [luban/web/server.py](../../luban/web/server.py#L159-L171)：

```python
    for match in _AT_REF_RE.finditer(text):
        raw_token = match.group(1).rstrip(_TRAILING_PUNCT)
        if not raw_token:
            continue
        cleaned = raw_token.lstrip("./") if raw_token.startswith("./") else raw_token
        if not cleaned or cleaned in seen:
            continue
        candidate = (root / cleaned).resolve()
        try:
            rel = candidate.relative_to(root).as_posix()
        except ValueError:
            continue
        if not candidate.exists():
            continue
        seen.add(cleaned)
```

```python
def _build_chat_prompt(req: ChatRequest, workspace_dir: Path) -> str:
    """Expand workspace `context_paths`, `@refs`, and uploaded `attached_files` into prompt text."""
    text = req.text
    if text.strip().startswith("/"):
        return text

    # Expand explicit workspace context_paths + inline @refs safely within workspace_dir
    ref_tokens = [f"@{p.strip()}" for p in req.context_paths if p and p.strip()]
    synthetic = f"{' '.join(ref_tokens)}\n{text}" if ref_tokens else text
    expanded, _ = expand_at_references(synthetic, workspace_dir)
    if ref_tokens and expanded.startswith(" ".join(ref_tokens) + "\n"):
        expanded = expanded[len(" ".join(ref_tokens)) + 1 :]
```

**解读要点**：
- `_AT_REF_RE` 使用 `(?:^|(?<=\s))@` 前置条件，避免把邮箱地址 `user@example.com` 误当作文件引用；
- Web 端复用 `expand_at_references()` 后剥离临时合成的 `ref_tokens` 前缀，用户原始提问文本保持干净，同时天然继承相同的路径沙箱与字符预算。

### 3.2 SSE 异步桥接与按会话串行锁

见 [luban/web/server.py](../../luban/web/server.py#L278-L313)：

```python
        queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()
        done_emitted = False

        async def _on_event(ev: RuntimeEvent) -> None:
            nonlocal done_emitted
            ev_name, payload = _serialize_event(ev)
            if ev_name == "done":
                done_emitted = True
            await queue.put((ev_name, payload))

        async def _producer() -> None:
            try:
                thread_id, reply = await sessions.handle_chat(
                    req.chat_id, prompt_text, on_event=_on_event
                )
                if not done_emitted:
                    await queue.put(("done", {"thread_id": thread_id, "text": reply}))
            except Exception as exc:  # noqa: BLE001 - forward turn errors over SSE stream
                await queue.put(("error", {"error": str(exc)}))
            finally:
                await queue.put(None)

        async def _sse_stream() -> AsyncIterator[str]:
            task = asyncio.create_task(_producer())
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    ev_name, payload = item
                    yield f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
            finally:
                if not task.done():
                    task.cancel()

        return StreamingResponse(_sse_stream(), media_type="text/event-stream")
```

**解读要点**：
- 通过 `asyncio.Queue` 将回调式 `on_event` 优雅转换为 FastAPI `StreamingResponse` 异步生成器；`None` 作为哨兵值确保流必定收敛；
- 同一个 `chat_id` 内部在 `WebSessionManager.handle_chat()`（[L129-L133](../../luban/web/server.py#L129-L133)）用独立 `asyncio.Lock` 串行化，但 `/stop` 命令刻意绕过锁直接取消正在运行的轮次，避免停止请求被阻塞在队列后面。

### 3.3 零构建前端的 `rAF` 合帧与工具卡签名去重

见 [luban/web/static/app.js](../../luban/web/static/app.js#L472-L486) 与 [L364-L383](../../luban/web/static/app.js#L364-L383)：

```javascript
    let rafPending = false;
    const scheduleAssistantPatch = () => {
      if (rafPending) return;
      rafPending = true;
      const run = () => {
        rafPending = false;
        syncMessageColumn(assistantCol, assistantMsg);
        scrollMessagesIfNearBottom(false);
      };
      if (typeof requestAnimationFrame === 'function') {
        requestAnimationFrame(run);
      } else {
        run();
      }
    };
```

```javascript
  function updateToolCard(details, tool) {
    const isDone = tool.status === 'done';
    const argsStr = typeof tool.args === 'string' ? tool.args : JSON.stringify(tool.args || {}, null, 2);
    const outStr = tool.result ? String(tool.result) : '';
    const sig = `${tool.name}|${tool.status}|${outStr.length}`;
    if (details.dataset.sig === sig) return;
    details.dataset.sig = sig;
    const wasOpen = details.open;
    details.innerHTML = `...`;
    details.open = wasOpen;
  }
```

**解读要点**：
- 即使模型每秒吐出上百个 chunk，`scheduleAssistantPatch` 也只会与浏览器刷新率（60Hz）对齐渲染，CPU 占用极低；
- `updateToolCard` 仅在状态或输出长度变化时才更新 DOM，并恢复 `wasOpen`，彻底消除流式输出期间工具卡片闪烁或自动折叠的问题。

### 3.4 统一设置中心：`PUT /v1/config` 部分更新与热生效

见 [luban/web/web_ui.py](../../luban/web/web_ui.py#L459-L514)（节选）：

```python
    @app.put("/v1/config", dependencies=auth_dep)
    async def update_runtime_config(req: ConfigUpdateRequest) -> dict[str, Any]:
        cfg = runtime.config
        updates: dict[str, Any] = {}
        sync_approval = False
        ...
        if req.loop is not None:
            loop_patch = req.loop.model_dump(exclude_none=True)
            if loop_patch:
                updates["loop"] = cfg.loop.model_copy(update=loop_patch)

        if not updates:
            return {"message": "配置未变更", **_config_payload(runtime)}

        new_cfg = cfg.model_copy(update=updates)
        try:
            runtime.update_config(new_cfg, sync_approval_mode=sync_approval)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"配置热生效失败：{exc}") from exc

        persisted = load_config(runtime.paths).model_copy(update=updates)
        save_config(runtime.paths, persisted)
        return {"message": "设置已保存并生效", **_config_payload(runtime)}
```

**解读要点**：
- 采用 `exclude_none=True` 做细粒度局部 Patch，修改「循环步数」不会意外覆盖「记忆预算」；
- 先调用 `runtime.update_config()` 验证并热重建 `LubanAgentBundle`，成功后再回写 `config.yaml`，防止非法配置把磁盘文件写坏。

---

## 4. 动手小实验 & 迁移到新 Agent 要点

### 5 分钟动手实验

1. **运行 Web 工作台集成测试与 CLI 单元测试**（涵盖 `/v1/chat` SSE、`/v1/config`、`/v1/providers`、`/v1/mcp` 与 REPL 交互）：
   ```bash
   .venv/bin/pytest tests/integration/test_web_ui.py tests/unit/test_cli.py -v
   ```
2. **验证 `@path` 正常展开与越界路径自动过滤**：
   ```bash
   .venv/bin/python -c "from pathlib import Path; from luban.runtime.input_expander import expand_at_references; text, labels = expand_at_references('请阅读 @README.md 并忽略 @../../etc/passwd', Path('.')); print('labels:', labels); print('has README:', '<referenced_file path=\"README.md\">' in text); print('blocked traversal:', 'etc/passwd' not in text.split('<attached_references>')[-1])"
   ```
   预期结果：`labels: ['README.md']`，`has README: True`，`blocked traversal: True`。

### 迁移到新 Agent 的复用准则

1. **交互层只做「翻译」，不做业务编排**：CLI 把 `RuntimeEvent` 翻译成终端渲染，Web 把它翻译成 SSE；任何两端共享的输入预处理（如 `@` 引用、附件展开）必须下沉到 `runtime/`。
2. **终端 UI 必须支持非 TTY 自动降级**：把 `input_fn`/`output_fn` 设计为可注入参数，测试套件才能在不启动伪终端的情况下覆盖完整 REPL 逻辑。
3. **本地工具优先考虑零构建前端**：中小型工作台用原生模块化 JS + 显式命名空间对象，能换来极简打包与零依赖维护成本。
4. **流式渲染坚持「rAF 节流 + 增量 DOM + 近底跟随」**：三者缺一不可，直接决定长对话与工具调用场景的观感。
5. **配置写入永远「先热生效校验，再原子落盘」，密钥永远只写不读**：前后端共享单一配置模型，不让 UI 表单与 YAML/CLI 出现两套真相。

---

> 上一章：**[06 · 生产级运行时：有界循环熔断、状态修补、独立评审与可观测性](./06-reliable-runtime-and-reviewer.md)**  
> 下一章：**[08 · 从零搭建你自己的 Agent 应用：可复用架构蓝图](./08-build-your-own-agent.md)**，将前 7 章沉淀为 6 步构建清单，并实战设计一个非编码领域的垂直 Agent。
