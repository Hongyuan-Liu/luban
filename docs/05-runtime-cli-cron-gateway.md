# 05 · 运行时状态机、双轨 SQLite、CLI、Cron 与 Gateway

前四篇解决了“单次/多轮对话内部如何聪明且安全地思考”，最后一篇关注整个运行时如何通过 **双轨持久化**、**共享斜杠命令与时间旅行**、**CLI REPL**、**Cron 自治调度** 与 **高并发隔离 Gateway** 组成一台全天候个人 Agent 宿主机。

---

## 1. 双轨 SQLite 持久化架构：为什么必须拆成两套库？

```mermaid
flowchart LR
    RT["AgentSessionRuntime"] --> CP["checkpoints.sqlite\n(AsyncSqliteSaver)"]
    RT --> AR["archive.sqlite\n(SessionArchive + FTS5)"]

    CP -. "强项: LangGraph 原生恢复\nDeltaChannel / PrivateStateAttr\ninterrupt() 挂起 / aget_state_history()" .-> CPNote["服务于对话执行、HITL 与 /undo"]
    AR -. "强项: 跨线程可读 SQL 查询\nunicode61 FTS5 / parent_session_id 谱系\nToken 与工具调用聚合" .-> ARNote["服务于 session_search、/usage 与 CLI sessions"]
```

很多初学者会疑惑：既然 LangGraph 已经有了 `AsyncSqliteSaver`（[`storage/checkpointer.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/checkpointer.py)），为什么还要单独建 `archive.sqlite`？

1. **序列化的不可检索性**：`checkpoints.sqlite` 中存储的是二进制打包的 LangGraph Checkpoint 快照与 `DeltaChannel` 增量帧，无法高效跨数百个 `thread_id` 做中文/英文全文 `BM25` 检索或按 `source` 过滤聚合统计。
2. **`session_id` 与 `thread_id` 的 `N:1` 解耦**：LangGraph 的时间旅行与原地压缩要求在同一个 `thread_id` 上连续推进；而归档检索要求每次上下文压缩都切出一张带 `parent_session_id` 的独立分段快照。双轨设计让两套语义互不打架，并通过 `active_archive_session_id` 与 `last_summarization_cutoff` 保持严密同步。

---

## 2. `AgentSessionRuntime`、共享斜杠命令与时间旅行

[`runtime/session.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/session.py) 将底层的 `graph.astream(..., stream_mode=["messages", "updates"])` 翻译为 [`runtime/events.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/events.py) 中的强类型事件（`TextDelta`、`ToolCallStart`、`ToolCallResult`、`ApprovalRequired`、`StatusNotice`、`TurnCompleted`、`TurnError`），并通过 `emitted_tool_calls` / `emitted_tool_results` 集合防止图更新节点重复推送同一调用。

### 2.1 共享斜杠命令（`runtime/commands.py`）

CLI REPL 与 Gateway `SessionRouter` 复用同一套 [`dispatch_slash_command()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/commands.py#L189-L229)（`CommandRuntimeProtocol`），并在 CLI/Gateway 边界包裹异常保护（REPL 输出 `[error]`、Gateway 返回结构化错误回复而非崩溃或 HTTP 500）：
- `/new`、`/reset`：关闭旧归档段（`end_reason="user_reset"`），轮换新 `thread_id`，触发下轮重新冻结上下文/记忆/技能索引；
- `/model [spec]`：在 CLI 中调用 `switch_model()` 重建 `HermesAgentBundle` 并**保留旧的会话/永久命令审批白名单**，同时保持 `thread_id` 不断裂；在多会话共享的 Gateway 上显式禁用，防止跨聊天篡改全局运行时；
- `/personality [name]`：在 CLI 中更新人格配置并提示用户执行 `/new` 生效以守住当前对话缓存；在共享 Gateway 上同样禁止跨聊天修改；
- `/skills` 与 `/<skill-name> [prompt]`：列出技能或通过 `pinned_skills` 触发当轮技能注入（遇到 `/etc/hosts` 这类带斜杠的路径输入则正则不匹配，`handled=False` 透传给模型）；
- `/compress`、`/compact`、`/usage`、`/undo`、`/retry`、`/stop`、`/help`。

### 2.2 `/undo` 与 `/retry` 的 LangGraph 状态回退深水区

在命令式框架（Hermes 原版）中，撤回一轮只需 `messages.pop()`；而在基于 `DeltaChannel` 和私有状态通道的 LangGraph 中，实现 [`undo_last_turn_on_graph()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/_state_ops.py#L274-L342) 必须攻克四个细节：

1. **跳过合成用户消息**：使用 `_is_user_human_message()` 检查 `not msg.additional_kwargs.get("lc_source")`，统一排除框架及中间件注入的合成 `HumanMessage`（如 `pinned_skill`、`learning_nudge`、`summarization`、`read_file_media` 等），精确定位最后一条真正用户输入 `target_msg`。
2. **遍历 `aget_state_history()` 找前置快照**：找到不包含 `target_msg` 的最近历史 Snapshot 作为恢复目标 `prior_values`。
3. **重置 `DeltaChannel`、`Overwrite` 与私有渠道**：
   - `messages` 必须传入 `[RemoveMessage(id=REMOVE_ALL_MESSAGES), *prior_messages]`，才能彻底清空并重建 `DeepAgentState` 的 `DeltaChannel`；
   - `pinned_skills` 传入 `Overwrite(list(prior_values.get("pinned_skills") or []))`；
   - 逐个恢复 `_RESTORABLE_CHANNELS`（含 `_summarization_event`、`last_summarization_cutoff`、`turns_since_learning`、`frozen_*`、`skills_metadata` 等）；
   - 若线程此前经历过 `/compress`，当前活跃 `active_archive_session_id` 以 `session_archive.get_active_session_for_thread(thread_id)` 为准，避免倒流写入已被标为 `compression` 关闭的旧归档段。
4. **关键修复 `_resolve_terminal_node(graph)` + `as_node=...`**：
   - 当线程刚因 HITL `interrupt()` 或 `CancelledError` 中断在半途时，`state.next` 仍指向未完成的 `HumanInTheLoopMiddleware.after_model` 或 `tools` 节点。
   - 若直接调用 `await graph.aupdate_state(config, restore_update)` 而不传 `as_node`，LangGraph 会保留原有的待执行队列，导致后续新对话继续误跑被撤销的高危命令或直接状态报错！
   - 因此我们通过 `_resolve_terminal_node(graph)` 找到指向 `END` 的最后一个已知节点并传入 `aupdate_state(..., as_node=terminal_node)`（或回退传 `as_node=END`），彻底清空 `state.next` 与 `state.interrupts`（见 [`test_runtime_undo_recovers_from_hitl_interrupt_and_clears_next_tasks`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_runtime.py#L635-L701)）。

---

## 3. CLI 入口与交互式 REPL（`cli/`）

[`cli/app.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cli/app.py) 与 [`cli/repl.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cli/repl.py) 基于 `click` 提供统一入口 `dhermes`（及 `python -m deepagents_hermes`）：
- **子命令树**：`chat`（裸调用默认进入）、`run`、`profile (list|create|delete)`、`config (init|show|get|set)`、`tools list`、`skills (list|show)`、`sessions (list|search|show)`、`cron (list|add|remove|tick|run)`、`gateway start`。
- **交互审批与中断**：`run_repl()` 遇到 `ApprovalRequired` 时刷出流式换行并渲染 `[y] allow / [s] session / [a] permanent / [n] deny / [e] edit`；同时为事件循环挂载 `SIGINT` 处理器调用 `runtime.cancel_turn()`，取消正在运行的 `turn_task` 而保持 REPL 进程不退出。

---

## 4. Cron 自治调度引擎（`cron/`）

[`cron/store.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cron/store.py)、[`cron/delivery.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cron/delivery.py) 与 [`cron/scheduler.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cron/scheduler.py) 实现无人值守定时任务：
1. **跨进程非阻塞 Tick 锁**：`CronScheduler.tick()` 对 `$HERMES_HOME/cron/.tick.lock` 执行 `fcntl.flock(..., LOCK_EX | LOCK_NB)`，若已有调度实例正在运行则立即跳过返回 `[]`，防止多进程重复触发。
2. **隔离与故障隔离**：每个到期任务由 `build_cron_runner()` 创建独立 `thread_id`（`cron-<job_id>-<ts>`）、打标 `source="cron"`（让 `SessionArchive` 在 FTS5 中自动降权）并强制 `approval_mode_override="deny_dangerous"`。单个任务抛异常不会中断同轮其他 Job 执行。
3. **180 字符单行故障摘要器**：[`summarize_cron_failure()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cron/delivery.py#L38-L56) 自动归类 `rate limit`（429）、`timeout`、`authentication`（401/403）或 `error`，向 `CronDeliverer`（如 `GatewayHost` 路由到 `platform:chat_id`）投递简明告警而非倾倒长堆栈；成功输出则完整保存于 `cron/outputs/<job_id>-<ts>.md`。

---

## 5. 轻量 Gateway 宿主机与并发路由（`gateway/`）

```mermaid
flowchart TD
    HTTP["HttpWebhookAdapter\nPOST /v1/chat (SSE/JSON)\nPOST /v1/webhook/{source}"] --> Host["GatewayHost"]
    TG["TelegramAdapter\nhttpx getUpdates 长轮询"] --> Host
    LB["LoopbackAdapter\n内存队列与本地投递"] --> Host
    Cron["CronScheduler (可选内嵌)"] -- "CronDeliverer.deliver('platform:chat_id')" --> Host

    Host --> Router["SessionRouter"]
    Router -- "/stop (不抢 chat_lock)" --> Cancel["直接 cancel_active() 取消 _active_tasks"]
    Router -- "普通消息 / 斜杠命令\nget_or_create_thread()" --> Lock["每 (platform, chat_id) 独立 asyncio.Lock"]
    Lock -- "普通聊天" --> MainRT["runtime (approval_mode='deny_dangerous')"]
    Lock -- "Webhook 事件" --> WHRT["webhook_runtime (read_only_backend=True, toolset='webhook_safe')"]
```

[`gateway/router.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/router.py)、[`gateway/host.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/host.py) 与 [`gateway/adapters/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/adapters/http_webhook.py) 的关键并发与安全设计：

1. **路由持久化与每聊天串行化**：`(platform, chat_id)` 映射原子写入 `state/gateway_routes.json`；同一聊天通过 `_chat_locks[(platform, chat_id)]` 串行排队防止图状态竞态，而不同聊天完全并发执行。
2. **无锁 `/stop` 取消与锁释放安全**：若 `/stop` 也去抢 `chat_lock`，它就会一直卡在正在死循环或长思考的轮次后面永远取消不了！因此 `SessionRouter.dispatch()` 对 `/stop` **完全绕过 `chat_lock`**，直接调用 `cancel_active()` 向 `_active_tasks[chat_key]` 发起 `.cancel()` 并标记 `_stop_requested`；原持锁任务通过 `try/except asyncio.CancelledError/finally` 退出 `async with chat_lock:` 并安全释放锁（验证见 [`test_session_router_per_chat_serialization_and_stop_releases_lock`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_gateway.py#L349-L480)）。
3. **Webhook Fail-Closed 隔离**：[`build_gateway_runtimes()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/router.py#L57-L104) 成对构造常规 `runtime` 与受限 `webhook_runtime`（`enabled_toolsets=["webhook_safe"]`、`read_only_backend=True`、`cron_store=None`、`approval_mode_override="deny_dangerous"`，且不传入 MCP/`extra_tools`）。路由判定仅信任服务端 `IncomingMessage.is_webhook` 与 `platform="webhook"`，剥离/忽略 `/v1/chat` 请求体中客户端伪造的 `metadata["webhook"]`；若未配置 `webhook_runtime`，`SessionRouter` 直接抛出 `WebhookRuntimeNotConfiguredError`，HTTP 层返回 `503 Service Unavailable`，绝不降级回退到高权限主运行时（验证见 [`test_gateway_webhook_fails_closed_without_webhook_runtime`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_gateway.py#L231-L253)）。
4. **HTTP 鉴权、SSE 与信号权交接**：`create_http_app()` 使用 `hmac.compare_digest` 做恒定时间 Bearer 鉴权；`/v1/chat` 支持 `stream=True` SSE 流式推送且在客户端断开时自动取消底层任务；`HttpWebhookAdapter.start()` 将 `server.capture_signals` 替换为 `contextlib.nullcontext`，把 `SIGINT`/`SIGTERM` 统一停机权交给 `GatewayHost.serve_forever()`。
5. **如何扩展自定义 IM 适配器**：参照 [`TelegramAdapter`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/adapters/telegram_example.py)（基于 `httpx.AsyncClient` 实现 `ChannelAdapter` 协议，包含 `allowed_chat_ids` 白名单、4096 字符分片与 `/stop` 优先直达），任意新平台只需实现 `name`、`start(on_message)`、`stop()`、`send(outgoing)` 四个成员即可无缝接入 `GatewayHost` 与 `CronDeliverer`。
