# 04 · 工具体系、安全防线、HITL 审批与子 Agent 委派

本文剖析 Agent 如何“既能干活又不出事”：从窄腰工具注册表（`ToolsetRegistry`）、SSRF 防护与 MCP 接入，到正则命令检测与审批策略（`ApprovalPolicy`），并重点揭秘在接入 `deepagents==0.7.41` 时踩到并彻底解决的 **两个深层框架陷阱**：
1. **`HumanInTheLoopMiddleware.after_model` 恢复重入导致 `when` 谓词重复求值陷阱**；
2. **`create_deep_agent()` 自动合成的 `general-purpose` 子 Agent 丢弃自定义安全中间件的绕过漏洞**。

---

## 1. 窄腰 `ToolsetRegistry`、SSRF 防护与 MCP

### 1.1 `ToolsetRegistry`、`check_fn` 与 `webhook_safe` 交集收口

在 [`tools/registry.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/registry.py) 中，所有业务领域工具均通过 `ToolSpec(name, toolset, description, factory, check_fn)` 注册，落实 Hermes [`toolsets.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/toolsets.py) 的“窄腰原则”：

| Toolset | 包含工具 | `check_fn` 门控 / 约束 |
| --- | --- | --- |
| `core` | `todo` | 始终可用（会话内结构化待办跟踪） |
| `learning` | `memory`、`skill_manage`、`session_search` | `memory` 受 `cfg.memory.enabled` 门控 |
| `automation` | `cronjob` | 受 `cfg.cron.enabled` 门控；通过 `CronStoreProtocol` 解耦 `cron/` |
| `web` | `web_fetch` | 按需启用 |
| `mcp` | 由 `MCPLoader` 动态加载 | 配置 `mcp_servers` 后追加 |
| `webhook_safe`（别名） | 交集收口至 `{"core", "web", "webhook_safe"}` | 强制屏蔽 `{"cronjob", "skill_manage", "memory", "session_search"}` 及一切 `extra_tools`/MCP 扩展，防不可信 Webhook 污染持久记忆/定时任务 |
| `full`（别名） | 展开为全部 5 个具体 Toolset | 除非同时指定 `webhook_safe`（此时交集策略优先） |

### 1.2 `web_fetch` 的 SSRF 多层校验

[`tools/web_tools.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/web_tools.py) 在发起真实请求前由 `validate_public_http_url()` 执行全链路防内网探测：
- 仅放行 `http` / `https` 协议，拒绝 `localhost` 与 `*.localhost`；
- 对字面 IP 与 `socket.getaddrinfo()` 解析出的全部 A / AAAA 记录逐一检测 `_is_blocked_ip()`（拦截 `is_private`、`is_loopback`、`is_link_local`、`is_multicast`、`is_reserved`、`is_unspecified`、CGNAT `100.64.0.0/10` 以及 IPv4-mapped IPv6 地址）；
- `httpx.get(..., follow_redirects=False)` 手动跟随最多 5 跳重定向，**每一跳均重新执行 `validate_public_http_url()`**，防止 `302 -> http://169.254.169.254/...` 云元数据 SSRF 绕过。

### 1.3 `MCPLoader`（基于 `langchain-mcp-adapters`）

[`tools/mcp_loader.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/mcp_loader.py) 用 [`build_mcp_connections()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/mcp_loader.py#L15-L46) 将 `HermesConfig.mcp_servers` 转换为 `MultiServerMCPClient` 所需连接配置，支持 `stdio`、`streamable_http`、`sse` 三种传输以及 `tool_name_prefix` 防冲突。当 `config.mcp_servers` 非空且 `"mcp"` 或 `"full"` 启用时，CLI（`repl.py` / `app.py` `_run_oneshot`）与 Gateway（`gateway_cmd.py`）通过 `open_mcp_tools()` 异步加载并注入主运行时 `extra_tools`（同时严格排除出 `webhook_runtime`）。

---

## 2. 安全防线：`ThreatScanner`、`DangerousCommandDetector` 与 `ApprovalPolicy`

### 2.1 `ThreatScanner` 两档规则作用域

[`security/threat_scanner.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/threat_scanner.py) 先对原文本做零宽/BiDi 控制符检测（`scan_raw=True`），随后剔除不可见字符再匹配全部语义规则（防止用 `\u200b` 拆词绕过正则）：
- **`scope="context"`**（用于 `HermesContextMiddleware`）：5 条规则，拦截指令覆盖（`prompt_injection_override`）、密钥外泄诱导（`exfiltration_directive`）、角色劫持/模板分隔符注入（`role_hijack`）、隐藏 Unicode（`hidden_unicode`）、隐蔽指令标签（`c2_instruction_tag`）。
- **`scope="strict"`**（用于 `CuratedMemoryStore` 与 `SkillManager`）：在 `context` 基础上额外叠加 5 条强规则：`credential_pattern`（API Key / 私钥块）、`ssh_persistence`（`authorized_keys`）、`shell_persistence`（`.bashrc`/crontab）、`remote_pipe_exec`（`curl | sh`）与 `remote_exfil`（`/dev/tcp/`、`nc -e`、`curl -d ... .env`）。

### 2.2 `DangerousCommandDetector` 与 Shell 规范化

[`security/command_detector.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/command_detector.py) 移植了 Hermes [`tools/approval.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/approval.py) 的危险分类检测引擎：
- **`normalize_command()`**：先执行 `unicodedata.normalize("NFKC", command)` 折叠全角/兼容字符，剥除零宽字符与 BOM，消除 POSIX 换行续行符 `\\\r?\n`（防止 `r\<newline>m -rf` 逃逸），最后折叠空白。
- **7 大危险分类**：`recursive_delete`、`remote_pipe_exec`、`destructive_disk`、`unsafe_permissions`、`git_destructive`（如 `git push --force`、`git reset --hard`）、`credential_access`（读取 `.ssh`、`/etc/shadow`、`.env`）、`system_control`（`shutdown`、`systemctl stop`、`LD_PRELOAD=`、fork bomb）。

### 2.3 `ApprovalPolicy` 的两个关键安全守卫

[`security/approval.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/approval.py) 维护三级决策（冻结 YOLO/`auto_allow` → 永久/会话白名单 → 危险命令检测）：

1. **进程导入期冻结 YOLO 标志**：`_ENV_YOLO_FROZEN` 在模块首次加载时读取并冻结环境变量 `DEEPAGENTS_HERMES_YOLO`，防止运行期被工具或子进程通过 `os.environ["DEEPAGENTS_HERMES_YOLO"]="1"` 动态提权。
2. **通配符串联操作符守卫（`_SHELL_CONTROL_RE`）**：在 `_matches_patterns()` 中，如果用户将 `"echo *"` 加入白名单，通配符在 `fnmatchcase` 匹配时必须满足命令与模式中的 Shell 控制操作符序列（`&&`、`||`、`;`、`|`、`&`、`` ` ``、`\n`、`$(`、`<(`、`>(`）完全一致，否则 `"echo ok && rm -rf /"` 绝对无法借 `"echo *"` 逃脱拦截！

---

## 3. 原生 HITL 对接与两大框架深层陷阱（必读）

`ApprovalPolicy` 根据运行模式采取两种完全不同的执行路径：
- **`prompt` 模式**（CLI / 测试）：`to_interrupt_on()` 返回 `{"execute": InterruptOnConfig(allowed_decisions=["approve", "edit", "reject"], when=self.should_interrupt, description=self.describe_command)}` 交给第 12 层 `HumanInTheLoopMiddleware`。
- **`deny_dangerous` 模式**（Gateway / Cron / `general-purpose` / `worker`）：`to_interrupt_on()` 返回 `None`，改由 [`CommandDenyMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/command_deny.py) 在 `wrap_tool_call` / `awrap_tool_call` 直接截断高危 `execute` 并返回结构化错误 `ToolMessage`，避免无人值守场景产生挂起的图状态。

### 3.1 陷阱 #1：`HumanInTheLoopMiddleware.after_model` 恢复重入导致 `when` 失效

```mermaid
sequenceDiagram
    participant Graph as "LangGraph 执行器"
    participant HITL as "HumanInTheLoopMiddleware.after_model"
    participant Policy as "ApprovalPolicy"
    participant RT as "AgentSessionRuntime"

    Graph->>HITL: "Step 1: AIMessage 含 execute('rm -rf a')"
    HITL->>Policy: "when=should_interrupt() -> True"
    HITL-->>RT: "interrupt(hitl_request) 挂起等待审批"
    RT->>RT: "用户选 approve_session!"
    Note right of RT: "危险错误写法: 此刻立刻调用 approve_for_session('rm -rf a')"
    RT->>Graph: "Command(resume={'decisions': [{'type': 'approve'}]})"
    Graph->>HITL: "LangGraph 从头重跑 after_model 节点!"
    HITL->>Policy: "再次检查 should_interrupt('rm -rf a')"
    alt 若提前写了 allowlist
        Policy-->>HITL: "返回 False (认为已允许!)"
        HITL--xGraph: "action_requests 为空/数量不匹配 -> 丢弃 resume 或抛 ValueError!"
    else 使用 PendingApproval 延迟写入
        Policy-->>HITL: "仍返回 True -> action_requests 对齐 -> interrupt() 返回 decisions"
        HITL-->>Graph: "放行工具执行; updates 流发出 after_model/tools"
        RT->>Policy: "apply_pending_approvals() 此时才写入 session/permanent allowlist!"
    end
```

**源码根因**：在 LangChain 的 `HumanInTheLoopMiddleware.after_model` 实现中，LangGraph 从 `interrupt(hitl_request)` 恢复时会**重新从函数首行开始执行 `after_model`**，在走到 `interrupt()` 之前会再次循环调用 `self._should_interrupt(tool_call, config, state, runtime)` 构造 `action_requests` 和 `interrupt_indices`。

如果 [`_decide_hitl_payload()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/_state_ops.py#L169-L232) 在组装 `Command(resume=...)` 之前就修改了 `ApprovalPolicy`，重入时 `when` 谓词就会立刻改口返回 `False`！在单工具调用时这会导致工具被直接丢弃或跳过决策消费；在**批量混合审批**（例如同一步发出两条危险命令：第 1 条选 `approve_session`、第 2 条选 `reject`）时，重入只剩下 1 个 `action_request` 却传回 2 个 `decisions`，直接触发 `ValueError: Number of human decisions (2) does not match number of hanging tool calls (1)`！

**本项目解法**：[`_state_ops.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/_state_ops.py#L136-L166) 引入 `PendingApproval(kind, command)` 数据类，仅在 `updates` 流确认 `HumanInTheLoopMiddleware.after_model` / `tools` / `model` 完成（或循环结束 `not state.interrupts`）之后，再调用 `apply_pending_approvals()` 将白名单生效（端到端验证见 [`test_runtime_hitl_batched_mixed_approve_session_and_reject`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_runtime.py#L514-L632)）。

### 3.2 陷阱 #2：`create_deep_agent()` 自动合成的 `general-purpose` 子 Agent 丢弃自定义安全中间件

检查 [`deepagents/graph.py`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents/libs/deepagents/deepagents/graph.py#L854-L918) 会发现：当调用者没有在 `subagents` 中显式传入 `name="general-purpose"` 的条目时，`create_deep_agent()` 会自动合成一个默认的 `general-purpose` 子 Agent，但它在继承父 Agent 中间件时执行的是：

```python
_gp_original_name_to_index = {m.name: i for i, m in enumerate(gp_middleware)}
_gp_inheritable = [m for m in (middleware or []) if m.name in _gp_original_name_to_index]
gp_middleware = _apply_custom_middleware(gp_middleware, _gp_inheritable)
```

**安全后果**：`_gp_original_name_to_index` 里只有 SDK 预设槽位（`FilesystemMiddleware`、`SummarizationMiddleware`、`PatchToolCallsMiddleware`、`SkillsMiddleware`、`AnthropicPromptCachingMiddleware`、`ModelRefusalMiddleware`）。父 Agent 传入的 **`CommandDenyMiddleware`（以及 `ModelFallbackMiddleware`）不在其中，会被自动合成的 `general-purpose` 子 Agent 静默丢弃！** 在 `deny_dangerous` 模式下，主 Agent 无法执行的 `rm -rf`，模型只需委派给 `task(subagent_type="general-purpose")` 即可绕过！

**本项目解法**（[`agent/subagents.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py)）：
1. **显式接管 `general-purpose`**：[`build_general_purpose_subagent()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py#L47-L84) 构造完整 `SubAgent` 传入 `subagents`，阻止 SDK 自动合成；内部显式装配 `HermesSkillsMiddleware`、可选 `_build_read_only_fs_middleware(backend)`（只读模式去掉 `execute`/`write_file`/`edit_file`）、`CommandDenyMiddleware(approval_policy)`（`deny_dangerous` 模式）、`ModelFallbackMiddleware` 与 `interrupt_on`（`prompt` 模式）。
2. **`researcher`（`mode="isolated"`）与 `_BackendAwareFilesystemMiddleware`**：只赋予只读域工具 `{"session_search", "web_fetch"}` 与只读文件工具 `["ls", "read_file", "glob", "grep"]`；当构造期 `backend=None` 时返回 [`_BackendAwareFilesystemMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py#L22-L36)（`name="FilesystemMiddleware"` 且实现 `BackendConsumer.bind_backend(backend)`），由 `create_deep_agent()` 在编译子图前延迟绑定父级 `CompositeBackend` 并原地替换默认全权限槽位。
3. **可选 `worker`（`mode="fork"`）**：遵循 DeepAgents `mode="fork"` 规范——继承父会话经 `_DeepAgentsSummarizationMiddleware._apply_event_to_messages()` 处理后的有效消息前缀与完整 System Prompt 以复用 Prompt Cache，不单独设置 `skills`，并同样继承 `CommandDenyMiddleware` 或 `interrupt_on`（端到端验证见 [`test_e2e_general_purpose_subagent_enforces_deny_dangerous`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_agent_e2e.py#L618-L768) 与 [`test_e2e_subagent_read_only_researcher_without_backend_and_fork_worker_policy`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_agent_e2e.py#L770-L919)）。
