# DeepAgents-Hermes 设计规格书

- **日期**：2026-11-23
- **目标工作区**：`/home/liuhongyuan/workspace/experiments/deepagents_hermes`
- **参考源码**：
  - Hermes Agent：`/home/liuhongyuan/workspace/opensource/agents/hermes-agent`
  - DeepAgents SDK：`/home/liuhongyuan/workspace/opensource/agents/deepagents`（当前 `.venv` 已安装 `deepagents==0.7.41`）

---

## 1. 意图与背景（Why）

本项目不是要盲目克隆一个功能堆砌的 Hermes 副本，而是一个**面向 Agent 开发者的深度研究与工程复现项目**：

1. **吃透成熟 Agent 产品的工程细节**：[hermes-agent](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent) 具备完整且经过实战打磨的个人 Agent 产品机制（会话期 System Prompt 冻结保缓存、策展式双层记忆、渐进披露与自进化技能、FTS5 跨会话谱系检索、危险命令审批、多 Profile 隔离、Cron 定时自治、多通道 Gateway），但其原始代码存在大量巨型文件（`run_agent.py` ~12k 行、`cli.py` ~11k 行、`hermes_state.py` ~433KB）和历史耦合。
2. **深度掌握 DeepAgents SDK 的核心扩展机制**：通过将 Hermes 的各项成熟机制“翻译”为 `deepagents==0.7.41` 的原生扩展原语（自定义 `AgentMiddleware` 栈与私有状态、`CompositeBackend` 虚拟路径路由、`SkillsMiddleware` + 技能自管理、`HumanInTheLoopMiddleware` 条件式 `InterruptOnConfig(when=...)`、`SubAgentMiddleware`、`SummarizationMiddleware`、LangGraph `AsyncSqliteSaver` 检查点），在真实产品架构中验证并理解框架边界。
3. **以“清晰代码 + 深度实现解析文档”作为双核心交付物**：既交付模块边界明确、可运行、高测试覆盖的代码库，也交付系统化的架构与实现解析文档（`docs/`），明确说明每个机制“Hermes 为什么这样设计”以及“在 DeepAgents 中如何落地”。

---

## 2. 目标、非目标与反目标

### 2.1 目标（Goals）

范围锁定为 **B 方案（完整单机 Agent 产品版）**：

1. **核心对话引擎与上下文工程**：
   - 基于 `create_deep_agent()` 组装主 Agent 与子 Agent，保持会话期 System Prompt 字节级稳定（保护 Provider Prompt Cache）。
   - 自动发现与加载 `SOUL.md`、`.hermes.md`/`HERMES.md`、`AGENTS.md`，注入前执行 Prompt Injection 威胁扫描。
   - 接入上下文自动压缩、手动 `/compress`、大工具输出 offload 与模型 Fallback 配置。
2. **闭环自学习系统**：
   - **策展记忆（Curated Memory）**：`MEMORY.md`（Agent 笔记）+ `USER.md`（用户画像），字符上限、`§` 条目分隔、子串定位 `add`/`replace`/`remove`、原子写与文件锁、外部编辑漂移检测与 `.bak` 备份、单轮失败上限、**写盘即时持久化但会话内不改 System Prompt 快照**。
   - **自进化技能（Self-Evolving Skills）**：复用 SDK `SkillsMiddleware` 实现渐进式披露与 `/skill-name` pin 注入，配套 `skill_manage` 工具实现 `create`/`edit`/`patch`/`delete`/`write_file`/`remove_file` 与安全扫描。
   - **学习反思提示（Learning Nudge）**：基于 `LearningNudgeMiddleware` 监控复杂工具调用轮次，按阈值提醒 Agent 沉淀记忆或技能。
   - **跨会话 FTS5 召回（`session_search`）**：独立 SQLite FTS5 归档库，支持 `discover`（BM25 + 压缩谱系去重 + Cron 会话降权 + 首尾 Bookends）、`scroll`（锚点 ±N 窗口滚动）、`browse`（近期会话浏览），零 LLM 成本。
3. **工具体系、安全审批、子 Agent 与 MCP**：
   - 可组合 `Toolset` 抽象与 `check_fn` 按需门控（窄腰原则，不用的工具不进模型 schema）。
   - 危险命令正则检测 + 会话级/永久白名单 + DeepAgents `InterruptOnConfig(when=...)` 原生 HITL 挂起与 `Command(resume=...)` 审批恢复。
   - 内置隔离/Fork 子 Agent 委派配置。
   - 基于 `langchain-mcp-adapters` 加载 `config.yaml` 中声明的 MCP Server 工具。
4. **多 Profile 配置与交互式 CLI**：
   - Profile 隔离目录（默认 `~/.deepagents-hermes`，可通过 `HERMES_HOME` 或 `--profile` 切换）；`config.yaml` 仅放行为配置，`.env` 仅放密钥。
   - 基于 `click` 的交互式 REPL（`dhermes chat`）与管理子命令（`run`、`profile`、`config`、`tools`、`skills`、`sessions`、`cron`、`gateway`），支持 `/new`、`/model`、`/personality`、`/skills`、`/<skill-name>`、`/compress`、`/usage`、`/undo`、`/retry`、`/help` 及中断控制。
5. **常驻 Cron 调度与轻量 Gateway 宿主机**：
   - `cronjob` 工具 + `CronScheduler`（`croniter` 调度、`fcntl` 跨进程 tick 锁、隔离会话执行、`source="cron"` 标记、失败摘要与结果投递）。
   - 统一 `ChannelAdapter` 协议与 `SessionRouter`（按 `(platform, chat_id)` 映射稳定 `thread_id` 与每会话并发锁），内置 **FastAPI HTTP/Webhook 适配器** 与 **Loopback 本地测试适配器**，并提供一个清晰的 Telegram 扩展参考示例。
6. **研究级架构与实现文档（`docs/`）**：
   - 6 篇专题文档，逐模块对照 Hermes 原实现与 DeepAgents 实现细节，含架构图、时序图与关键源码索引。

### 2.2 非目标（Non-Goals）

- 不移植 Hermes 的 20+ IM 平台具体 SDK（微信、钉钉、飞书、QQ、WhatsApp、Signal、Matrix、BlueBubbles、Home Assistant 等）。
- 不移植浏览器自动化（Playwright/Camofox）、图像/视频生成、视觉分析、TTS/语音唤醒、桌面 GUI Computer Use。
- 不移植 Electron 桌面端、React Ink TUI、Web SPA 前端、ACP 协议服务、Kanban 多 Agent 看板。
- 不移植 Nous Portal OAuth/计费系统、OpenClaw 迁移工具、Windows/Termux 打包安装脚本。
- 不实现多租户隔离安全边界（定位为单机开发/个人 Agent 运行时）。

### 2.3 反目标（Anti-Goals）

- **拒绝巨型单文件**：任何核心业务模块都应保持单一职责，避免超过 ~400–500 行的上帝文件。
- **拒绝破坏 Prompt Cache**：禁止在会话中途修改 System Prompt、动态热插拔主对话已冻结的记忆快照或无故重排工具 schema。
- **拒绝绕开 DeepAgents 重复造轮子**：凡是 SDK 已内置的机制（文件/Shell 工具、Skills 披露、自动摘要压缩、HITL 中断、SubAgent 委派、Checkpointer），一律基于 SDK 组合或扩展，不另起炉灶写平行循环。
- **拒绝密钥泄漏**：禁止将 API Key / Token 写入 `config.yaml`、记忆文件、日志或会话归档。
- **拒绝敷衍文档**：`docs/` 必须与真实代码模块和函数名一一对应，讲透“为什么”和“取舍”，而非空泛介绍。

---

## 3. 约束与运行环境

- **Python 与依赖约束**：工作区 `.venv`（Python 3.13）已预装全部核心依赖，实现**不引入额外必须联网安装的第三方包**：
  - 框架：`deepagents==0.7.41`、`langchain==1.5.2`、`langgraph==1.2.24`
  - 模型：`langchain-openai==1.8.5`、`langchain-anthropic==1.7.12`、`langchain-google-genai==4.5.2`
  - 持久化：`langgraph-checkpoint-sqlite==3.1.3`、`aiosqlite==0.22.1`
  - MCP：`langchain-mcp-adapters==0.3.2`、`mcp==1.30.0`
  - 服务与 CLI：`click==8.5.1`、`fastapi==0.165.0`、`uvicorn==0.54.0`、`httpx==0.28.1`、`croniter==6.2.4`
  - 配置与质量：`pydantic==2.14.4`、`pydantic-settings==2.16.3`、`PyYAML==6.0.3`、`python-dotenv==1.2.4`、`pytest==9.2.0`、`ruff==0.17.6`
- **无密钥可验证**：所有单元与端到端集成测试必须使用确定性 Fake/Scripted `BaseChatModel` + 临时 `HERMES_HOME` 在离线状态下全量通过；真实 LLM 仅在用户主动运行或手动冒烟测试时调用。
- **代码规范**：全量类型标注（Python 3.11+ 现代语法）、`ruff` lint + format 通过、模块间严格单向分层依赖（禁止循环导入）。

---

## 4. 方案比选与选定结论

在进入设计前评估了三种架构路线：

| 方案 | 核心思路 | 优点 | 缺点 / 权衡 |
| --- | --- | --- | --- |
| **方案 1：DeepAgents-Native 中间件融合架构（已选定）** | 以 `create_deep_agent()` 为核心装配边界，将 Hermes 的上下文冻结、策展记忆、学习反思、会话归档、危险命令审批分别落地为自定义 `AgentMiddleware`、`CompositeBackend` 路由与原生 `InterruptOnConfig(when=...)`；单进程分层承载 CLI / Cron / Gateway。 | 深度覆盖 DeepAgents 全部核心扩展点；避免重复造轮子；单进程易断点调试，兼顾架构清晰度与学习价值。 | `/undo`、审批恢复、记忆冻结等机制需按 LangGraph State / Checkpointer 语义重新建模，而非照搬命令式消息数组操作。 |
| **方案 2：薄适配外壳 + Hermes 独立内核** | 按 Hermes 原样用普通 Python 模块写完 Prompt/Memory/Skills/Approval/Loop，仅把 `create_deep_agent()` 当作带工具的 LLM 执行器，几乎不写自定义 Middleware。 | 与 Hermes 原源码 1:1 直观对照，上手成本低。 | 绕开了 DeepAgents 最精华的 Middleware 生命周期、私有状态、Backend 组合和 HITL 中断体系，达不到深入研究框架的目的。 |
| **方案 3：Daemon-First 常驻宿主机（类 Talon）** | 先构建常驻异步 Daemon 管理 Agent/Cron/Gateway/MCP，CLI 作为客户端通过 WebSocket/HTTP 连接 Daemon。 | 多端天然共享同一后台进程与连接池，贴近多端生产架构。 | 引入 IPC/守护进程管理/断线重连复杂度，分散对 Agent 核心与 DeepAgents SDK 的学习注意力。 |

**选定方案 1 的原因**：它最契合“通过复现成熟 Agent 产品来吃透 DeepAgents 框架”的目标，且分层清晰、无多余进程通信噪音，未来如需演进为方案 3，只需在 `runtime/` 之上补一层远程传输协议即可。

---

## 5. 系统分层与代码组织结构

### 5.1 严格单向分层架构

```mermaid
flowchart TD
    Surfaces["Surfaces Layer: cli/ | cron/ | gateway/"] --> Runtime["Runtime Layer: runtime/ (SessionRuntime, Events, SlashCommands, HITL Resume)"]
    Runtime --> Agent["Agent Assembly Layer: agent/ (Factory, BackendFactory, ModelFactory, SubAgents)"]
    Agent --> Ext["DeepAgents Extensions: middleware/ | tools/"]
    Ext --> Domain["Domain Services: memory/ | skills/ | security/ | storage/"]
    Domain --> Config["Foundation: config/ (Paths, Profiles, Settings, Logging)"]
    Agent --> SDK["DeepAgents SDK (create_deep_agent, CompositeBackend, SkillsMiddleware, HITL, Summarization)"]
    SDK --> LG["LangChain & LangGraph (AsyncSqliteSaver, BaseChatModel, AgentMiddleware)"]
```

**分层依赖规则**：上层可依赖下层，**严禁下层反向 import 上层**；`domain` 层（`memory/`、`skills/`、`security/`、`storage/`）完全不依赖 `cli/`、`gateway/`、`cron/`，甚至不强绑定 LangGraph 运行时，便于独立单测与阅读。

### 5.2 仓库目录规划

```text
deepagents_hermes/
├── pyproject.toml                       # 包元数据、入口点 dhermes、ruff/pytest 配置
├── README.md                            # 项目总览、快速启动与学习阅读路径
├── docs/                                # 研究型架构与实现解析文档（核心交付物）
│   ├── 00-hermes-feature-map.md         # Hermes 功能全景与本项目复现映射表
│   ├── 01-architecture-and-sdk-mapping.md
│   ├── 02-context-and-prompt-cache.md
│   ├── 03-closed-learning-loop.md
│   ├── 04-tools-security-hitl-subagents.md
│   ├── 05-runtime-cli-cron-gateway.md
│   └── superpowers/specs/               # 本设计规格书与后续实施计划
├── src/deepagents_hermes/
│   ├── __init__.py
│   ├── __main__.py                      # python -m deepagents_hermes
│   ├── config/
│   │   ├── paths.py                     # Profile 感知路径解析（HERMES_HOME / profiles）
│   │   ├── schema.py                    # Pydantic 配置模型（Model/Memory/Skills/Security/Cron/Gateway/MCP）
│   │   ├── loader.py                    # config.yaml 与 .env 分离加载、配置读写、密钥脱敏
│   │   └── logging.py                   # Profile 感知日志初始化（agent.log / errors.log / gateway.log）
│   ├── security/
│   │   ├── threat_scanner.py            # Prompt Injection / 外泄模式扫描（context / strict 两档作用域）
│   │   ├── command_detector.py          # 危险 Shell 命令正则识别引擎
│   │   └── approval.py                  # ApprovalPolicy（会话/永久白名单 + InterruptOnConfig 适配器）
│   ├── storage/
│   │   ├── checkpointer.py              # AsyncSqliteSaver 生命周期管理（checkpoints.sqlite）
│   │   └── session_archive.py           # SQLite + FTS5 会话归档与谱系/窗口检索引擎
│   ├── memory/
│   │   ├── store.py                     # CuratedMemoryStore（MEMORY.md + USER.md, § 分隔, 漂移保护, 冻结快照）
│   │   └── formatter.py                 # System Prompt 记忆块渲染与引导词
│   ├── skills/
│   │   ├── manager.py                   # SkillManager（create/edit/patch/delete/supporting files + 安全扫描）
│   │   └── defaults/                    # 随包附带的少量示范内置技能（如 skill-creator）
│   ├── tools/
│   │   ├── registry.py                  # ToolSpec、check_fn 门控与可组合 ToolsetRegistry
│   │   ├── memory_tool.py               # memory(action=add|replace|remove, target=memory|user, ...)
│   │   ├── skill_manage_tool.py         # skill_manage(action=create|edit|patch|delete|write_file|remove_file, ...)
│   │   ├── session_search_tool.py       # session_search(query | session_id+around_message_id | browse)
│   │   ├── todo_tool.py                 # todo 任务规划工具
│   │   ├── cron_tool.py                 # cronjob 管理工具（供 Agent 自然语言建/改/查/删定时任务）
│   │   ├── web_tools.py                 # 轻量 web_fetch 工具（受 URL 安全校验保护）
│   │   └── mcp_loader.py                # 基于 langchain-mcp-adapters 的 MCP 工具异步加载器
│   ├── middleware/
│   │   ├── context.py                   # HermesContextMiddleware（冻结上下文文件 + 威胁扫描）
│   │   ├── memory.py                    # HermesMemoryMiddleware（冻结双层记忆快照注入）
│   │   ├── skills.py                    # HermesSkillsMiddleware（替换内置 SkillsMiddleware，保缓存且支持同会话 pin 新技能）
│   │   ├── learning_nudge.py            # LearningNudgeMiddleware（下轮搭便车瞬态自学习反思提醒）
│   │   └── session_archive.py           # SessionArchiveMiddleware（每轮归档到 FTS5 + 压缩分段谱系 + 用量统计）
│   ├── agent/
│   │   ├── models.py                    # ModelFactory（init_chat_model + base_url + fallback）
│   │   ├── backend.py                   # CompositeBackend 装配（workspace + /memories/ + /skills/）
│   │   ├── subagents.py                 # 隔离型与 Fork 型 SubAgent 声明构建器
│   │   └── factory.py                   # build_hermes_agent() —— 组装 create_deep_agent()
│   ├── runtime/
│   │   ├── events.py                    # 统一流式事件协议（TextDelta / ToolStart / ToolEnd / Interrupt / TurnDone）
│   │   ├── commands.py                  # 共享斜杠命令处理器（/new /model /skills /compress /usage /undo /retry 等）
│   │   └── session.py                   # AgentSessionRuntime（会话调度、HITL Resume、取消中断、Checkpoint 回退）
│   ├── cron/
│   │   ├── store.py                     # CronJob 模型与持久化（cron/jobs.json + 执行日志目录）
│   │   ├── delivery.py                  # 执行结果投递与失败单行摘要格式化
│   │   └── scheduler.py                 # CronScheduler（fcntl tick 锁 + croniter + 隔离 Agent 执行）
│   ├── gateway/
│   │   ├── protocol.py                  # ChannelAdapter 协议、IncomingMessage / OutgoingMessage
│   │   ├── router.py                    # SessionRouter（platform+chat_id -> thread_id，每会话异步串行锁）
│   │   ├── host.py                      # GatewayHost（统一托管多适配器 + 可选内嵌 CronScheduler）
│   │   └── adapters/
│   │       ├── http_webhook.py          # FastAPI HTTP/Webhook 适配器
│   │       ├── loopback.py              # 本地内存/队列适配器（用于测试与嵌入式调用）
│   │       └── telegram_example.py      # 轻量 Telegram Bot API 适配器参考实现（可选启用）
│   └── cli/
│       ├── app.py                       # click 根命令与子命令注册
│       ├── repl.py                      # 交互式聊天循环（流式渲染 + HITL 交互审批 + Ctrl+C 中断）
│       └── commands/                    # profile / config / tools / skills / sessions / cron / gateway 子命令
└── tests/
    ├── conftest.py                      # ScriptedFakeChatModel + 临时 HERMES_HOME fixture
    ├── unit/                            # 各领域模块与 Middleware 单元测试
    └── integration/                     # 完整 create_deep_agent 端到端闭环测试（学习闭环/HITL/Undo/Cron/Gateway）
```

---

## 6. 核心子系统详细设计

### 6.1 Profile 隔离与配置管理（`config/`）

对应 Hermes 的 `hermes_constants.py`、`hermes_cli/config.py`、`hermes_cli/profiles.py`。

- **目录布局**（默认根 `~/.deepagents-hermes`，可由环境变量 `DEEPAGENTS_HERMES_HOME` 或 `--profile <name>` 指定）：
  ```text
  $HERMES_HOME/
  ├── config.yaml            # 所有行为配置（绝不存密钥）
  ├── .env                   # 仅存 API Key / Token（权限 0600）
  ├── SOUL.md                # 可选人格/灵魂指令文件
  ├── memories/
  │   ├── MEMORY.md          # Agent 策展笔记
  │   └── USER.md            # 用户画像
  ├── skills/                # Agent 自创建与用户自定义技能（每个技能一个子目录含 SKILL.md）
  ├── state/
  │   ├── checkpoints.sqlite # LangGraph 图状态检查点
  │   └── archive.sqlite     # FTS5 对话全文归档库
  ├── cron/
  │   ├── jobs.json          # 定时任务定义
  │   ├── .tick.lock         # 跨进程 tick 文件锁
  │   └── outputs/           # 定时任务执行完整输出
  └── logs/
      ├── agent.log
      ├── errors.log
      └── gateway.log
  ```
- **Profile 隔离原则**（沿用 Hermes 设计意图）：每个 Profile 是独立目录（`$BASE/profiles/<name>`），互不隐式继承；新建 Profile 时可通过 `--clone <src>` 显式拷贝基础配置。
- **配置模型（`HermesConfig`）**：使用 Pydantic v2 分组建模：`model`（主模型、fallback 列表、自定义 `base_url`、温度/推理参数）、`context`（压缩触发阈值、最大上下文文件大小）、`memory`（`memory_char_limit=2200`、`user_char_limit=1375`）、`skills`（额外目录、禁用列表、`guard_agent_created`）、`learning`（`nudge_interval_turns`、`nudge_min_tool_calls`）、`security`（`approval_mode: prompt|auto_allow|deny_dangerous`、永久白名单命令模式列表、`yolo_mode` 仅进程启动时冻结读取）、`toolsets`（启用集合）、`mcp_servers`（stdio / streamable-http 声明）、`cron`（tick 周期、默认投递目标）、`gateway`（HTTP host/port、Bearer token env 名）。

### 6.2 Backend 组合与双轨存储架构（`agent/backend.py`, `storage/`）

#### CompositeBackend 虚拟路径路由
利用 `deepagents.backends.CompositeBackend` 将不同信任边界与存储位置统一在一个 `BackendProtocol` 之下：
- **默认路由（工作区）**：`LocalShellBackend(root_dir=workspace_dir, virtual_mode=True, timeout=cfg.shell_timeout, inherit_env=False)`。
  - **关键 SDK 细节**：经实测确认，`deepagents==0.7.41` 的 `FilesystemMiddleware.supports_execution()` 对 `CompositeBackend` 会检查 `isinstance(backend.default, SandboxBackendProtocol)`，因此把 `LocalShellBackend` 放在 `default` 即可让模型原生拥有 `execute`、`ls`、`read_file`、`write_file`、`edit_file`、`glob`、`grep` 工具；同时 `virtual_mode=True` 在文件工具层阻断工作区外路径穿越。
  - **重要安全约束记录**（亦写入文档）：`deepagents` 明确规定对带 `execute` 的 `CompositeBackend`，`FilesystemPermission` 规则只能作用于路由子目录（如 `/memories/**`、`/skills/**`），不能假装限制默认工作区（因为 shell 命令可绕过文件工具权限）；对命令执行的控制交由 `HumanInTheLoopMiddleware`（见 6.6 节）。
- **记忆路由 `/memories/`**：`FilesystemBackend(root_dir=paths.memories_dir, virtual_mode=True)`，并在 `permissions` 中限制文件工具对 `/memories/**` 设为只读或拒绝直接 `write_file`/`edit_file`（强制 Agent 通过带漂移检测、字符预算与威胁扫描的 `memory` 工具写入，避免绕过安全策略）。
- **技能路由 `/skills/`**：`FilesystemBackend(root_dir=paths.skills_dir, virtual_mode=True)`，供 `SkillsMiddleware` 直接读取 `SKILL.md` 及附属文件，且同样限制直接文件覆盖，引导 Agent 使用带校验和扫描的 `skill_manage` 工具修改技能。
- **内置技能路由 `/builtin-skills/`**：`FilesystemBackend(root_dir=package_defaults_skills_dir, virtual_mode=True)`，挂载为只读基础层，用户 `/skills/` 在 `SkillsMiddleware` 的 `sources` 列表中排在后面，天然遵循 DeepAgents“后加载覆盖先加载”的分层规则。

#### 双轨持久化设计（为什么需要两套 SQLite）
这是本设计的一个重要架构亮点，也是深入对比 Hermes 与 DeepAgents 的关键切入点：
1. **运行时图检查点（`checkpoints.sqlite` via `AsyncSqliteSaver`）**：
   - 归 LangGraph 管辖，存储完整的消息 `DeltaChannel`、Middleware 私有状态（冻结的上下文/记忆快照、`skills_metadata`、摘要事件）、以及 HITL `interrupt()` 挂起点。
   - 天然支撑会话断点恢复、审批后 `Command(resume=...)` 续跑、以及 `/undo` & `/retry` 时间旅行回退。
2. **长期会话归档库（`archive.sqlite` via `SessionArchive`）**：
   - 归业务层管辖，包含 `sessions`、`messages` 和 `messages_fts`（SQLite FTS5 虚拟表，使用 `unicode61` tokenizer）。
   - **[架构师决断]** 解耦 `session_id`（逻辑归档分段 ID）与 `thread_id`（LangGraph 检查点线程 ID，支持 `N:1` 映射）：当 DeepAgents 在同一个 `thread_id` 上原地触发上下文压缩（`_summarization_event` 推进）时，`SessionArchiveMiddleware` 将前一段归档标记 `end_reason="compression"`，并在同一 `thread_id` 上开启新归档段、记录 `parent_session_id=<前段 session_id>`。这样既保持了 LangGraph 原地压缩与 `/undo` 的完整性，又完整保留了 Hermes 的 `parent_session_id` 谱系去重语义。
   - 每段会话记录 `session_id`、`thread_id`、`parent_session_id`、`end_reason`（`compression` / `user_reset` / `None`）、`source`（`cli` / `gateway` / `cron` / `subagent`）、`model`、`title`、token 用量统计。
   - 解决 LangGraph Checkpointer 二进制序列化不可跨线程全文检索的问题，支撑 Hermes 的零 LLM 成本 `session_search`。

### 6.3 上下文工程与 Prompt Cache 保护（`middleware/context.py`）

对应 Hermes 的 `agent/prompt_builder.py` 与 `AGENTS.md` 中的第一设计公理：**Per-conversation prompt caching is sacred**。

- **机制实现**：自定义 `HermesContextMiddleware(AgentMiddleware)`，声明私有状态字段 `frozen_context: NotRequired[Annotated[str, PrivateStateAttr]]`（标记 `PrivateStateAttr` 后既自动持久化进 Checkpointer，又不会污染对外输出状态，也不在 subagent 隔离委派时泄漏）。
- **执行时机**：
  - `abefore_agent` / `before_agent`：仅在 `state.get("frozen_context") is None`（即会话首轮）时执行一次发现与组装，并写入 state：
    1. 读取 Profile 下的 `SOUL.md`（若存在，或用户指定的 `/personality <name>` 模板）。
    2. 从当前工作区向上扫描至 `.git` 根目录（无 `.git` 则仅查当前目录），查找最近的 `.hermes.md` / `HERMES.md` 以及 `AGENTS.md`（剥离可选 YAML frontmatter 和 UTF-8 BOM）。
    3. 每份外部文件内容均经过 `ThreatScanner.scan(content, scope="context")` 扫描；命中注入/劫持特征时替换为 `[BLOCKED: <file> contained potential prompt injection (...)]` 占位符，绝不原样进入 System Prompt。
    4. 按单文件字符上限截断（默认 20,000 字符），组装成确定性文本并冻结进 `frozen_context`。
  - `awrap_model_call` / `wrap_model_call`：把 `frozen_context` 追加为 `SystemMessage` 的稳定前缀块。由于整个会话期间 `frozen_context` 不再变化，DeepAgents 尾部的 `AnthropicPromptCachingMiddleware` 等缓存层可以稳定命中前缀缓存。
- **上下文压缩（[架构师决断]）**：
  - 自动压缩：复用 `create_deep_agent()` 内置的 `SummarizationMiddleware`，在**同一 `thread_id` 原地维护 `_summarization_event`**（保留原始消息历史与归档指针，不轮换 `thread_id`）。
  - 手动压缩（`/compress`）：不挂载受 50% 自动阈值硬门控的模型工具 `SummarizationToolMiddleware`（既保持核心工具窄腰，又保证用户随时可执行），而是由 `AgentSessionRuntime` **无条件直接调用摘要模型生成压缩摘要**，并通过 `graph.aupdate_state()` 更新当前 `thread_id` 的 `_summarization_event`；随后由 `SessionArchive` 自动完成归档分段（旧段标 `end_reason="compression"`，新段挂接 `parent_session_id`），同时归档层跳过/过滤以 `[CONTEXT COMPACTION` / `[CONTEXT SUMMARY]:` 开头的机器摘要文本以免污染检索 Bookends。

### 6.4 闭环自学习系统（`memory/`, `skills/`, `middleware/`, `tools/`）

这是 Hermes 最核心的产品竞争力，由四个协同组件构成闭环：

```mermaid
flowchart LR
    Turn["多步工具执行轮次"] --> Nudge["LearningNudgeMiddleware\n(达到阈值时注入轻量反思提醒)"]
    Nudge --> MemTool["memory 工具\n(写入 MEMORY.md / USER.md)"]
    Nudge --> SkillTool["skill_manage 工具\n(创建/修订 SKILL.md)"]
    MemTool --> NextMem["下一会话首轮\nHermesMemoryMiddleware 冻结注入"]
    SkillTool --> NextSkill["SkillsMiddleware\n渐进披露索引 + 按需加载"]
    Turn --> Archive["SessionArchiveMiddleware\n写入 SQLite FTS5"]
    Archive --> Search["session_search 工具\n跨会话零成本精确召回"]
```

#### 1) 策展记忆（`memory/store.py` + `middleware/memory.py` + `tools/memory_tool.py`）
- **数据结构**：两个独立文件 `MEMORY.md`（默认上限 2200 字符）和 `USER.md`（默认上限 1375 字符），条目间以 `\n§\n` 分隔（允许单条目多行）。
- **并发与数据安全**：
  - 使用原子写（写临时文件后 `os.replace`）+ `fcntl.flock` 文件锁。
  - **外部漂移检测（Drift Guard）**：每次修改前重新读取磁盘文件并与上次解析结果校验；若发现外部编辑器/脚本写入了无法无损 round-trip 的内容，则立即拒绝覆盖、先生成 `.bak.<timestamp>` 备份并返回明确修复提示（完整复现 Hermes issue #26045 防护）。
  - **读取失败防护**：文件存在但不可读时绝不视为空列表写回。
  - **严格威胁扫描**：写入前执行 `ThreatScanner.scan(content, scope="strict")`，拦截提示词注入、凭证片段与外泄指令。
  - **单轮失败上限**：每轮最多允许 3 次容量溢出/未匹配失败，超出后返回终态跳过提示，防止模型陷入死循环耗尽步数。
- **工具契约**：单工具 `memory(action="add"|"replace"|"remove", target="memory"|"user", content=..., old_text=...)`；`replace`/`remove` 通过唯一短子串匹配定位条目，响应始终返回最新实时条目列表与剩余字符额度。
- **冻结快照中间件（`HermesMemoryMiddleware`）**：
  - 私有状态 `frozen_memory_block: NotRequired[Annotated[str, PrivateStateAttr]]`。
  - 首轮从 `CuratedMemoryStore` 加载并渲染当前 `MEMORY.md` + `USER.md`（附使用率百分比与 Hermes 风格精炼写作指引），冻结存入状态。
  - 会话中途调用 `memory` 工具时只更新磁盘并返回实时状态，**不修改 `frozen_memory_block`**，下次 `/new` 或新会话启动时生效——完美兼顾持久性与 Prompt Cache。

#### 2) 自进化技能（`HermesSkillsMiddleware` + `skills/manager.py` + `tools/skill_manage_tool.py`）
- **披露、缓存守恒与同会话 Pin（[架构师决断]）**：
  - 继承 SDK 的 `SkillsMiddleware` 实现 `HermesSkillsMiddleware`（保持 `.name = "SkillsMiddleware"`，利用 `create_deep_agent()` 的“同名槽位原地替换”机制取代默认实现，也是 DeepAgents 中间件替换能力的重点示例）：
  - **严格守住 Prompt Cache**：与 `MEMORY.md` 保持完全一致的冻结契约——`skills_metadata` 在会话首轮加载后整个会话期**不刷新、不改写 System Prompt**；新创建或修改的技能在下一次 `/new` 新会话时自动进入 System Prompt 索引。
  - **同会话显式 Pin 兼容**：覆写 `pinned_skills` 解析逻辑，当用户在当前会话通过 `/<new-skill>` 显式 pin 一个刚用 `skill_manage` 创建的新技能时，若 `skills_metadata` 缓存中尚未收录，则直接向 `/skills/` 后端按名读取该技能的 `SKILL.md` 并注入为 `HumanMessage` 快照，既无需破坏 System Prompt 缓存，又让刚学会的技能立刻可用。
- **自创建与修订扩展（`skill_manage`）**：
  - 支持 `create`、`edit`、`patch`、`delete`、`write_file`、`remove_file` 六种动作，仅允许操作用户技能目录 `$HERMES_HOME/skills/<name>/`（支持 `references/`、`templates/`、`scripts/`、`assets/` 子目录，严格防路径穿越）。
  - 强制校验 `SKILL.md` 的 YAML frontmatter（`name` ≤ 64 字符、小写字母数字连字符；`description` ≤ 1024 字符）。
  - 当配置 `skills.guard_agent_created=true` 时，写入后触发静态安全扫描（检测危险 shell/注入模式），不通过则回滚并把报告返回给模型修改。
  - 技能变更成功后返回清晰结果与“新技能已落盘，可在当前会话用 `/<name>` 显式调用或 `/new` 后自动进入索引”的提示，不清空 `skills_metadata`。

#### 3) 周期性学习反思提醒（`middleware/learning_nudge.py`）
- 采用**下轮搭便车瞬态注入**策略（用户已确认）：
  - 私有状态（`PrivateStateAttr`）记录 `turns_since_learning: int`、`tool_calls_in_window: int` 以及 `pending_learning_nudge: bool`。
  - 在 `aafter_model` / `after_model` 统计本轮非记忆/技能工具调用次数；若本轮调用了 `memory` 或 `skill_manage` 则归零计数并清除 `pending_learning_nudge`。
  - 当达到阈值（默认：累计 ≥ 5 次工具调用且距上次沉淀 ≥ 3 轮）且本轮自然结束时，将 `pending_learning_nudge` 置为 `True`（**不触发额外 LLM 回跳调用**，零延迟、不破坏单轮体验）。
  - 在**下一轮用户发消息**时，`awrap_model_call` / `wrap_model_call` 检测到 `pending_learning_nudge=True`，仅向本次发往模型的临时请求消息列表末尾瞬态附加一条标记 `learning_nudge` 的轻量反思提示（不改 System Prompt、不持久化进 Checkpoint 历史也不进 `SessionArchive`），随后清零状态。

#### 4) 跨会话 FTS5 检索（`storage/session_archive.py` + `tools/session_search_tool.py`）
完整复现 Hermes `session_search` 的三态单形接口（零 LLM 成本）：
1. **DISCOVERY（传 `query`）**：
   - 运行 SQLite FTS5 `MATCH` 扫描（默认取前 300 条命中行）。
   - 隐藏 `source in ("subagent", "tool")` 的内部会话；对 `source == "cron"` 的自动化会话实施 **BM25 降权**（避免重复定时任务模板淹没用户交互会话，复现 Hermes #19434 修复）。
   - 沿 `parent_session_id` 链路做谱系去重；过滤掉压缩产生的 `[CONTEXT COMPACTION` / `[CONTEXT SUMMARY]:` 机器摘要消息。
   - 返回 Top N 会话，每条附命中片段、命中锚点前后 ±5 条消息窗口，以及会话首尾各 3 条 Bookends 消息。
2. **SCROLL（传 `session_id` + `around_message_id`）**：
   - 返回以锚点消息为中心的 ±`window` 条消息，方便 Agent 向前/向后翻页精读，无 FTS5 开销、无 Bookends。
3. **BROWSE（无参数）**：
   - 按时间倒序返回最近会话摘要（ID、标题、来源、模型、时间、消息数、首条预览）。

### 6.5 工具体系、窄腰原则、MCP 与子 Agent（`tools/`, `agent/subagents.py`）

- **ToolsetRegistry（`tools/registry.py`）**：
  - 每个工具封装为 `ToolSpec(name, toolset, factory, check_fn=None, description=...)`。
  - 支持可组合 toolset（如 `core`、`learning`、`automation`、`web`、`mcp`、`webhook_safe`）。
  - 装配时先按配置的启用 toolsets 解析集合，再对每个工具执行 `check_fn(config)`（例如未配置 `web` 或在 `webhook_safe` 模式下自动隐藏高危/不可用工具），落实 Hermes 的“窄腰原则”。
  - Webhook 默认使用受限的 `webhook_safe` toolset（禁止本地 shell/写文件，防范不可信第三方输入引发的提示词注入执行）。
- **MCP 集成（`tools/mcp_loader.py`）**：
  - 使用已安装的 `langchain-mcp-adapters`（`MultiServerMCPClient`），从 `config.yaml` 的 `mcp_servers` 异步加载外部 MCP 工具并归入 `mcp` toolset，与核心工具统一管理并在关闭时释放连接。
- **子 Agent 委派（`agent/subagents.py`）**：
  - 复用 DeepAgents `SubAgentMiddleware` 提供 `task` 委派工具，预置两类具研究价值的声明式子 Agent：
    - `researcher`（`mode="isolated"`）：只读工具集（文件检索、session_search、web_fetch），隔离上下文用于深调研与摘要。
    - `worker`（`mode="fork"`，可选配置开启）：演示 DeepAgents 的 Fork 委派机制（共享主对话已压缩前缀以复用 Prompt Cache，禁止递归派发）。

### 6.6 安全防线与原生 HITL 审批（`security/`）

- **ThreatScanner（`security/threat_scanner.py`）**：
  - 统一维护 `context`（忽略先前指令、角色劫持、隐藏控制符、promptware C2 模式）与 `strict`（额外包含 SSH 后门、凭证模式、敏感外泄 URL/curl 管道）两档规则集，同时服务于 `HermesContextMiddleware`、`CuratedMemoryStore` 和 `SkillManager`。
- **危险命令检测与 DeepAgents HITL 对接（`security/command_detector.py` + `security/approval.py`）**：
  - `DangerousCommandDetector` 移植 Hermes `tools/approval.py` 的核心危险类别正则（递归删除 `rm -rf`、磁盘/权限破坏 `chmod 777`/`mkfs`/`dd`、远程管道执行 `curl|sh`、Git 强推/硬重置、敏感凭证读取、系统关机/服务修改、环境变量提权等）。
  - `ApprovalPolicy` 维护三级决策：
    1. 若启动时冻结的 `yolo_mode=True` 或 `approval_mode="auto_allow"` → 放行；
    2. 若命令匹配当前会话白名单或 `config.yaml` 永久白名单 → 放行；
    3. 若命令命中 `DangerousCommandDetector` → 返回需要拦截（`approval_mode="deny_dangerous"` 时在工具包装层直接拒绝；默认 `prompt` 模式时触发 HITL）。
  - **直接对接 DeepAgents 原生 `InterruptOnConfig`**（无需手写阻塞输入循环）：
    ```python
    interrupt_on = {
        "execute": InterruptOnConfig(
            allowed_decisions=["approve", "edit", "reject"],
            when=approval_policy.should_interrupt,
            description=approval_policy.describe_command,
        )
    }
    ```
  - 当命令被拦截时：
    - 在 `prompt` 模式（CLI 交互终端、以及支持注入 `ApprovalHandler` 的 `LoopbackAdapter`/集成测试）下，LangGraph 自动在 `execute` 调用前挂起并返回 `Interrupt` 载荷；由 `AgentSessionRuntime` 向上层抛出 `ApprovalRequestEvent`，用户输入决定（本次允许 / 本会话同类允许 / 永久加入白名单 / 拒绝 / 修改参数）后，Runtime 更新 `ApprovalPolicy` 并用 `Command(resume={"decisions": [...]})` 恢复图执行。
    - 在 `deny_dangerous` 模式（Gateway 的 `/v1/chat` & `TelegramAdapter`、Cron 无人值守任务）下，通过轻量 `CommandDenyMiddleware`（`awrap_tool_call`）或自动拒绝型 `ApprovalHandler` 直接返回结构化拒绝 `ToolMessage`，不产生跨请求挂起状态。

### 6.7 Agent 装配与 Middleware 栈顺序（`agent/factory.py`）

`build_hermes_agent(config, paths, runtime_deps)` 调用 `create_deep_agent()` 时的完整组装结构（与 DeepAgents 0.7.41 内部栈顺序精确对齐）：

```text
[DeepAgents Base Stack]
  1. FilesystemMiddleware          (绑定 CompositeBackend + /memories/ & /skills/ 写保护 permissions)
  2. SubAgentMiddleware            (researcher isolated + 可选 worker fork)
  3. _ParentNotifierMiddleware
  4. SummarizationMiddleware       (自动上下文压缩 + 大输出 offload，原地维护 _summarization_event)
  5. PatchToolCallsMiddleware      (修复断链/悬空工具调用)

[Hermes Custom Middleware — 插入在 Base 与 Tail 之间]
  6. HermesContextMiddleware       (首轮冻结 SOUL.md / .hermes.md / AGENTS.md + 威胁扫描)
  7. HermesMemoryMiddleware        (首轮冻结 MEMORY.md / USER.md 快照)
  8. LearningNudgeMiddleware       (达到阈值后在下轮 awrap_model_call 瞬态注入反思提醒)
  9. SessionArchiveMiddleware      (每轮落库 FTS5 归档 + 监听压缩事件分段 + Token 用量记录)

[DeepAgents Tail Stack]
 10. HermesSkillsMiddleware        (同名替换 SkillsMiddleware；冻结索引保缓存 + 支持同会话 pin 新技能)
 11. PromptCachingMiddleware       (Anthropic / Bedrock / Fireworks 自动缓存断点)
 12. HumanInTheLoopMiddleware      (由 interrupt_on={"execute": InterruptOnConfig(when=...)} 驱动)
 13. UnsupportedContentMiddleware
 14. ModelRefusalMiddleware
```

**说明**：我们刻意不传 `memory=[...]` 给 `create_deep_agent()`，而是用 `HermesMemoryMiddleware` 接管策展记忆；同时将 `HermesSkillsMiddleware`（`.name = "SkillsMiddleware"`）传入 `middleware=[...]` 并传 `skills=["/builtin-skills/", "/skills/"]`，触发 `create_deep_agent()` 的**同名槽位原地替换**机制。`AGENTS.md` 则统一由 `HermesContextMiddleware` 附带威胁扫描加载。

### 6.8 会话运行时与斜杠命令（`runtime/`）

`AgentSessionRuntime` 屏蔽 CLI、Cron、Gateway 的调用差异，统一管理单次与多轮会话：

- **流式事件总线（`runtime/events.py`）**：将 LangGraph `astream(..., stream_mode=["messages", "updates"])` 翻译为强类型事件：`TextDelta`、`ToolCallStart`、`ToolCallResult`、`ApprovalRequired`、`StatusNotice`、`TurnCompleted`、`TurnError`。
- **审批恢复循环**：遇到 `__interrupt__` 时挂起等待调用方提供的 `ApprovalHandler` 协程返回决策（CLI 终端交互、可注入的 `LoopbackAdapter`/测试回调，或 Gateway/Cron 默认自动拒绝），再以 `Command(resume=...)` 无缝续跑，直到自然结束。
- **共享斜杠命令（`runtime/commands.py`）**（CLI 与 Gateway 复用同一套命令实现）：
  - `/new` 或 `/reset`：生成新 `thread_id`，刷新下轮的冻结上下文、记忆与技能索引快照（旧会话保留在 FTS5 归档中可检索）。
  - `/model [provider:model]`：切换当前会话/默认模型（重建 graph 实例并保留当前 `thread_id` 状态）。
  - `/personality [name]`：切换人格提示（新会话或提示用户 `/new` 生效以守住缓存）。
  - `/skills` 与 `/<skill-name> [prompt]`：列出已发现技能；输入 `/<skill-name>` 时通过向图输入传递 `pinned_skills=[skill_name]` 触发 `HermesSkillsMiddleware` 注入（即使该技能是本会话刚创建的也能按名加载，且不破坏 System Prompt 缓存）。
  - `/compress`：由 `AgentSessionRuntime` 无条件调用摘要模型压缩当前对话，写入新的 `_summarization_event` 状态并在 `SessionArchive` 中切分谱系归档段，反馈前后消息与估算 token 变化。
  - `/usage`：展示本会话及历史累计输入/输出/缓存 token 用量与工具调用次数。
  - `/undo`：基于 LangGraph `aget_state_history(config)` 定位上一轮人类消息之前的检查点，通过分支恢复或新 checkpoint 指针回退最后一轮对话（这是用 Checkpointer 复现 Hermes `/undo` 的绝佳教学案例）。
  - `/retry`：执行 `/undo` 后自动重发上一条用户输入。
  - `/stop`：取消当前运行中的 asyncio Task，并触发 `LocalShellBackend` 子进程清理。

### 6.9 Cron 定时调度与轻量 Gateway 宿主机（`cron/`, `gateway/`）

#### Cron 调度引擎（`cron/`）
- **数据模型**：`CronJob(id, name, schedule, prompt, enabled, delivery_target, model_override, last_run_at, next_run_at, last_status)`，持久化在 `$HERMES_HOME/cron/jobs.json`（原子写）。
- **调度器（`CronScheduler`）**：
  - 支持单次 `tick()`（方便 CLI `dhermes cron run` 与测试确定性触发）和异步常驻轮询循环（默认每 60 秒 tick 一次）。
  - 使用 `$HERMES_HOME/cron/.tick.lock` 的非阻塞 `fcntl.flock` 防止多进程重复触发。
  - 每个到期任务在隔离的新 `thread_id` 中以 `source="cron"`、`approval_mode="deny_dangerous"` 运行，避免无人值守卡死在交互审批上；完整输出保存到 `cron/outputs/<job_id>/<ts>.md`。
  - **失败摘要器**：移植 Hermes 的单行错误摘要逻辑（区分 429 限流、超时、401/403 鉴权与普通异常），向投递通道发送简明告警而非倾倒堆栈。
  - **Agent 工具（`cronjob`）**：允许 Agent 通过自然语言帮用户 `create` / `list` / `update` / `pause` / `resume` / `remove` / `run_now` 定时任务。

#### 轻量 Gateway 宿主机（`gateway/`）
- **ChannelAdapter 协议**：极简异步接口：`name`、`start(on_message)`、`stop()`、`send(outgoing: OutgoingMessage)`。
- **SessionRouter**：
  - 将 `(platform, chat_id)` 映射为持久化 `thread_id`（保存在 `state/gateway_routes.json`），支持 `/new` 旋转新线程并保留路由记录。
  - 为每个 `(platform, chat_id)` 维护独立 `asyncio.Lock` 与活跃 Task 句柄，支持每聊天串行化、并发多聊天处理以及 `/stop` 取消当前轮次。
- **GatewayHost**：在单一 asyncio 事件循环中启动已启用的 `ChannelAdapter` 列表及可选内嵌 `CronScheduler`，处理 `SIGINT`/`SIGTERM` 优雅关闭与收尾。
- **内置适配器与安全策略**：
  - **Gateway 默认审批策略**（用户已确认）：`HttpWebhookAdapter` 的 `/v1/chat` 与 `TelegramAdapter` 默认运行在 `approval_mode="deny_dangerous"`（高危 Shell 命令直接安全拒绝并返回原因给模型，保持通道协议简洁无跨请求挂起状态）；`/v1/webhook/{source}` 则进一步强制绑定 `webhook_safe` 工具集（无 Shell 与本地文件写权限）。交互式 HITL 审批集中在 CLI 与可注入 `ApprovalHandler` 的 `LoopbackAdapter`/测试中。
  1. `HttpWebhookAdapter`（FastAPI + Uvicorn）：
     - `GET /health`：健康与已加载模块状态；
     - `POST /v1/chat`：同步或 SSE 流式对话接口（带 Bearer Token 鉴权可选）；
     - `POST /v1/webhook/{source}`：接收第三方 Webhook 事件，默认强制绑定受限的 `webhook_safe` toolset；
     - `GET /v1/sessions`：查询归档会话列表。
  2. `LoopbackAdapter`：内存队列收发适配器，用于单元测试与本地演示多轮路由/Cron 投递。
  3. `TelegramAdapter`（参考扩展实现）：基于 `httpx` 长轮询的轻量适配器，默认关闭，配置 `TELEGRAM_BOT_TOKEN` 后即可启用，用作“如何接入一个真实 IM 平台”的清晰样板。

### 6.10 交互式 CLI 入口（`cli/`）

基于已安装的 `click` 提供统一命令行工具 `dhermes`（同时支持 `python -m deepagents_hermes`）：
- `dhermes` / `dhermes chat [--profile P] [--workspace DIR] [--model M] [--resume SESSION_ID]`：启动交互式 REPL，支持流式输出、工具调用状态折叠展示、高危命令 `[y]允许 / [s]本会话同类允许 / [a]永久加入白名单 / [n]拒绝` 交互审批、全量斜杠命令与 `Ctrl+C` 优雅中断。
- `dhermes run "<prompt>"`：单次无交互执行模式（适合脚本与管道）。
- `dhermes profile list|create|delete`：管理独立 Profile。
- `dhermes config show|get|set|init`：查看与修改 `config.yaml`（自动掩码敏感字段）。
- `dhermes tools list`：展示所有 Toolset、工具归属与 `check_fn` 当前启用状态。
- `dhermes skills list|show`：查看内置与用户技能目录及 frontmatter 元数据。
- `dhermes sessions list|search|show`：命令行直接调用 `SessionArchive` FTS5 检索与浏览历史会话。
- `dhermes cron list|add|remove|tick|run`：管理与手动触发定时任务。
- `dhermes gateway start [--with-cron]`：启动 HTTP/Webhook（及可选 Telegram）网关宿主机。

---

## 7. 研究与实现文档规划（`docs/`）

由于用户的核心诉求是**学习研究成熟 Agent 产品细节与 DeepAgents 框架**，文档不是事后补写的附属品，而是与代码同步演进的一等公民。最终在 `docs/` 下交付 6 篇深度解析文档（中文编写，含 Mermaid 架构/时序图、Hermes 原源码对照路径、DeepAgents SDK 原语解析以及本项目对应代码链接）：

1. **`docs/00-hermes-feature-map.md`**：Hermes Agent 6 大能力域全景梳理、核心工程问题清单、本项目 B 方案边界与取舍说明。
2. **`docs/01-architecture-and-sdk-mapping.md`**：整体分层设计、`create_deep_agent()` 14 层 Middleware 栈执行顺序与同名槽位替换解析、`CompositeBackend` 虚拟路径路由与权限边界陷阱详解。
3. **`docs/02-context-and-prompt-cache.md`**：为什么 Prompt Cache 是成熟 Agent 的生命线；`HermesContextMiddleware` 冻结机制、`ThreatScanner` 防注入设计、与 `SummarizationMiddleware` 协同原理。
4. **`docs/03-closed-learning-loop.md`**：闭环自学习全链路解析——双层策展记忆（`§` 分隔、漂移保护、冻结快照）、`SkillsMiddleware` + `skill_manage` 渐进披露与技能演化、`LearningNudgeMiddleware` 触发策略、SQLite FTS5 谱系去重与 Cron 降权原理。
5. **`docs/04-tools-security-hitl-subagents.md`**：Toolset 窄腰原则、MCP 异步接入、危险命令检测如何优雅对接 DeepAgents 原生 `InterruptOnConfig(when=...)` + `Command(resume=...)`、Isolated 与 Fork SubAgent 的状态传递差异。
6. **`docs/05-runtime-cli-cron-gateway.md`**：双轨持久化（Checkpointer vs FTS5 Archive）对比、如何用 LangGraph Checkpointer 实现 `/undo` 与 `/retry`、Cron 文件锁调度与 Gateway 并发会话路由设计。

---

## 8. 测试与验证策略

- **单元测试（`tests/unit/`）**：覆盖配置与 Profile 路径解析、`ThreatScanner`、`DangerousCommandDetector` + `ApprovalPolicy`、`CuratedMemoryStore`（容量上限、漂移备份、并发锁、失败次数封顶）、`SkillManager`（frontmatter 校验、patch、扫描拦截）、`SessionArchive`（FTS5 检索、谱系去重、Cron 降权、压缩摘要过滤、窗口滚动）、`ToolsetRegistry`、`CronScheduler`、`SessionRouter`。
- **集成端到端测试（`tests/integration/`）**：
  - 构建可编程 `ScriptedFakeChatModel`（继承 `BaseChatModel`，支持预编排工具调用与文本响应，同时记录每次收到的 `SystemMessage` 与 `messages` 用于断言 **Prompt Cache 前缀字节级不变性**）。
  - 端到端验证：
    1. 完整会话首轮上下文 + 记忆冻结 → 中途调用 `memory` 写盘 → 断言同会话内 System Prompt 未变 → `/new` 新会话后断言新记忆生效；
    2. `skill_manage` 创建新技能 → 断言当前会话 System Prompt 未变（Prompt Cache 守恒）且下一轮通过 `/<new-skill>` (`pinned_skills`) 可立即加载 → `/new` 新会话后自动出现在 System Prompt 技能索引中；
    3. 触发危险 `execute` 命令 → 在 `prompt` 模式下命中 `InterruptOnConfig(when=...)` 挂起并通过 `Command(resume=...)` 审批放行或拒绝；在 `deny_dangerous` 模式下直接安全拒绝；
    4. `/undo`、`/retry` 与 `/compress` 正确操作 LangGraph 检查点与 `_summarization_event`，并在 `SessionArchive` 中生成带 `parent_session_id` 的压缩归档分段；
    5. 多轮对话及压缩分段自动落入 `SessionArchive` → 新会话调用 `session_search` 完成谱系去重召回与锚点窗口滚动；
    6. 复杂工具轮次达标后，`LearningNudgeMiddleware` 在下一轮瞬态注入 `learning_nudge` 且不污染 System Prompt 与归档；
    7. `CronScheduler.tick()` 到期执行并投递到 `LoopbackAdapter`；
    8. `HttpWebhookAdapter`（通过 FastAPI `TestClient`）完成 `/v1/chat` 与受限 `webhook_safe` 工具集的 `/v1/webhook/{source}` 调用。
- **代码质量门禁**：`ruff check` + `ruff format --check` + `pytest` 全量通过。

---

## 9. 留给实施者（Builder）决定的细节

以下细节不影响整体架构与外部行为契约，由实施阶段按工程最佳实践敲定：

- CLI 终端输出的 ANSI 配色方案、流式进度提示样式与表格排版格式。
- `DangerousCommandDetector` 具体正则表达式清单（覆盖上述全部危险类别即可，参考 Hermes `tools/approval.py`）。
- SQLite `archive.sqlite` 的具体索引与 WAL pragma 参数调优。
- 内置示范技能 `skills/defaults/` 的具体内容（至少包含 1 个示范 `SKILL.md` 以验证内置层与用户层覆盖机制）。
- `pyproject.toml` 构建后端选型（`hatchling` 或 `setuptools`，兼容当前 `.venv` 的可编辑安装）以及是否在本目录初始化 Git 仓库。
