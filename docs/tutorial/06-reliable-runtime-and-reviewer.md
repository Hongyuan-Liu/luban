# 06 · 生产级运行时：有界循环熔断、状态修补、独立评审与可观测性

> 对应源码：[loop_guard.py](../../luban/middleware/loop_guard.py)、[session.py](../../luban/runtime/session.py)、[commands.py](../../luban/runtime/commands.py)、[subagents.py](../../luban/agent/subagents.py)、[git_readonly_tool.py](../../luban/tools/git_readonly_tool.py)、[models.py](../../luban/storage/models.py)

Demo 级 Agent 与生产级 Agent 的分水岭，从来不是「正常路径能不能跑通」，而是**「异常路径能不能优雅收口、不被自己卡死、并且事后有据可查」**。本章围绕 Guard（有界循环熔断）、Repair（中断状态修补）、Review（隔离只读评审）与 Observability（逐轮遥测）四条支柱，精读 Luban 的可靠运行时设计。

---

## 1. 为什么这样设计（原理与权衡）

### 1.1 `LoopGuardMiddleware`：并发隔离、`GraphBubbleUp` 透传与退出码检测

在多步工具循环里，模型最常见的失控模式有两种：**同一个失败工具反复重试**，以及**无休止消耗模型调用次数**。如果把计数器直接挂在中间件单例属性（如 `self._failures`）上，一旦 Web 端有两个用户线程并发执行 `run_turn()`，彼此的失败计数与迭代计数就会互相串台。

Luban 在 [loop_guard.py](../../luban/middleware/loop_guard.py#L32-L56) 中用 `ContextVar`（`_TURN_GUARD_REGISTRY`）结合 `loop_guard_turn_scope()` 解决并发隔离：每个 `run_turn()` 进入独立作用域并绑定一个全新字典，LangGraph 同一轮次内的各个节点协程共享同一个 `_TurnGuardState`，不同并发轮次完全隔离。同时还解决两个隐蔽的工程坑：
- **`GraphBubbleUp` 必须原样透传**：LangGraph 的 HITL 人工审批暂停是通过抛出 `GraphInterrupt`（`GraphBubbleUp` 子类）向上冒泡实现的。如果在 `wrap_tool_call` 中用宽泛的 `except Exception:` 捕获，就会把合法的审批暂停误判为工具报错并计入熔断计数。
- **`execute` 非零退出码识别**：Shell 工具执行失败时往往不会抛 Python 异常，而是返回普通 `ToolMessage`（正文包含 `Exit code: 1` 或 `[Command failed with exit code 1]`，或 `artifact["exit_code"] != 0`）。`_failure_reason_from_message()` 统一识别这四类失败信号。
- **主 Agent 硬熔断 vs 子代理软提醒**：主 Agent 配置 `raise_on_trip=True`，触发后抛出 `LoopCircuitBreakerError` 交由运行时升级给用户；`general-purpose` / `worker` 子代理则配置 `raise_on_trip=False`（[subagents.py](../../luban/agent/subagents.py#L86-L89)），熔断时返回带纠偏指引的 `ToolMessage(status="error")`，让子代理有机会换思路或汇报阻塞。

### 1.2 HITL 暂停计时与 `_repair_interrupted_turn`（避免 HTTP 400）

生产运行时必须限制单轮最大耗时（`max_turn_seconds`），但**等待人类点击「批准/拒绝」的时间绝不能算作 Agent 超时**。因此 [run_turn()](../../luban/runtime/session.py#L436-L558) 只把 `graph.astream(...)` 包在 `asyncio.timeout(remaining_budget)` 内，在 `finally` 中扣减本段实际执行耗时，然后才在超时块之外调用 `resolve_hitl_interrupts()` 等待人工决策。

更关键的是**中断后的状态修补**：当熔断、超迭代或超时发生在模型刚发出 `AIMessage(tool_calls=[...])`、而对应 `ToolMessage` 尚未写入 Checkpointer 的瞬间，对话历史就会留下悬空（dangling）的 `tool_calls`。如果用户紧接着发送下一条消息，OpenAI / Anthropic API 会直接拒绝并返回 **HTTP 400**（`tool_call_id` 缺少对应结果）。`_repair_interrupted_turn()` 主动扫描全部未闭合的 `tool_calls`，补写带原 `tool_call_id` 的错误 `ToolMessage` 与升级说明 `AIMessage`，并推进图状态到终端节点，保证会话永远可继续对话。

### 1.3 隔离只读 `reviewer` 与白名单 `git_inspect`

让写完代码的主 Agent 自己审查自己，往往会陷入「确认偏误」并复述自己刚才的推理。Luban 在 [subagents.py](../../luban/agent/subagents.py#L147-L160) 内置了 `mode="isolated"` 的独立只读子代理 `reviewer`：
- **零写权限**：通过 `_build_read_only_fs_middleware()` 将文件系统工具严格裁剪为 `["ls", "read_file", "glob", "grep"]`，没有 `write_file` / `edit_file` / `execute`；
- **固定白名单 Git 查询**：[create_git_inspect_tool()](../../luban/tools/git_readonly_tool.py#L17-L88) 只允许 `status`、`diff`、`staged_diff`、`log` 四个枚举动作，内部直接调用参数元组（绝不经由 Shell 拼接），强制注入 `GIT_OPTIONAL_LOCKS=0` 避免与外部 Git 操作抢锁，并限制 10 秒超时与 24,000 字符截断；
- **一键触发**：CLI 与 Web 均支持 `/review [关注点]`（[commands.py](../../luban/runtime/commands.py#L209-L234)），按 Rubric 输出 `PASS` / `REVISE` / `UNCERTAIN` 结论与 `file:line` 证据。

### 1.4 逐轮可观测性：`runs` 遥测表

无论轮次正常完成、熔断、超迭代、超时、取消还是异常报错，`run_turn()` 的 `finally` 块都会写入 SQLite `runs` 表（[models.py](../../luban/storage/models.py#L63-L79)），记录 `run_id`、`latency_ms`、`stop_reason`、Token 与 Cache 命中、工具调用数以及脱敏后的 `error_message`，为性能排障与回归评估提供完整事实依据。

---

## 2. 架构与调用链图

```mermaid
sequenceDiagram
    participant User as "用户 (CLI / Web)"
    participant RT as "AgentSessionRuntime.run_turn"
    participant LG as "LoopGuardMiddleware (ContextVar)"
    participant Graph as "LangGraph / 模型与工具"
    participant Rev as "reviewer 子代理 (isolated)"
    participant DB as "SessionArchive (runs 表)"

    User->>RT: "发送消息或 /review [关注点]"
    RT->>LG: "进入 loop_guard_turn_scope()"
    loop "直至无 HITL 中断"
        RT->>Graph: "asyncio.timeout(remaining_budget) 内执行 astream"
        Graph->>LG: "before_model 校验 max_iterations"
        Graph->>LG: "wrap_tool_call 校验退出码并透传 GraphBubbleUp"
        alt "需要人工审批 (GraphInterrupt)"
            Graph-->>RT: "暂停并退出 timeout 块 (扣减已用预算)"
            RT->>User: "resolve_hitl_interrupts (不计入超时)"
        else "委派评审"
            Graph->>Rev: "subagent_type='reviewer' (仅只读文件 + git_inspect)"
            Rev-->>Graph: "返回 PASS/REVISE/UNCERTAIN + file:line 证据"
        else "触发熔断 / 超迭代 / 超时"
            LG-->>RT: "抛出 Guard 异常或 _TurnBudgetTimeoutError"
            RT->>Graph: "_repair_interrupted_turn() 闭合悬空 tool_calls"
        end
    end
    RT->>DB: "finally: record_run(stop_reason, latency_ms, usage)"
    RT-->>User: "推送 TurnCompleted"
```

---

## 3. 核心源码精读

### 3.1 `ContextVar` 隔离与 `GraphBubbleUp` 透传

见 [luban/middleware/loop_guard.py](../../luban/middleware/loop_guard.py#L44-L56) 与 [L289-L304](../../luban/middleware/loop_guard.py#L289-L304)：

```python
_TURN_GUARD_REGISTRY: ContextVar[dict[int, _TurnGuardState] | None] = ContextVar(
    "luban_loop_guard_registry", default=None
)


@contextmanager
def loop_guard_turn_scope() -> Iterator[None]:
    """Bind a fresh per-turn loop-guard counter registry for the active async context."""
    token = _TURN_GUARD_REGISTRY.set({})
    try:
        yield
    finally:
        _TURN_GUARD_REGISTRY.reset(token)
```

```python
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """Track consecutive tool failures and trip the circuit breaker at threshold."""
        try:
            result = handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            tripped = self._handle_exception(request, exc)
            if tripped is not None:
                return tripped
            raise
        return self._handle_result(request, result)
```

**解读要点**：
- `_TURN_GUARD_REGISTRY` 以 `id(middleware)` 为键映射 `_TurnGuardState`，因此主 Agent 与嵌套子代理各自拥有独立的计数槽，互不覆盖。
- `except GraphBubbleUp: raise` 写在 `except Exception:` 之前，确保 LangGraph 控制流异常直接冒泡给运行时处理。

### 3.2 `execute` 非零退出码与错误前缀识别

见 [luban/middleware/loop_guard.py](../../luban/middleware/loop_guard.py#L112-L126)：

```python
def _failure_reason_from_message(message: ToolMessage) -> str | None:
    text = _extract_text(message.content).lstrip()
    if getattr(message, "status", None) == "error":
        return text or "Tool returned error status"
    artifact = getattr(message, "artifact", None)
    if isinstance(artifact, Mapping):
        exit_code = artifact.get("exit_code")
        if exit_code not in (None, 0):
            return text or f"Tool exited with code {exit_code}"
    if text.startswith(_ERROR_PREFIXES) or _is_nonzero_exit_code_prefix(text):
        return text
    cmd_fail = _COMMAND_FAILED_EXIT_CODE_RE.search(text)
    if cmd_fail is not None and int(cmd_fail.group(1)) != 0:
        return text
    return None
```

**解读要点**：
- 覆盖了 LangChain `ToolMessage.status == "error"`、结构化 `artifact["exit_code"]`、DeepAgents 本地后端输出（`[Command failed with exit code N]`）及前缀 `Error:` / `Command blocked` / `Exit code: N`，防止「工具静默返回报错文本但熔断器毫无察觉」。

### 3.3 中断修补：闭合悬空 `tool_calls` 防止 HTTP 400

见 [luban/runtime/session.py](../../luban/runtime/session.py#L297-L325)：

```python
        responded_ids: set[str] = {
            str(m.tool_call_id)
            for m in messages
            if isinstance(m, ToolMessage) and getattr(m, "tool_call_id", None)
        }
        repair_messages: list[AnyMessage] = []
        for msg in messages:
            if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
                for tc in msg.tool_calls:
                    tc_id = str(tc.get("id") or "")
                    if tc_id and tc_id not in responded_ids:
                        responded_ids.add(tc_id)
                        repair_messages.append(
                            ToolMessage(
                                content=(
                                    f"[Turn aborted ({stop_reason}): tool execution interrupted]"
                                ),
                                name=str(tc.get("name") or "tool"),
                                tool_call_id=tc_id,
                                status="error",
                            )
                        )

        escalation_msg = AIMessage(
            content=escalation_text,
            id=f"guard-{uuid.uuid4().hex}",
        )
        repair_messages.append(escalation_msg)
```

**解读要点**：
- 通过集合比对补齐每一个缺失响应的 `tool_call_id`，再追加一条可读的 `AIMessage` 升级说明，并同步更新 `archived_message_count` 与归档表，确保 Checkpointer 与 SQLite 归档两份状态完全一致。

### 3.4 隔离只读 `reviewer` 与 `runs` 遥测落盘

见 [luban/agent/subagents.py](../../luban/agent/subagents.py#L147-L160)：

```python
    reviewer_tools = [create_git_inspect_tool(workspace_dir)] if workspace_dir is not None else []
    reviewer: SubAgent = {
        "name": "reviewer",
        "description": (
            "Independent read-only code reviewer running in an isolated context to inspect "
            "git status/diffs/log and workspace files against acceptance criteria, reporting "
            "blocking issues, non-blocking suggestions, and a PASS/REVISE/UNCERTAIN verdict."
        ),
        "system_prompt": _REVIEWER_SYSTEM_PROMPT,
        "tools": reviewer_tools,
        "model": model,
        "middleware": [_build_read_only_fs_middleware(backend)],
        "mode": "isolated",
    }
```

以及 [luban/runtime/session.py](../../luban/runtime/session.py#L637-L656) 中的 `finally` 遥测写入：

```python
            try:
                active_session = self.session_archive.get_active_session_for_thread(thread_id)
                self.session_archive.record_run(
                    run_id,
                    thread_id,
                    session_id=active_session.session_id if active_session is not None else None,
                    source=self._source,
                    model=self.current_model_name(),
                    started_at=started_at,
                    ended_at=ended_at,
                    latency_ms=final_latency_ms,
                    stop_reason=stop_reason,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cache_read_tokens=cache_read_tokens,
                    tool_calls=tool_calls_count,
                    error_message=error_message,
                )
            except Exception as rec_exc:  # noqa: BLE001 - never mask turn result with telemetry error
                logger.warning("Failed to record run telemetry for %s: %s", thread_id, rec_exc)
```

**解读要点**：
- `record_run()` 内部会自动对 `error_message` 执行 `redact_secrets()`（[session_archive.py](../../luban/storage/session_archive.py#L262)），并且 `finally` 中吞掉遥测自身异常，做到「可观测性绝不反过来拖垮主流程」。

---

## 4. 动手小实验 & 迁移到新 Agent 要点

### 5 分钟动手实验

1. **运行中间件熔断与运行时集成测试**（覆盖 `LoopGuardMiddleware`、HITL 超时暂停、状态修补与 `runs` 表）：
   ```bash
   .venv/bin/pytest tests/unit/test_middleware.py tests/integration/test_runtime.py -v
   ```
2. **亲自验证 `git_inspect` 只读白名单与 `LoopGuardMiddleware` 退出码熔断**：
   ```bash
   uv run python -c "from pathlib import Path; from langchain_core.messages import ToolMessage; from luban.tools.git_readonly_tool import create_git_inspect_tool; from luban.middleware.loop_guard import _failure_reason_from_message; t = create_git_inspect_tool(Path('.')); print('log:', t.invoke({'action': 'log'}).splitlines()[0]); print('bad action:', t.func('push')); msg = ToolMessage(content='[Command failed with exit code 127]', name='execute', tool_call_id='c1'); print('detected failure:', bool(_failure_reason_from_message(msg)))"
   ```
   预期结果：`log` 输出当前仓库最新一条提交；非法动作 `push` 返回 `Invalid git_inspect action 'push'. Allowed actions: status, diff, staged_diff, log.`；`[Command failed with exit code 127]` 被精准识别为 `True`。

### 迁移到新 Agent 的复用准则

1. **有界循环三件套缺一不可**：单轮最大迭代数 + 同工具连续失败熔断 + 剔除人工审批耗时的单轮超时预算。
2. **异步并发场景禁用实例属性存轮次状态**：统一使用 `ContextVar` 作用域对象，让单轮内跨节点共享、跨轮次零串扰。
3. **任何强制中断都必须闭合悬空 `tool_calls`**：补齐配对的 `ToolMessage` 与可读升级消息，才能保证异常后会话不报 HTTP 400。
4. **评审必须隔离上下文与写权限**：给 Reviewer 独立上下文 + 只读工具白名单 + 固定 Rubric 输出，避免「既当运动员又当裁判」。
5. **用 `finally` 兜底记录每轮遥测**：至少落盘 `stop_reason`、`latency_ms`、Token/Cache 与脱敏错误，且遥测故障不得影响主流程返回。

---

> 上一章：**[05 · 记忆系统、渐进式技能、学习反思与 FTS5 归档](./05-memory-skills-and-archive.md)**  
> 下一章：**[07 · 双端交互层：CLI REPL 与零构建模块化 Web 工作台](./07-cli-and-web-workbench.md)**，解析 CLI 与 Web 如何复用同一套运行时与零构建前端架构。
