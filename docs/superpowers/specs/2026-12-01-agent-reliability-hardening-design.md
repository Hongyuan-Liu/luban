# Luban Agent 内核可靠性加固设计文档

> 日期：2026-12-01  
> 基准参考：[docs/GEMINI_zh.md](../../GEMINI_zh.md)（第 3 / 6 / 12 / 15 章）  
> 目标范围：有界循环与熔断（Guard）+ 独立只读评审器（Review）+ 单轮可观测性（Observability）

---

## 1. 背景与目标（Intent & Why）

对照 [docs/GEMINI_zh.md](../../GEMINI_zh.md) 的生产级 Agent 工程标准，Luban 在架构克制、渐进式披露技能、分层记忆（含 `LearningNudgeMiddleware`）、密钥隔离与 CLI 断点审批上已经对齐，但运行内核仍存在三个核心可靠性缺口：

1. **无界循环风险**：`AgentSessionRuntime.run_turn()` 未显式设置单轮最大迭代步数、最大执行时长及连续工具失败熔断，遇到工具反复报错或复杂死循环时可能持续消耗 Token 与时间。
2. **生成与评审未隔离**：`luban/agent/subagents.py` 仅有 `general-purpose`、`researcher` 和可选 `worker`，缺少能在全新隔离上下文中只读审查代码变更（`git diff`）与验收标准的独立 `reviewer`。
3. **单轮轨迹可观测性不足**：`archive.sqlite` 仅保存消息记录与会话级累计总量，缺少每次 `run_turn` 的 `run_id`、耗时（`latency_ms`）、停止原因（`stop_reason`）与单轮资源统计，难以定位慢轮次或异常终止原因。

### Goals（目标）
- **有界执行**：为每一轮 `run_turn` 提供可配置的 `max_iterations`、`max_turn_seconds` 与 `max_consecutive_tool_failures` 硬约束，触顶后优雅中止并向用户返回结构化停止说明（升级给人工）。
- **独立只读评审**：新增隔离上下文、严格只读的 `reviewer` 子代理，并提供 `/review [关注点]` 快捷命令（CLI 与 Web 通用），按结构化 Rubric 输出阻塞项与非阻塞建议，绝不修改工作区文件。
- **单轮可观测性**：在 `archive.sqlite` 中新增轻量 `runs` 表记录每次运行的完整元信息，通过 `TurnCompleted` / SSE `done` 事件透传 `run_id`、`latency_ms`、`stop_reason`，在 Web 回复底部以极简样式展示耗时与停止状态。
- **配置统一**：新增的循环预算参数统一纳入 `config.yaml` 与 Web「⚙ 设置 → 运行与安全」，保持单一配置源。

### Non-Goals（非目标）
- 本次**不包含** Web 端异步弹窗人工审批（Web HITL 状态机留作独立迭代）。
- 本次**不包含** GitHub Actions CI 流水线与 Playwright E2E 测试。
- 本次**不引入**企业级业务概念（如金融幂等键、多租户 RBAC、固定顺序业务图工作流）。

### Anti-Goals（反目标）
- 绝不能在正常对话中增加额外 LLM 调用或破坏 Prompt Cache 前缀。
- `reviewer` 子代理绝不能拥有写文件或任意 Shell 执行权限，且绝不能在主 Agent 被污染的对话上下文中自评。
- 熔断或超时后不得静默吞错或返回空回复，必须明确告知用户停止原因与已完成的上下文状态。

---

## 2. 备选方案与选型（Approaches）

| 方案 | 范围 | 取舍 |
| :--- | :--- | :--- |
| **方案 1（已选定）**：内核可靠性闭环 | 有界循环熔断 + 独立只读 `reviewer` / `/review` + 单轮 `runs` 可观测性 | 高度内聚在 `runtime/`、`middleware/`、`agent/`、`storage/` 与极少量 Web UI 展示，离线单测可 100% 覆盖，一步补齐 Guard + Review + Observability |
| **方案 2**：最小止血版 | 仅做有界循环与连续失败熔断 | 改动最少，但缺失“生成与评审分离”和排障轨迹，工程闭环不完整 |
| **方案 3**：全量一次性对齐 | 方案 1 + Web 端暂停审批弹窗 + GitHub Actions CI | 跨度过大（涉及 SSE 挂起恢复状态机与外部 CI），耦合高，更适合拆分为下一期 |

---

## 3. 详细设计

### 3.1 配置模型扩展（`luban/config/schema.py`）

新增 `LoopConfig` 并挂载到 `HermesConfig.loop`（默认合理，向后兼容旧 `config.yaml`）：

```python
class LoopConfig(BaseModel):
    """Bounded agent loop budgets and circuit-breaker thresholds."""

    max_iterations: int = Field(default=30, ge=1, le=200)
    max_turn_seconds: int = Field(default=300, ge=10, le=3600)
    max_consecutive_tool_failures: int = Field(default=3, ge=1, le=20)
```

- 同步接入 `GET /v1/config`、`PUT /v1/config`（`luban/web/web_ui.py`）与 Web「⚙ 设置 → 运行与安全」表单，支持热重载并持久化至 `~/.luban/config.yaml`。

### 3.2 有界循环与连续失败熔断（Guard）

采用**两层互补控制**（均为纯确定性代码，零额外 LLM 成本）：

1. **图级步数与轮次时长硬上限（`luban/runtime/session.py`）**：
   - `run_turn()` 传入 LangGraph `config = {"configurable": {"thread_id": thread_id}, "recursion_limit": max_iterations * 2 + 4}`（因为 LangGraph 每轮模型+工具为 2 个 superstep），避免失控死循环。
   - 使用 `asyncio.timeout(config.loop.max_turn_seconds)` 包裹流式执行循环（注意：在 CLI HITL 等待人工审批输入期间暂停计时或仅对 `astream` 阶段生效，避免人工思考时误超时——具体由实现者对 `astream` 迭代段加剩余时长 `asyncio.timeout(remaining)`）。
   - 捕获 `GraphRecursionError` → 记为 `stop_reason = "max_iterations"`；捕获 `TimeoutError` → 记为 `stop_reason = "timeout"`；捕获 `asyncio.CancelledError` → 记为 `stop_reason = "cancelled"`。
   - **连续工具失败熔断中间件（`luban/middleware/loop_guard.py`）**：
     - 新增 `LoopGuardMiddleware(AgentMiddleware)`，使用 `PrivateStateAttr` 维护 `consecutive_tool_failures: int`、`last_failed_tool_name: str | None`。
     - 每轮开始（`before_agent` / `abefore_agent`）归零计数，防止跨轮误伤。
     - 在 `wrap_tool_call` / `awrap_tool_call` 中检查工具结果：工具抛异常或返回 `ToolMessage(status="error")` / 标准错误前缀时递增计数，成功时清零；当**同一工具连续失败次数 >= `max_consecutive_tool_failures`** 时，抛出可控异常 `LoopCircuitBreakerError(tool_name, failure_count, last_error)`。
   - **中止后线程可恢复性保障（架构决策）**：
     - 无论因 `max_iterations`、`timeout` 还是 `circuit_breaker` 中止，线程在下一轮必须**100% 可继续对话**，绝不能在 Checkpointer 中留下未闭合的 `AIMessage(tool_calls=...)` 导致下次请求被模型 API 报 HTTP 400。
     - 在 `run_turn()` 的异常处理路径中执行确定性状态修复：读取当前图状态，若最后一条消息包含未配对的 `tool_calls`，通过 `graph.aupdate_state()` 补写对应的 `ToolMessage(content="[Turn stopped: <stop_reason>]")` 并追加一条包含明确停止原因与人工介入建议的 `AIMessage`，同时写入 `SessionArchive`，确保刷新页面后该停止提示依然可见。
   - **子代理保护边界（架构决策）**：
     - `LoopGuardMiddleware` 挂载在主 Agent 图上；对可写子代理（`general-purpose`、`worker`）同样挂载 `LoopGuardMiddleware`，但其触发熔断时在子代理工具边界转为结构化错误文本返回给主 Agent，由主 Agent 决定降级或上报，不直接崩溃整个父轮次。只读子代理（`researcher`、`reviewer`）由父级 `max_turn_seconds` 与 `recursion_limit` 兜底。

### 3.3 独立只读评审器（Review）

1. **`reviewer` 子代理（`luban/agent/subagents.py`）**：
   - 在 `build_default_subagents()` 中新增 `reviewer` 子代理（`mode="isolated"`，全新干净上下文，绝不继承主 Agent 的对话历史）：
     - **工具权限**：仅挂载 `_build_read_only_fs_middleware(backend)`（`ls`、`read_file`、`glob`、`grep`）+ 一个**严格只读的 `git_diff` 工具**（或受限只读 git 检查工具，仅允许 `git status --short`、`git diff`、`git log -n 10 --oneline`，禁止任何写操作或任意 Shell）。
     - **系统提示词**：基于 `docs/GEMINI_zh.md` 第 15 章模板，要求：
       - 不得为主 Agent 的决策辩护；
       - 逐项核对变更与验收标准，每条结论必须附具体文件路径/行号证据；
       - 严格区分 **阻塞性缺陷（Blocking Issues）** 与 **非阻塞优化建议（Non-blocking Suggestions）**；
       - 给出明确结论（`PASS` / `REVISE` / `UNCERTAIN`）；
       - 绝不尝试修改文件。
2. **`/review [focus]` 快捷命令（`luban/runtime/commands.py`）**：
   - 注册 `/review` 到 `SLASH_COMMANDS`（CLI 与 Web 补全菜单同步可见）。
   - 执行 `/review [focus]` 时，将其转化为明确的转发 Prompt（`forwarded_prompt`），指示主 Agent 立即调用 `reviewer` 子代理（在隔离只读上下文中）审查当前工作区的未提交变更（若有 `focus` 则聚焦该目标），并将评审结论直接呈现给用户。
   - **架构权衡（我的决策）**：通过 `reviewer` 子代理 + `/review` 命令复用现有 `deepagents` 子代理调度，无需额外维护第二套独立的 LLM 调用管道；当 `subagents_enabled=False` 时，`/review` 返回清晰提示告知用户需先在设置中启用子代理。

### 3.4 单轮可观测性（Observability）

1. **SQLite `runs` 表（`luban/storage/models.py` & `luban/storage/session_archive.py`）**：
   - 在 `archive.sqlite` 中新增 `runs` 表（向后兼容自动 `CREATE TABLE IF NOT EXISTS`）：
     ```sql
     CREATE TABLE IF NOT EXISTS runs (
         run_id TEXT PRIMARY KEY,
         thread_id TEXT NOT NULL,
         session_id TEXT,
         source TEXT NOT NULL,
         model TEXT NOT NULL,
         started_at TEXT NOT NULL,
         ended_at TEXT NOT NULL,
         latency_ms INTEGER NOT NULL,
         stop_reason TEXT NOT NULL,
         input_tokens INTEGER NOT NULL DEFAULT 0,
         output_tokens INTEGER NOT NULL DEFAULT 0,
         cache_read_tokens INTEGER NOT NULL DEFAULT 0,
         tool_calls INTEGER NOT NULL DEFAULT 0,
         error_message TEXT
     );
     CREATE INDEX IF NOT EXISTS idx_runs_thread_started ON runs(thread_id, started_at DESC);
     ```
   - `SessionArchive` 新增 `record_run(...)` 和 `list_runs(thread_id=..., limit=20)` 方法；Web 端补充只读查询接口 `GET /v1/threads/{thread_id}/runs`（架构决策：不修改已有 `messages` 表结构，实时流式回复通过 SSE `done` 直接在 `.msg-footer` 展示耗时与停止状态，历史运行轨迹可按需通过 `/runs` 查询）。
   - 严禁记录未脱敏密钥或原始敏感参数（复用 `redact_secrets` 对 `error_message` 脱敏）。
2. **运行时事件透传（`luban/runtime/events.py`、`luban/runtime/session.py`、`luban/web/server.py`）**：
   - `TurnCompleted` 扩展可选字段（带默认值，完全向后兼容现有调用方和测试）：
     - `run_id: str = ""`
     - `latency_ms: int = 0`
     - `stop_reason: str = "completed"`
     - `tool_calls: int = 0`
   - `run_turn()` 在 `finally` 阶段计算 `latency_ms`，确定 `stop_reason`，调用 `session_archive.record_run(...)`，并通过 SSE `done` 事件透传 `run_id`、`latency_ms`、`stop_reason`、`tool_calls`。
3. **Web UI 极简展示（`luban/web/static/app.js`、`composer.js`、`providers.js`）**：
   - 助手回复底部的 `.msg-footer`（悬停及最后一条可见）在时间戳旁轻量展示本轮耗时（如 `2.4s`）及非正常停止标签（如 `已熔断` / `步数上限` / `已超时`），完全遵守单色极简字体规范。
   - `composer.js` 斜杠命令列表补充 `/review`。
   - `providers.js`「运行与安全」设置页补充 `单轮最大步数`、`单轮超时（秒）`、`连续失败熔断次数` 3 个数字输入项。

---

## 4. 留给实现者决定的细节（Builder Discretion）

- `git_diff` 只读工具的具体实现位置（例如放在 `luban/tools/git_readonly_tool.py` 并通过 `ToolContext` / `workspace_dir` 约束在当前工作区执行，带 10s 超时与输出截断上限）。
- `LoopGuardMiddleware` 与 `SessionArchive` 单轮 Token 差值统计的精确提取方式（从本轮 `AIMessage.usage_metadata` 累计，避免重复读取整个会话历史）。
- 单元测试与集成测试的拆分组织方式（需覆盖：步数上限、时长超时、连续失败熔断、成功重置、`reviewer` 只读隔离、`/review` 转发、`runs` 落库与 `/v1/config` 新字段校验）。
