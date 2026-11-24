# 00 · Hermes 功能全景与 DeepAgents-Hermes 复现映射表

本文是整个研究系列的总览目录：先剖析 [Hermes Agent](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent) 为什么形成了现有的架构复杂度，再界定本项目 **Plan B（完整单机 Agent 产品版）** 的工程边界与取舍，最后给出原项目模块、`src/deepagents_hermes/` 实现文件以及 `deepagents==0.7.41` 原生原语之间的 1:1 映射关系。

---

## 1. Hermes Agent 的 6 大能力域与工程痛点

在 `hermes-agent` 的设计文档 [`AGENTS.md`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/AGENTS.md) 中，明确提出了两条贯穿整个系统的架构公理：

1. **Per-conversation prompt caching is sacred（会话期前缀缓存神圣不可侵犯）**：长会话每轮都复用前缀缓存；任何在会话中途改写历史、热插拔工具集、或动态重算 System Prompt 的做法都会直接击穿缓存、成倍抬高延迟与费用。
2. **The core is a narrow waist; capability lives at the edges（核心窄腰，能力向外扩展）**：模型每增加一个核心工具，每一次 API 请求都要为它的 JSON Schema 付费；因此能力优先通过“扩展现有逻辑 → CLI + 技能 → `check_fn` 服务门控工具 → 插件 / MCP”引入，极少新增无条件核心工具。

围绕这两条公理，Hermes 演化出了 6 大核心能力域；但同时，随着功能快速堆积，原始代码也积累了显著的“上帝文件”耦合痛点：

| 能力域 | Hermes 解决的核心工程问题 | Hermes 原始参考路径（实测规模） | 原始工程痛点 |
| --- | --- | --- | --- |
| **1. 核心对话引擎与上下文工程** | 多 Provider 适配、`.git` 边界项目上下文发现、防注入扫描、Prompt Cache 标记、自动/手动压缩 | [`run_agent.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/run_agent.py) (8,163 LOC)<br>[`agent/prompt_builder.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/agent/prompt_builder.py) (2,206 LOC)<br>[`agent/prompt_caching.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/agent/prompt_caching.py) (393 LOC)<br>[`agent/context_compressor.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/agent/context_compressor.py) (6,883 LOC) | 对话循环、压缩、流式状态、环境探测高度耦合在 `AIAgent` 中，难以独立单测 |
| **2. 闭环自学习系统** | `MEMORY.md`/`USER.md` 冻结注入与漂移防护、`SKILL.md` 渐进披露与安全扫描、周期性学习反思提醒、SQLite FTS5 跨会话谱系检索 | [`tools/memory_tool.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/memory_tool.py) (1,240 LOC)<br>[`tools/skill_manager_tool.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/skill_manager_tool.py) (1,781 LOC)<br>[`tools/session_search_tool.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/session_search_tool.py) (1,161 LOC)<br>[`hermes_state.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/hermes_state.py) (9,691 LOC) + [`hermes_state_search.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/hermes_state_search.py) (2,230 LOC) | `hermes_state.py` 既管运行状态又管 FTS5 检索与导出，跨模块边界极重 |
| **3. 工具体系、安全、HITL 与子 Agent** | 窄腰 Toolset、MCP 接入、危险命令正则与白名单、交互审批 vs 非交互拒绝、子 Agent 隔离委派 | [`toolsets.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/toolsets.py) (1,004 LOC)<br>[`tools/registry.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/registry.py) (956 LOC)<br>[`tools/approval.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/approval.py) (4,380 LOC)<br>[`tools/mcp_tool.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/mcp_tool.py) (7,230 LOC)<br>[`tools/delegate_tool.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/delegate_tool.py) (3,931 LOC) | 审批状态大量依赖全局 `contextvars` 与终端交互回调，难以无侵入接入异步图引擎 |
| **4. 多 Profile 配置与安全日志** | 独立 Profile 岛屿（不隐式继承）、`.env` 密钥与 `config.yaml` 分离、日志密钥脱敏 | [`hermes_constants.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/hermes_constants.py) (1,481 LOC)<br>[`hermes_cli/profiles.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/hermes_cli/profiles.py) (2,262 LOC)<br>[`hermes_cli/config.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/hermes_cli/config.py) (5,434 LOC)<br>[`hermes_logging.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/hermes_logging.py) (800 LOC) | 历史迁移与多发行版兼容逻辑占去大半篇幅，核心机制被掩盖 |
| **5. 交互式 CLI 与运行时控制** | 流式输出、共享斜杠命令（`/new`、`/compress`、`/undo`、`/retry`、`/<skill>`）、中断取消 | [`cli.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/cli.py) (18,485 LOC) | REPL 渲染、命令分发、快捷键、TUI 补丁全部挤在同一超大文件中 |
| **6. Cron 调度与多通道 Gateway** | 定时自治执行与故障单行摘要、`platform:chat_id` 串行会话路由、`/stop` 中断、Webhook 隔离 | [`cron/scheduler.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/cron/scheduler.py) (4,419 LOC)<br>[`cron/jobs.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/cron/jobs.py) (2,746 LOC)<br>[`gateway/run.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/gateway/run.py) (26,986 LOC)<br>[`gateway/session.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/gateway/session.py) (3,490 LOC) | Gateway 单文件接近 2.7 万行，平台细节与路由调度内核交织 |

---

## 2. Plan B Scope 边界与工程取舍

为了让研究者聚焦于 **“个人 Agent 的核心工程骨架”** 而非第三方平台 SDK 胶水代码，本项目严格采用 **Plan B（完整单机 Agent 产品版）**：

```mermaid
flowchart LR
    subgraph Included["Plan B 完整复现范围"]
        direction TB
        C1["核心引擎: create_deep_agent 14层栈 + Prompt Cache 冻结 + 压缩"]
        C2["闭环学习: MEMORY/USER + SKILL.md + LearningNudge + FTS5 召回"]
        C3["安全与委派: ThreatScanner + DangerousCommandDetector + HITL + SubAgents + MCP"]
        C4["运行时与表面: 双轨 SQLite + /undo /retry + CLI + Cron + HTTP/Loopback/Telegram"]
    end
    subgraph Excluded["刻意剪裁的周边扩展"]
        direction TB
        X1["20+ IM 平台重型 SDK（飞书/企微/钉钉/WhatsApp/Matrix 等）"]
        X2["多模态重工具（Playwright 浏览器/文生图/TTS/GUI Computer Use）"]
        X3["桌面端与前端壳（Electron / React Ink TUI / Web SPA / ACP）"]
        X4["计费与发行脚本（Nous Portal OAuth / Termux / 安装迁移器）"]
    end
```

关键工程取舍原则：

- **只抽象通道协议，不堆砌平台 SDK**：[`gateway/protocol.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/protocol.py) 定义极简 `ChannelAdapter`（`start`、`stop`、`send`），用 [`HttpWebhookAdapter`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/adapters/http_webhook.py)（真实 FastAPI + SSE + Bearer 鉴权 + 受限 Webhook）、[`LoopbackAdapter`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/adapters/loopback.py)（本地测试/Cron 投递）与 [`TelegramAdapter`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/adapters/telegram_example.py)（长轮询扩展样板）证明协议可扩展性。
- **单机分层替代独立 Daemon IPC**：所有表面（CLI / Cron / Gateway）共用 [`AgentSessionRuntime`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/session.py)，避免过早引入跨进程 RPC 噪音，便于在测试与 IDE 中单进程断点跟踪 LangGraph 图执行。
- **尽量使用 DeepAgents 原生原语**：文件操作与 Shell 执行由 `CompositeBackend` + `LocalShellBackend` 承担；总结压缩基于 `SummarizationMiddleware` 的 `_summarization_event`；审批挂起基于 `HumanInTheLoopMiddleware` 与 `InterruptOnConfig(when=...)`；不另起平行 Agent 循环。

---

## 3. Hermes → DeepAgents-Hermes 1:1 映射总表

| 领域 | Hermes 原机制 / 源码 | 本项目模块与关键符号 | DeepAgents `0.7.41` / LangGraph 原语 |
| --- | --- | --- | --- |
| **Profile 与路径** | `hermes_constants.py`、`hermes_cli/profiles.py` | [`config/paths.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/paths.py): `HermesPaths`、`resolve_paths`、`create_profile` | 纯基础层，被 `CompositeBackend` 与 `checkpointer` 消费 |
| **配置与脱敏日志** | `hermes_cli/config.py`、`hermes_logging.py` | [`config/schema.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/schema.py): `HermesConfig`；[`config/loader.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/loader.py): `load_env_secrets`、`redact_secrets`；[`config/logging.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/logging.py): `SecretRedactingFormatter` | Pydantic v2 + `python-dotenv` + 原子写 `os.replace` |
| **模型与 Fallback** | `run_agent.py` 多 Provider 与 Fallback | [`agent/models.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/models.py): `create_chat_model`、`unwrap_chat_model`、`ModelFactory` | `init_chat_model` + `ModelFallbackMiddleware` |
| **存储与虚拟路径** | 宿主机工作区 + `$HERMES_HOME` | [`agent/backend.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/backend.py): `build_hermes_backend`、`mount_extra_skill_dirs` | `CompositeBackend` + `LocalShellBackend` + `FilesystemBackend` + `FilesystemPermission` |
| **上下文冻结与扫描** | `agent/prompt_builder.py`、`agent/prompt_caching.py` | [`middleware/context.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/context.py): `HermesContextMiddleware`、`HermesContextState`；[`security/threat_scanner.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/threat_scanner.py): `ThreatScanner` | `AgentMiddleware` + `PrivateStateAttr` + `_LazyAnthropicPromptCachingMiddleware` |
| **上下文压缩** | `agent/context_compressor.py` (会话轮换) | [`runtime/_state_ops.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/_state_ops.py): `compress_thread_on_graph` | `_DeepAgentsSummarizationMiddleware` 原地 `_summarization_event` |
| **策展双层记忆** | `tools/memory_tool.py` (`MemoryStore`) | [`memory/store.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/memory/store.py): `CuratedMemoryStore`；[`middleware/memory.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/memory.py): `HermesMemoryMiddleware`；[`tools/memory_tool.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/memory_tool.py): `create_memory_tool` | 自定义 `AgentMiddleware` + `PrivateStateAttr`（刻意不传 `create_deep_agent(memory=...)`） |
| **自进化技能** | `tools/skill_manager_tool.py`、`agent/skill_commands.py` | [`skills/manager.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/skills/manager.py): `SkillManager`；[`middleware/skills.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/skills.py): `HermesSkillsMiddleware`；[`tools/skill_manage_tool.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/skill_manage_tool.py) | 继承 `SkillsMiddleware` 并以 `.name = "SkillsMiddleware"` 原地替换 + `pinned_skills` 机制 |
| **学习反思提醒** | `run_agent.py` 周期性反思 nudging | [`middleware/learning_nudge.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/learning_nudge.py): `LearningNudgeMiddleware` | `after_model` 统计 + `wrap_model_call` `request.override(messages=...)` 瞬态搭便车 |
| **跨会话 FTS5 检索** | `hermes_state.py` + `hermes_state_search.py` + `tools/session_search_tool.py` | [`storage/session_archive.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/session_archive.py): `SessionArchive`；[`middleware/session_archive.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/session_archive.py): `SessionArchiveMiddleware`；[`tools/session_search_tool.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/session_search_tool.py) | SQLite FTS5 `unicode61` 独立归档库（与 `AsyncSqliteSaver` 双轨并行） |
| **窄腰工具集与 MCP** | `toolsets.py`、`tools/registry.py`、`tools/mcp_tool.py`、`tools/web_tools.py` | [`tools/registry.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/registry.py): `ToolsetRegistry`；[`tools/mcp_loader.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/mcp_loader.py): `MCPLoader`；[`tools/web_tools.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/web_tools.py) | `BaseTool` + `langchain-mcp-adapters` (`MultiServerMCPClient`) |
| **安全检测与审批** | `tools/approval.py` (`detect_hardline_command` 等) | [`security/command_detector.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/command_detector.py): `DangerousCommandDetector`；[`security/approval.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/approval.py): `ApprovalPolicy`；[`middleware/command_deny.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/command_deny.py): `CommandDenyMiddleware` | `HumanInTheLoopMiddleware` + `InterruptOnConfig(when=...)` + `Command(resume=...)` |
| **子 Agent 委派** | `tools/delegate_tool.py` | [`agent/subagents.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py): `build_general_purpose_subagent`、`build_default_subagents`、`_BackendAwareFilesystemMiddleware` | `SubAgentMiddleware` (`mode="isolated"` / `mode="fork"`、`BackendConsumer`) |
| **运行时与时间旅行** | `run_agent.py` + `cli.py` 命令分发 | [`runtime/session.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/session.py): `AgentSessionRuntime`；[`runtime/commands.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/commands.py)；[`runtime/_state_ops.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/_state_ops.py) | `AsyncSqliteSaver` + `aget_state_history()` + `aupdate_state(as_node=...)` |
| **Cron 与 Gateway** | `cron/scheduler.py`、`cron/jobs.py`、`gateway/run.py`、`gateway/session.py` | [`cron/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cron/scheduler.py): `CronStore`、`CronScheduler`；[`gateway/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/host.py): `GatewayHost`、`SessionRouter`、Adapters | 单事件循环异步调度 + FastAPI + Uvicorn + `fcntl.flock` |

---

## 4. Profile 隔离与基础配置层设计要点

在多用途个人 Agent 中，“开发/个人/测试环境共用一套记忆与技能”会造成记忆污染和密钥风险。`config/` 层严格复现了 Hermes 的**岛屿式 Profile 隔离**（参考 [`hermes-agent/AGENTS.md`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/AGENTS.md#L147-L154)）：

1. **互不隐式继承**：[`resolve_paths`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/paths.py#L96-L102) 将默认 Profile 解析至 `$DEEPAGENTS_HERMES_HOME`（默认 `~/.deepagents-hermes`），命名 Profile 解析至 `$DEEPAGENTS_HERMES_HOME/profiles/<name>`。仅在创建时支持 [`create_profile(..., clone_from=...)`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/paths.py#L120-L150) 显式拷贝 `config.yaml`、`SOUL.md` 与 `skills/`，运行时绝不回退读取 `default`。
2. **配置与密钥严格物理分离**：
   - [`_validate_non_secret_key`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/loader.py#L31-L42) 拒绝将含 `api_key`、`secret`、`token`、`password` 的字段写入 `config.yaml`（仅允许 `*_env` 环境变量引用名，如 `gateway.bearer_token_env`）。
   - [`load_env_secrets`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/loader.py#L87-L92) 仅解析 `.env` 文件字典而**不直接污染 `os.environ`**；CLI 启动时由 [`apply_env_secrets`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cli/commands/__init__.py#L29-L35) 按“不覆盖进程已有环境变量”原则按需注入。
3. **全路径日志与 CLI 脱敏**：[`SecretRedactingFormatter`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/logging.py#L31-L55) 不仅覆盖 `format()`，还重写 `formatException()` 与 `formatStack()`，确保异常栈中的 `.env` 密钥及 `sk-*`/`ghp_*`/`Bearer ...` 模式在进入 `agent.log`、`errors.log`、`gateway.log` 前已被替换为 `[REDACTED]`。对应验证见 [`tests/unit/test_config.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/unit/test_config.py)。
