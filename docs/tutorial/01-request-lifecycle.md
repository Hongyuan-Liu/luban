# 01 · 一条消息的完整一生：从入口到底层调用链

> 对应源码：[app.py](../../luban/cli/app.py)、[repl.py](../../luban/cli/repl.py)、[server.py](../../luban/web/server.py)、[session.py](../../luban/runtime/session.py)、[events.py](../../luban/runtime/events.py)、[factory.py](../../luban/agent/factory.py)、[session_archive.py](../../luban/middleware/session_archive.py)

在深入任何子模块之前，最好的学习方式是**盯住一条真实用户消息**（例如 `"解释 @luban/config/schema.py 的结构"`），看它如何从终端或浏览器进入系统，穿过运行时和 LangGraph 状态图，调用模型与工具，写入双轨 SQLite，最后以流式增量原路返回给用户。

---

## 1. 为什么这样设计：双端汇聚到单一 Runtime

一个本地 Agent 往往同时面临三种使用方式：交互式终端（`luban`）、单次无交互命令（`luban run "..."`）和浏览器工作台（`luban web`）。

如果把“模型调用、工具流、HITL 审批、超时熔断、遥测记账”分别写在 CLI 和 Web 里，很快会出现行为分叉：CLI 修了中断修补的 Bug，Web 却漏掉了。Luban 的解法是**严格收口**：

- **入口层只做三件事**：解析用户输入（含 `@file` 展开、斜杠命令预检）、准备线程 ID 与并发锁、把标准化的 `RuntimeEvent` 渲染到各自界面（Rich TUI / stdout / SSE）；
- **运行时层（`AgentSessionRuntime`）独占全部编排逻辑**：无论是 CLI 还是 Web，最终都调用同一个 `runtime.run_turn(thread_id, prompt, on_event=..., approval_handler=...)`；
- **类型化事件解耦**：[events.py](../../luban/runtime/events.py) 定义了 7 种不可变 `dataclass` 事件（`TextDelta`、`ToolCallStart`、`ToolCallResult`、`ApprovalRequired`、`StatusNotice`、`TurnCompleted`、`TurnError`），运行时完全不知道调用方是终端还是浏览器。

---

## 2. 端到端全链路时序图

下面这张 `sequenceDiagram` 追踪了 CLI 与 Web 两条入口如何汇聚到 `AgentSessionRuntime.run_turn()`，并在同一轮内完成流式输出、工具调用、HITL 审批、增量归档与 `runs` 遥测落库：

```mermaid
sequenceDiagram
    actor User as 用户
    participant Entry as "入口层 (cli/repl.py 或 web/server.py)"
    participant RT as "AgentSessionRuntime (runtime/session.py)"
    participant Graph as "CompiledStateGraph (agent/factory.py)"
    participant LLM as "LLM 与工具节点"
    participant DB as "SQLite (checkpoints + archive)"

    User->>Entry: 发送消息 (终端输入 或 POST /v1/chat)
    Entry->>Entry: 展开 @file 与附加文件 / 处理斜杠命令
    Entry->>RT: run_turn(thread_id, prompt, on_event, approval_handler)
    RT->>Graph: astream(payload, stream_mode=["messages", "updates"])
    loop 流式消费每个事件分片
        Graph->>LLM: 触发中间件链 + 调用聊天模型
        LLM-->>Graph: AIMessageChunk 增量文本
        Graph-->>RT: mode="messages"
        RT-->>Entry: on_event(TextDelta)
        Entry-->>User: 实时渲染 (TUI 流式刷新 / SSE event: delta)
        LLM-->>Graph: AIMessage (含 tool_calls)
        Graph-->>RT: mode="updates" (model 节点)
        RT-->>Entry: on_event(ToolCallStart)
        alt 命中高危命令且为 prompt 模式
            Graph-->>RT: 触发 LangGraph Interrupt
            RT->>Entry: approval_handler(ApprovalRequired)
            Entry->>User: 终端询问 [y/s/a/n/e]
            User-->>Entry: 审批决策 (ApprovalDecision)
            Entry-->>RT: 返回决策并构造 Command(resume=...)
            RT->>Graph: 续跑 astream
        end
        Graph->>LLM: 执行工具节点并返回 ToolMessage
        Graph-->>RT: mode="updates" (tools 节点)
        RT-->>Entry: on_event(ToolCallResult)
    end
    Graph->>DB: Checkpointer 保存图状态 + SessionArchiveMiddleware 增量归档
    RT->>DB: finally 写入 session_archive.record_run() 遥测
    RT-->>Entry: on_event(TurnCompleted)
    Entry-->>User: 结束本轮 (TUI 收尾 / SSE event: done)
```

---

## 3. 核心源码精读

### 3.1 两条入口如何组装同一个 Runtime

**入口 1：CLI 启动链**（[luban/cli/app.py](../../luban/cli/app.py#L131-L160) → [luban/cli/repl.py](../../luban/cli/repl.py#L115-L128)）

在 `luban`（默认触发 `chat` 子命令）启动时，依次完成路径解析、`apply_env_secrets(paths)`、加载配置、初始化脱敏日志，随后在 `run_repl()` 内同时打开 Checkpointer 和 MCP 工具上下文，构造 `AgentSessionRuntime`：

```python
# luban/cli/repl.py (L115-L128)
async with (
    open_checkpointer(paths.checkpoints_db) as checkpointer,
    open_mcp_tools(config, loader_cls=MCPLoader) as mcp_tools,
):
    runtime = AgentSessionRuntime(
        config,
        paths,
        workspace_dir,
        checkpointer,
        model_override=model_override,
        source="cli",
        approval_mode_override=approval_mode_override,
        extra_tools=mcp_tools,
    )
```

**入口 2：Web 启动与 SSE 桥接**（[luban/web/server.py](../../luban/web/server.py#L451-L466) 与 [L278-L313](../../luban/web/server.py#L278-L313)）

`serve_web_workbench()` 用完全相同的上下文管理器创建 `AgentSessionRuntime`，仅有两个关键参数不同：`source="web"` 与 `approval_mode_override="deny_dangerous"`（浏览器无同步终端审批交互，因此强制走非交互高危拦截）。

当浏览器请求 `POST /v1/chat`（`stream=true`）时，`server.py` 用一个 `asyncio.Queue` 把回调式的 `on_event` 桥接成 FastAPI 的 `StreamingResponse`：

```python
# luban/web/server.py (L278-L313, 节选)
queue: asyncio.Queue[tuple[str, dict[str, Any]] | None] = asyncio.Queue()

async def _on_event(ev: RuntimeEvent) -> None:
    ev_name, payload = _serialize_event(ev)
    await queue.put((ev_name, payload))

async def _producer() -> None:
    try:
        thread_id, reply = await sessions.handle_chat(
            req.chat_id, prompt_text, on_event=_on_event
        )
        if not done_emitted:
            await queue.put(("done", {"thread_id": thread_id, "text": reply}))
    except Exception as exc:
        await queue.put(("error", {"error": str(exc)}))
    finally:
        await queue.put(None)
```

> 细节洞察：`WebSessionManager.handle_chat()`（[server.py](../../luban/web/server.py#L118-L156)）为每个 `chat_id` 维护独立的 `asyncio.Lock`，防止同一会话并发发送两条消息导致 LangGraph Checkpointer 状态交错；同时把 `/stop` 放在加锁之外，确保用户随时可以取消卡住的轮次。

### 3.2 核心引擎：`AgentSessionRuntime.run_turn()` 双模式流式消费

[luban/runtime/session.py](../../luban/runtime/session.py#L434-L558) 是整个系统最核心的循环。它同时订阅 LangGraph 的两种流模式：`stream_mode=["messages", "updates"]`：

```python
# luban/runtime/session.py (L435-L459, 节选)
with loop_guard_turn_scope():
    while True:
        async with asyncio.timeout(remaining_budget) as timeout_ctx:
            async for mode, chunk in self.bundle.graph.astream(
                stream_input,
                config=config,
                stream_mode=["messages", "updates"],
            ):
                if mode == "messages":
                    msg, _meta = chunk
                    if isinstance(msg, (AIMessageChunk, AIMessage)):
                        text = extract_text(msg.content)
                        if text:
                            streamed_parts.append(text)
                            await emit_event(on_event, TextDelta(text=text))
                elif mode == "updates" and isinstance(chunk, Mapping):
                    # 提取 model 节点的 token usage 与 tool_calls -> ToolCallStart
                    # 提取 tools 节点的 ToolMessage -> ToolCallResult
```

为什么要同时开 `messages` 和 `updates` 两种流？

1. **`messages` 模式**提供逐 token 的 `AIMessageChunk`，让 TUI 和 Web 能以毫秒级延迟实时打字输出（`TextDelta`）；
2. **`updates` 模式**提供每个图节点完成后的完整消息对象，便于精确统计 `usage_metadata`（`input_tokens` / `output_tokens` / `cache_read_tokens`）和去重发射 `ToolCallStart` / `ToolCallResult`；
3. **外层 `while True` 负责 HITL 续跑**：单次 `astream` 结束后，[session.py](../../luban/runtime/session.py#L543-L557) 检查 `state.interrupts`。若为空则正常 `break`；若有中断则暂停超时计时、调用 `resolve_hitl_interrupts()` 询问用户，并把 `Command(resume=...)` 赋给 `stream_input` 进入下一轮 `astream`。

### 3.3 收尾：双轨落库与异常兜底

一轮对话结束时，有两条互补的持久化路径同时生效：

- **图内状态与消息归档**：LangGraph `AsyncSqliteSaver` 自动将完整状态写入 `~/.luban/state/checkpoints.sqlite`；`SessionArchiveMiddleware`（[luban/middleware/session_archive.py](../../luban/middleware/session_archive.py#L118)）在图节点钩子中增量写入 `~/.luban/state/archive.sqlite`（供 FTS5 全文搜索与历史回放）；
- **单轮遥测与熔断修补**：如果触发循环熔断或超时，[session.py](../../luban/runtime/session.py#L571-L616) 会先调用 `_repair_interrupted_turn()` 闭合悬空的 `tool_calls`，再发出 `TurnCompleted(stop_reason=...)`；无论成功还是异常，`finally` 块（[L628-L656](../../luban/runtime/session.py#L628-L656)）都会调用 `session_archive.record_run()` 记录耗时、Token 与停止原因。

---

## 4. 动手小实验 & 迁移要点

### 动手小实验（3 分钟）

直接运行运行时集成测试，观察离线 FakeModel 跑通流式事件、HITL 审批恢复、`/undo`、`/compress` 与 `runs` 遥测的完整链路：

```bash
.venv/bin/pytest -q tests/integration/test_runtime.py
```

若想亲眼观察单轮事件流输出，也可以查看 [luban/cli/app.py](../../luban/cli/app.py#L182-L210) 中的 `_on_event()`，它用不到 30 行代码就把全部 6 种非审批事件映射到了标准输出与标准错误——这是理解 `RuntimeEvent` 契约最干净的样本。

### 迁移到新 Agent 时的 3 条准则

1. **先定义事件契约，再写 UI**：像 [events.py](../../luban/runtime/events.py) 一样用不可变 `dataclass` 定义 `RuntimeEvent` 联合类型，后续无论加 Slack Bot、VS Code 插件还是 Web UI，运行时一行都不用改。
2. **用 `asyncio.Queue` 桥接回调与 SSE**：运行时暴露 `on_event` 回调（兼容同步与异步函数），HTTP 层用有界或哨兵结束（`None`）的 `Queue` 转成 `StreamingResponse`，逻辑清晰且天然支持客户端断开时取消后台任务。
3. **同一会话必须串行加锁，取消指令必须走锁外通道**：像 `WebSessionManager` 那样为每个 `chat_id` 配一把 `asyncio.Lock`，但把 `/stop` 放在锁外，否则用户永远无法打断正在执行的轮次。

> 下一章：**[02 · 扁平分层架构、配置模型与密钥隔离](./02-config-and-architecture.md)**，深入底层看 Luban 如何用单向依赖、Pydantic 配置与 `0600` `.env` 守住工程边界。
