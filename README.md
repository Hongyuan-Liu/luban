# DeepAgents-Hermes

> **面向 Agent 开发者的工程研究与实战复现项目**：系统拆解成熟个人 Agent 产品 [Hermes Agent](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent) 的核心工程机制，并基于 [`deepagents==0.7.41`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents) + LangChain / LangGraph 原语构建一个模块边界清晰、完全可离线测试、附带研究级源码导读的完整个人 Agent 运行时。

---

## 1. 项目定位与学习价值

构建生产级个人 Agent 的难点，往往不在“把 LLM 接入几个工具”，而在于如何同时解决以下工程问题：

1. **System Prompt 与前缀缓存守恒**：如何在加载工作区上下文、长期记忆和技能索引的同时，保证单个会话生命周期内 System Prompt 字节级不变，稳定命中 Prompt Cache？
2. **闭环自学习而不失控**：如何让 Agent 在复杂任务后主动沉淀偏好与方法论（`MEMORY.md` / `USER.md` / `SKILL.md`），同时具备防外部编辑覆盖、防 Prompt Injection、防死循环与渐进式披露能力？
3. **跨会话精确召回与压缩谱系**：如何在上下文压缩发生后依然能够低成本（零 LLM 调用）检索历史对话，并把压缩前后的分段关联起来？
4. **安全边界与人类在环（HITL）**：如何在统一框架下支持高危 Shell 命令正则识别、会话/永久白名单、交互式终端审批（挂起与恢复）以及无人值守通道（Gateway / Cron）的安全拒绝？
5. **多入口复用同一运行时**：CLI REPL、一次性脚本、Cron 定时任务和 HTTP/Webhook/IM Gateway 如何共享同一套状态机、斜杠命令、Checkpointer 与并发锁模型？

`DeepAgents-Hermes` 将 Hermes Agent 原本分散在数万行单文件中的实战经验（如 `run_agent.py` 8,163 行、`cli.py` 18,485 行、`gateway/run.py` 26,986 行）提炼为清晰的单向分层架构，并与 `deepagents==0.7.41` 的核心扩展点一一对齐：

```mermaid
flowchart TD
    Surfaces["Surfaces 入口层: cli/ | cron/ | gateway/"] --> Runtime["Runtime 会话运行时: runtime/ (AgentSessionRuntime, Events, SlashCommands, Undo/Compress)"]
    Runtime --> Agent["Agent 装配层: agent/ (build_hermes_agent, CompositeBackend, ModelFactory, SubAgents)"]
    Agent --> Ext["DeepAgents 扩展层: middleware/ | tools/"]
    Ext --> Domain["Domain 领域层: memory/ | skills/ | security/ | storage/"]
    Domain --> Config["Foundation 基础层: config/ (HermesPaths, HermesConfig, SecretRedaction)"]
    Agent --> SDK["DeepAgents 0.7.41 (create_deep_agent, CompositeBackend, SkillsMiddleware, HITL, Summarization)"]
    SDK --> LG["LangChain & LangGraph (AsyncSqliteSaver, DeltaChannel, BaseChatModel, AgentMiddleware)"]
```

---

## 2. 快速开始（Quickstart）

> 📘 **完整实操手册**：包含 Web 工作台、Cherry Studio 风格模型配置、REPL 斜杠命令、记忆/技能/FTS5/Cron/MCP 用法及 FAQ，请直接查阅 **[docs/USAGE.md](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/USAGE.md)**。

### 2.1 环境准备

仓库内置 `.venv`（Python 3.13），已安装全部运行时与测试依赖（见 [`pyproject.toml`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/pyproject.toml)）。在本仓库离线 `.venv` 中直接通过 `.venv/bin/python -m deepagents_hermes` 调用 CLI；若需使用 `dhermes` 命令行入口，可先执行可编辑安装：`pip install --no-build-isolation --no-deps -e .`。

```bash
# 查看 CLI 帮助（安装可编辑包后可直接使用 dhermes --help）
.venv/bin/python -m deepagents_hermes --help
```

### 2.2 离线运行完整测试套件（无需任何 API Key）

所有单元测试与端到端集成测试均基于 [`ScriptedFakeChatModel`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/conftest.py#L40-L107) 与临时 `DEEPAGENTS_HERMES_HOME` 在纯离线环境下执行：

```bash
# 运行全部单元 + 集成测试
.venv/bin/pytest -v

# 代码规范检查（Lint + Format）
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
```

你也可以按研究主题单独运行某个模块的测试（推荐配合下方第 4 节的 6 章文档边读边跑）：

```bash
.venv/bin/pytest -v tests/unit/test_middleware.py
.venv/bin/pytest -v tests/integration/test_agent_e2e.py
.venv/bin/pytest -v tests/integration/test_runtime.py
```

### 2.3 初始化 Profile 与交互式对话（连接真实模型）

Behavioral config（行为配置）存放在 `$DEEPAGENTS_HERMES_HOME/config.yaml`（默认 `~/.deepagents-hermes`），API Key 等密钥只放在同目录 `.env` 中，绝不混入 `config.yaml`：

```bash
# 1. 初始化默认 Profile 目录结构与 config.yaml
.venv/bin/python -m deepagents_hermes config init

# 2. 在 ~/.deepagents-hermes/.env 中填入你的模型密钥（示例）
#    OPENAI_API_KEY=sk-...
#    ANTHROPIC_API_KEY=sk-ant-...

# 3. 检查或修改配置（支持点路径，自动拦截敏感字段）
.venv/bin/python -m deepagents_hermes config set model.primary "openai:gpt-4o"
.venv/bin/python -m deepagents_hermes config show

# 4. 启动交互式 REPL（支持流式输出、/help、/<skill>、/undo、/compress、HITL [y/s/a/n/e] 审批）
.venv/bin/python -m deepagents_hermes chat --workspace /path/to/your/project

# 5. 或执行单次无交互任务
.venv/bin/python -m deepagents_hermes run "总结当前仓库目录结构" --workspace .
```

### 2.4 工具、技能、会话检索、Cron 与 Gateway 命令速览

```bash
# 查看 Toolset 与 check_fn 启用状态 / 技能列表 / FTS5 归档会话
.venv/bin/python -m deepagents_hermes tools list
.venv/bin/python -m deepagents_hermes skills list
.venv/bin/python -m deepagents_hermes sessions list
.venv/bin/python -m deepagents_hermes sessions search "pytest"

# Profile 隔离管理（支持 --clone 复制配置与技能，互不隐式继承）
.venv/bin/python -m deepagents_hermes profile create research --clone default
.venv/bin/python -m deepagents_hermes --profile research config show

# Cron 定时任务管理与手动单次触发
.venv/bin/python -m deepagents_hermes cron add --name daily-digest --schedule "0 9 * * *" --prompt "整理今日待办"
.venv/bin/python -m deepagents_hermes cron tick --workspace .

# 启动轻量 Gateway（内置零构建三栏 Web 工作台 `GET /` + SSE + Webhook + 可选内嵌 Cron / Telegram）
.venv/bin/python -m deepagents_hermes gateway start --host 0.0.0.0 --port 8765 --workspace .
```

---

## 3. 代码目录总览

```text
src/deepagents_hermes/
├── __init__.py / __main__.py        # 包入口，支持 python -m deepagents_hermes
├── config/                          # 基础层：Profile 路径解析、Pydantic 配置、密钥脱敏日志
│   ├── paths.py                     # HermesPaths、resolve_paths()、create_profile()
│   ├── schema.py                    # HermesConfig 及 10 个子配置模型
│   ├── loader.py                    # load_config() / save_config()、.env 加载、redact_secrets()
│   └── logging.py                   # setup_logging()、SecretRedactingFormatter
├── security/                        # 领域层：威胁扫描、危险命令正则、HITL 策略适配器
│   ├── threat_scanner.py            # ThreatScanner (context / strict 两档作用域)
│   ├── command_detector.py          # normalize_command() + DangerousCommandDetector
│   └── approval.py                  # ApprovalPolicy、to_interrupt_on()、模式守卫
├── storage/                         # 领域层：双轨 SQLite 持久化
│   ├── checkpointer.py              # open_checkpointer() (AsyncSqliteSaver)
│   ├── models.py                    # SCHEMA_SQL (FTS5 unicode61)、sanitize_fts5_query()
│   └── session_archive.py           # SessionArchive (discover/scroll/browse + 压缩谱系)
├── memory/                          # 领域层：策展双层记忆
│   ├── store.py                     # CuratedMemoryStore (§ 分隔、flock、漂移 .bak、单轮上限)
│   └── formatter.py                 # render_memory_system_block()
├── skills/                          # 领域层：技能目录生命周期与默认内置技能
│   ├── manager.py                   # SkillManager (frontmatter 校验、符号链接/路径约束、扫描回滚)
│   └── defaults/skill-creator/      # 随包内置示范技能 SKILL.md
├── tools/                           # DeepAgents 扩展层：窄腰 Toolset 注册表与领域工具
│   ├── registry.py                  # ToolSpec、ToolContext、ToolsetRegistry、webhook_safe
│   ├── memory_tool.py               # memory 工具
│   ├── skill_manage_tool.py         # skill_manage 工具
│   ├── session_search_tool.py       # session_search 三态单形工具
│   ├── todo_tool.py                 # todo 会话内结构化任务工具
│   ├── cron_tool.py                 # cronjob 工具 + CronStoreProtocol 单向接口
│   ├── web_tools.py                 # SSRF 防护 web_fetch 工具
│   └── mcp_loader.py                # MCPLoader (基于 langchain-mcp-adapters)
├── middleware/                      # DeepAgents 扩展层：6 个核心中间件
│   ├── context.py                   # HermesContextMiddleware (首轮冻结上下文 + .git 边界发现)
│   ├── memory.py                    # HermesMemoryMiddleware (首轮冻结记忆快照)
│   ├── skills.py                    # HermesSkillsMiddleware (同名槽位替换 + 同会话 pin 新技能)
│   ├── learning_nudge.py            # LearningNudgeMiddleware (下轮搭便车瞬态提醒)
│   ├── session_archive.py           # SessionArchiveMiddleware (归档 + 压缩分段 + 用量统计)
│   └── command_deny.py              # CommandDenyMiddleware (deny_dangerous 非交互拒绝)
├── agent/                           # Agent 装配层
│   ├── backend.py                   # CompositeBackend 装配 + FilesystemPermission 规则
│   ├── models.py                    # create_chat_model() + unwrap_chat_model()
│   ├── subagents.py                 # build_general_purpose_subagent() + researcher / worker
│   └── factory.py                   # build_hermes_agent() + HermesAgentBundle
├── runtime/                         # Runtime 会话层
│   ├── events.py                    # TextDelta / ToolCallStart / ApprovalRequired 等强类型事件
│   ├── commands.py                  # dispatch_slash_command() (/new /compress /undo /retry 等)
│   ├── _state_ops.py                # HITL PendingApproval 延迟应用、时间旅行 /undo、强制 /compress
│   └── session.py                   # AgentSessionRuntime
├── cron/                            # 入口层：定时调度
│   ├── store.py                     # CronJob、CronStore (croniter + 原子写)
│   ├── delivery.py                  # CronDeliverer、summarize_cron_failure()
│   └── scheduler.py                 # CronScheduler (非阻塞 flock)、build_cron_runner()
├── gateway/                         # 入口层：多通道网关与零构建 Web 工作台
│   ├── protocol.py                  # ChannelAdapter、IncomingMessage / OutgoingMessage
│   ├── router.py                    # SessionRouter (路由持久化、每聊天串行锁、无锁 /stop)
│   ├── host.py                      # GatewayHost (多适配器托管 + CronDeliverer)
│   ├── web_ui.py                    # Web 工作台静态托管与 Memory/Skills/Sessions/Cron 管理 API
│   ├── static/                      # index.html / styles.css / markdown.js / app.js
│   └── adapters/                    # http_webhook.py / loopback.py / telegram_example.py
└── cli/                             # 入口层：Click CLI 与 REPL
    ├── app.py                       # dhermes 主命令组 + chat / run
    ├── repl.py                      # 交互式 REPL、HITL 终端审批、Ctrl+C 取消
    └── commands/                    # profile / config / tools / skills / sessions / cron / gateway
```

---

## 4. 研究与实现导读（推荐按序阅读）

每篇文档均严格对照 [`src/deepagents_hermes/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes)、[`hermes-agent`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent) 与 [`deepagents`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents) 的真实源码撰写，包含 Mermaid 架构/时序图、设计取舍分析以及 SDK 真实踩坑笔记：

| 章节 | 文档 | 核心研究问题 | 重点源码与对应测试 |
| --- | --- | --- | --- |
| **第 0 章** | [Hermes 功能全景与复现映射](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/00-hermes-feature-map.md) | 成熟个人 Agent 具备哪些能力域？Plan B 如何划分边界、避免巨型单文件并实现 Profile 隔离？ | [`config/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/schema.py)、[`tests/unit/test_config.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/unit/test_config.py) |
| **第 1 章** | [分层架构与 DeepAgents SDK 映射](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/01-architecture-and-sdk-mapping.md) | `create_deep_agent()` 的 14 层 Middleware 栈如何装配？如何按 `.name` 原地替换槽位？`CompositeBackend` + `FilesystemPermission` 有哪些坑？ | [`agent/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/factory.py)、[`tests/integration/test_agent_e2e.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_agent_e2e.py) |
| **第 2 章** | [上下文工程与 Prompt Cache 守恒](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/02-context-and-prompt-cache.md) | 为什么 Prompt Cache 是 Agent 的生命线？`PrivateStateAttr` 如何冻结上下文与记忆？原地 `_summarization_event` 与 Hermes 会话轮换有何差异？ | [`middleware/context.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/context.py)、[`runtime/_state_ops.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/_state_ops.py)、[`tests/unit/test_middleware.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/unit/test_middleware.py) |
| **第 3 章** | [闭环自学习系统全链路解析](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/03-closed-learning-loop.md) | 策展记忆漂移保护、`HermesSkillsMiddleware` 同会话 Pin 新技能不破缓存、下轮搭便车 `LearningNudge`、FTS5 谱系去重与 Cron 降权如何咬合？ | [`memory/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/memory/store.py)、[`skills/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/skills/manager.py)、[`storage/session_archive.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/session_archive.py)、[`tests/unit/test_storage.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/unit/test_storage.py) |
| **第 4 章** | [工具体系、安全防线、HITL 与子 Agent](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/04-tools-security-hitl-subagents.md) | 窄腰 `ToolsetRegistry`、SSRF 防护与 MCP 如何落地？`InterruptOnConfig(when=...)` 恢复重入陷阱与 `general-purpose` 子 Agent 安全绕过漏洞如何解决？ | [`tools/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/registry.py)、[`security/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/approval.py)、[`agent/subagents.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py)、[`tests/unit/test_security.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/unit/test_security.py) |
| **第 5 章** | [运行时状态机、CLI、Cron 与 Gateway](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/05-runtime-cli-cron-gateway.md) | 为什么采用双轨 SQLite？如何用 `aget_state_history()` 实现跨中断 `/undo`？`CronScheduler` 与 `SessionRouter` 如何保证并发安全与 Fail-Closed？ | [`runtime/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/session.py)、[`cron/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cron/scheduler.py)、[`gateway/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/router.py)、[`tests/integration/test_gateway.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_gateway.py) |
| **第 6 章** | [功能实现对照清单与同题真机实测](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/06-feature-comparison-and-benchmark.md) | 与原版 Hermes 相比哪些已实现、哪些机制不同、哪些未实现？同题 5 场景真实模型（`mimo-v2.6-pro`）对比结果如何？ | 全仓功能矩阵 + `mimo-v2.6-pro` 5 场景实测数据 |
| **第 7 章** | [SWE-bench Lite 25 题双端评测报告](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/07-swebench-lite-25-evaluation.md) | 在权威 SWE-bench Lite（12 仓库分层 25 题 + 官方 Docker 判分）下，原版 Hermes 与当前实现的解决率、补丁精度、缓存命中率与瓶颈对比如何？ | [`evals/swebench/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/evals/swebench/README.md) + 官方 Docker 判分留痕 |

---

## 5. 延伸阅读（设计文档与参考实现）

- 设计规格书：[2026-11-23-deepagents-hermes-design.md](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/superpowers/specs/2026-11-23-deepagents-hermes-design.md)
- 实施计划：[2026-11-23-deepagents-hermes.md](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/docs/superpowers/plans/2026-11-23-deepagents-hermes.md)
- 参考源码：[hermes-agent](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent) | [deepagents (`0.7.41`)](file:///home/liuhongyuan/workspace/opensource/agents/deepagents)
