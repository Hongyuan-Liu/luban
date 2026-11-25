# 06 — 功能实现对照清单与同题真机实测对比

本文档从两个维度系统对比原版 [`hermes-agent`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent) 与本项目 [`deepagents_hermes`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes)：

1. **完整功能清单对照**：明确标注哪些已实现（✅）、哪些实现机制不同（🔄）、哪些刻意裁剪未实现（⬜）；
2. **同题 5 场景真机实测结果**：在同一模型（`mimo-v2.6-pro`）与相同提示词下，两套系统在隔离环境中的真实耗时、落盘产物与安全行为对照。

---

## 1. 功能实现清单对照

图例：**✅ 已实现且行为对齐**｜**🔄 已实现但机制/架构不同**｜**⬜ 未实现（B 方案非目标）**

### 1.1 核心对话引擎、模型与上下文工程

| 功能点 | 原版 `hermes-agent` | 当前 `deepagents_hermes` | 状态 | 差异说明 |
| --- | --- | --- | --- | --- |
| **Agent 主循环与工具调度** | 自研 `AIAgent`（`run_agent.py` ~8k 行） | `deepagents.create_deep_agent()` + 14 层 Middleware 栈（[`agent/factory.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/factory.py)） | 🔄 不一样 | 告别手写循环，全部转为 LangGraph 状态图 + DeepAgents 中间件组合。 |
| **多模型 Provider 与 Fallback** | 自研十几套厂商 Adapter + OAuth/Nous Portal + 凭证池 | LangChain `init_chat_model` + `ModelFallbackMiddleware`（[`config/schema.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/schema.py#L10-L20)、[`agent/models.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/models.py)） | 🔄 不一样 | 仅需 7 字段 `ModelConfig`（`primary`/`fallbacks`/`base_url`/`api_key_env`），支持 OpenAI/Anthropic/Gemini 及任意 OpenAI 兼容端点，去掉了 OAuth/计费/凭证池。 |
| **Prompt Cache 冻结守恒** | 手工固定 System Prompt + 供应商缓存断点 | `PrivateStateAttr` 冻结上下文/记忆/技能 + SDK `PromptCachingMiddleware` | ✅ 已实现 | 均做到会话期 System Prompt 字节级稳定，不因中途写记忆/技能失效缓存。 |
| **上下文文件发现 + 防注入扫描** | `SOUL.md` / `.hermes.md` / `AGENTS.md` + `threat_patterns.py` | `HermesContextMiddleware` + `ThreatScanner(scope="context")`（[`middleware/context.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/context.py)） | ✅ 已实现 | 均限制在 `.git` 根目录内向上查找、剥离 BOM/frontmatter、截断前扫描注入。 |
| **上下文自动压缩 & 手动 `/compress`** | `context_compressor.py`，压缩后轮换新 `session_id` | SDK `SummarizationMiddleware` 原地 `_summarization_event` + 无条件 `/compress`（[`runtime/_state_ops.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/_state_ops.py)） | 🔄 不一样 | 原版压缩会轮换新会话；我们顺应 DeepAgents 原地维护 `_summarization_event`（保 `/undo` 连续性），同时在归档库用 `N:1` `session_id→thread_id` 保留谱系。 |
| **大工具输出 Offload / 断链修复** | 自研截断与存储逻辑 | SDK 内置 `FilesystemMiddleware` offload + `PatchToolCallsMiddleware` | ✅ 已实现 | 直接复用 DeepAgents 底座能力。 |
| **MoA（多模型混合推理）** | `agent/moa_loop.py` | — | ⬜ 未实现 | 未纳入 B 方案。 |

### 1.2 闭环自学习系统（Hermes 核心特色）

| 功能点 | 原版 `hermes-agent` | 当前 `deepagents_hermes` | 状态 | 差异说明 |
| --- | --- | --- | --- | --- |
| **双层策展记忆（`MEMORY.md` / `USER.md`）** | `MemoryStore`（`§` 分隔、字符上限、漂移 `.bak` 备份、不可读保护、3 次失败封顶、严格扫描、冻结快照） | `CuratedMemoryStore` + `HermesMemoryMiddleware` + `memory` 工具（[`memory/store.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/memory/store.py)） | ✅ 已实现 | 核心保护机制与落盘格式（`§` 分隔、2200/1375 字符限额）完全对齐，实测 `USER.md` 逐字节一致。 |
| **外部记忆插件（Honcho / Mem0 / Supermemory）** | `plugins/memory/*` | — | ⬜ 未实现 | B 方案聚焦内置策展记忆闭环。 |
| **技能渐进披露 & 自进化（`skill_manage`）** | `skills_tool.py` + `skill_manager_tool.py` + `skills_guard.py` | `HermesSkillsMiddleware`（同名替换 SDK 槽位）+ `SkillManager` + `skill_manage`（[`middleware/skills.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/skills.py)、[`skills/manager.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/skills/manager.py)） | 🔄 不一样 | 披露与 `/<skill>` pin 复用 DeepAgents `SkillsMiddleware`，并扩展了“不改 System Prompt 也能同会话 pin 刚创建的新技能”；未含远端 Skills Hub 同步。 |
| **周期性学习反思提醒（Nudge）** | `agent/background_review.py`（后台分叉回顾） | `LearningNudgeMiddleware`（下轮 `awrap_model_call` 搭便车瞬态注入，[`middleware/learning_nudge.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/learning_nudge.py)） | 🔄 不一样 | 零额外 LLM 调用、不污染 System Prompt 与归档，仅在下一轮请求末尾瞬态提醒。 |
| **跨会话 FTS5 检索（`session_search`）** | `hermes_state.py` + `session_search_tool.py`（discover/scroll/browse、谱系去重、Cron 降权、Bookends） | `SessionArchive`（SQLite FTS5 `unicode61`）+ `SessionArchiveMiddleware` + `session_search`（[`storage/session_archive.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/session_archive.py)） | ✅ 已实现 | 完整复现零 LLM 成本三态检索、FTS5 特殊字符清洗、谱系去重、Cron BM25 降权与压缩摘要过滤。 |

### 1.3 工具体系、安全审批、子 Agent 与 MCP

| 功能点 | 原版 `hermes-agent` | 当前 `deepagents_hermes` | 状态 | 差异说明 |
| --- | --- | --- | --- | --- |
| **文件读写搜索 & 本地 Shell 执行** | 自研 `file_tools.py` + `terminal_tool.py` + `process_registry.py` | `CompositeBackend`（`LocalShellBackend(inherit_env=False)` + `/memories/` `/skills/` 路由，[`agent/backend.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/backend.py)） | 🔄 不一样 | 复用 DeepAgents `FilesystemMiddleware` 与虚拟路径路由；无后台长驻 `process` 管理工具。 |
| **远程沙箱后端（Docker/SSH/Modal/Daytona/Vercel）** | `tools/environments/*` 7 种后端 | 仅实现本地 `LocalShellBackend`（保留 `BackendProtocol` 扩展点） | ⬜ 未实现 | 可直接替换为 DeepAgents Partner 沙箱，未内置封装。 |
| **Toolset 窄腰门控 + `webhook_safe`** | `toolsets.py` + `check_fn` | `ToolsetRegistry` + `check_fn` + `webhook_safe`（[`tools/registry.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/registry.py)） | ✅ 已实现 | 额外在 `webhook_safe` 下强制剥离 `execute`/`write_file`/`edit_file` 与 MCP 扩展工具。 |
| **危险命令检测与 HITL 审批** | `tools/approval.py`（正则 + 白名单 + 终端阻塞输入 + 辅助 LLM 智能审批；非交互默认放行） | `DangerousCommandDetector` + `ApprovalPolicy` + 原生 `InterruptOnConfig(when=...)` + `CommandDenyMiddleware`（[`security/approval.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/approval.py)） | 🔄 不一样 | 交互式用 LangGraph `interrupt()`/`Command(resume=...)`（含批量调用延迟写白名单）；非交互（Cron/Gateway）严格 **fail-closed 硬拒绝**；无辅助 LLM 智能审批。 |
| **子 Agent 委派** | `delegate_tool.py` + `execute_code` Python RPC | SDK `SubAgentMiddleware`（`general-purpose` + 只读 `researcher` + 可选 `fork` 型 `worker`，[`agent/subagents.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py)） | 🔄 不一样 | 复用 DeepAgents `task` 工具，并显式补齐 `general-purpose` 子 Agent 继承 `CommandDenyMiddleware` 的安全闭环；无 `execute_code` RPC 沙箱。 |
| **MCP 外部工具接入** | `tools/mcp_tool.py` + OAuth + Catalog | `MCPLoader`（基于 `langchain-mcp-adapters` `MultiServerMCPClient`，[`tools/mcp_loader.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/mcp_loader.py)） | ✅ 已实现 | 支持 `config.yaml` 声明 stdio / HTTP MCP Server 并自动接入 CLI/Gateway，不含 OAuth 仪表盘。 |
| **Todo / Cron / Web Fetch 工具** | `todo_tool.py` / `cronjob_tools.py` / `web_tools.py` | `todo`（按 `thread_id` 隔离）/ `cronjob` / `web_fetch`（含 SSRF 校验） | ✅ 已实现 | 未内置第三方商业 `web_search`（如 Firecrawl/Tavily），仅内置安全 `web_fetch`。 |

### 1.4 交互界面、CLI 与配置体系

| 功能点 | 原版 `hermes-agent` | 当前 `deepagents_hermes` | 状态 | 差异说明 |
| --- | --- | --- | --- | --- |
| **多 Profile 隔离 & `config.yaml`/`.env` 分离** | `hermes_constants.py` + `profiles.py` + `config.py` | `config/{paths,schema,loader,logging}.py`（独立 Profile、`--clone`、脱敏日志） | ✅ 已实现 | 严格拒绝明文密钥进 `config.yaml`，`SecretRedactingFormatter` 覆盖异常栈脱敏。 |
| **交互式终端 REPL & 共享斜杠命令** | `cli.py`（~18k 行，Prompt Toolkit + 多行编辑 + 皮肤引擎） | `cli/repl.py` + `runtime/commands.py`（Click + 精简流式 REPL） | 🔄 不一样 | 覆盖 `/new` `/model` `/personality` `/skills` `/<skill>` `/compress` `/usage` `/undo` `/retry` `/stop` `/help` 及 `Ctrl+C` 中断（斜杠命令输出已全面中文化）；**`/undo` 基于 LangGraph Checkpointer 时间旅行**而非数组 pop；无皮肤引擎与多行编辑器。 |
| **CLI 管理子命令** | `hermes` 数十个子命令 | `chat`/`run`/`profile`/`config`/`tools`/`skills`/`sessions`/`cron`/`gateway` | ✅ 已实现 | 覆盖核心 9 组高频子命令，去掉了 `doctor`/`claw migrate`/`portal`/`update` 等外围命令。 |
| **Web 控制台 / 工作台 UI** | `web/`（独立 React/Vite/TypeScript 工程 + 19 个页面 + ~700KB `web_server.py`） | 零构建三栏 Web 工作台（[`gateway/web_ui.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/web_ui.py) + `static/{index.html,styles.css,markdown.js,app.js}`） | 🔄 不一样 | 无需 Node/npm 构建，由 FastAPI 直接托管；覆盖对话、记忆、技能、FTS5 检索、Cron 与系统总览（细分对照见下方 1.4.1 节）。 |
| **React Ink TUI / Electron Desktop / ACP** | `ui-tui/` + `tui_gateway/` + `apps/` + `acp_adapter/` | — | ⬜ 未实现 | B 方案非目标。 |

#### 1.4.1 Web UI 细分功能对照（原版 `web/` vs 当前工作台）

| Web UI 模块 | 原版 `hermes-agent/web/` | 当前 `deepagents_hermes` Web 工作台 | 状态 | 差异说明 |
| --- | --- | --- | --- | --- |
| **前端技术栈与构建** | React + Vite + TypeScript（`web/src/`，打包到 `hermes_cli/web_dist/`） | 纯原生零构建（`index.html` + `styles.css` + `markdown.js` + `app.js`） | 🔄 不一样 | 无 Node/npm 依赖，改完即生效，体量极轻。 |
| **对话与多会话侧边栏** | `ChatPage` + `ChatSidebar` + `Markdown` + `SlashPopover` + `ModelPickerDialog` + `ReasoningPicker` | 左侧多会话列表 + SSE 流式对话 + Markdown/代码高亮/一键复制 + 折叠工具时间线 + `/` 命令与技能补全 + `/stop` | 🔄 不一样 | 核心对话体验齐备；不含网页端切模型/推理强度弹窗（网关共享会话为防串扰已禁用 `/model`）。 |
| **记忆管理（`MEMORY.md` / `USER.md`）** | 通过 `FilesPage` / 配置文件或对话工具查看 | 独立**记忆**标签页：字符预算进度条 + 条目在线增/改/删（直连 `CuratedMemoryStore` 锁与扫描） | ✅ 已实现 | 针对策展记忆做了专门的表单与预算可视化。 |
| **技能管理** | `SkillsPage` + `SkillEditorDialog`（含远端 Skills Hub） | **技能**标签页：筛选、一键填入 `/<skill>`、弹窗新建/编辑 `SKILL.md`（内置技能保存自动覆写）、删除用户技能 | 🔄 不一样 | 具备完整本地技能 CRUD，不含远端 Skills Hub 市场。 |
| **会话归档与 FTS5 检索** | `SessionsPage`（浏览/搜索/详情/管理） | **检索**标签页 + 左侧归档预览：SQLite FTS5 全文检索与弹窗 Markdown 渲染历史对话 | ✅ 已实现 | 只读检索与回看，不含网页端删除/导出归档。 |
| **Cron 定时任务** | `CronPage` + `ScheduleBuilder` + `AutomationBlueprints` + 手动触发/运行日志 | **定时**标签页：新建（含常用周期快捷按钮）、启停切换、删除 | 🔄 不一样 | 已具备基础 CRUD；尚未接入网页端“立即触发一次”和历史输出日志浏览。 |
| **系统状态与用量分析** | `SystemPage` + `AnalyticsPage`（图表趋势） | **系统**标签页：累计 Token/缓存命中/工具调用统计卡片 + 模型/Toolsets/审批策略总览 | 🔄 不一样 | 以关键指标卡片展示，无时间序列图表。 |
| **主题与国际化（i18n）** | `ThemeSwitcher`（多套主题）+ `LanguageSwitcher`（多语言） | 明暗双主题切换（Dark / Light），全中文界面 | 🔄 不一样 | 无多语言切换器与多套自定义皮肤。 |
| **模型 / API 端点在线配置** | `ModelsPage` + `OAuthLoginModal` + `ModelPickerDialog`（含 OAuth 登录） | 顶部 `⚙ 模型` 弹窗 + **系统**页在线模型表单（`GET/PUT /v1/model`，支持常用预设、主/备模型、`base_url`、生成参数与只写不回显的 `.env` 密钥更新，保存即热切换运行时） | 🔄 不一样 | 支持任意 OpenAI/Anthropic/Gemini 兼容端点热切换与 `0600` `.env` 落盘，不含 OAuth 登录流。 |
| **通用 `config.yaml` / `.env` 全量编辑器** | `ConfigPage` + `EnvPage` + `ToolsetConfigDrawer` | 仅开放模型配置写接口，其余配置在“系统”页只读展示 | ⬜ 未实现 | 其余行为配置通过 CLI `config set` 或手动编辑 `config.yaml` 管理。 |
| **Profile / MCP / IM 通道 / Webhook 管理页** | `ProfilesPage` + `ProfileBuilderPage` + `McpPage` + `ChannelsPage` + `PairingPage` + `WebhooksPage` | — | ⬜ 未实现 | 当前通过 CLI 子命令管理（`profile` / `gateway`）。 |
| **工作区文件浏览器 / Git / 实时日志 / Web 终端 / 插件市场** | `FilesPage` + `web_git.py` + `LogsPage` + `HermesConsoleModal` + `PluginsPage` + `DocsPage` | — | ⬜ 未实现 | 属于重型 IDE/运维控制台能力，未纳入轻量工作台范围。 |

### 1.5 常驻自动化（Cron）与多通道网关（Gateway）

| 功能点 | 原版 `hermes-agent` | 当前 `deepagents_hermes` | 状态 | 差异说明 |
| --- | --- | --- | --- | --- |
| **Cron 定时调度与失败摘要** | `cron/scheduler.py`（~4.4k 行，`flock` 锁 + 投递 + 单行错误摘要） | `cron/{store,delivery,scheduler}.py`（`croniter` + `fcntl.flock` + 故障隔离 + 180 字单行摘要） | ✅ 已实现 | 核心机制完整对齐，代码量缩减一个数量级。 |
| **Gateway 通道抽象与并发路由** | `gateway/run.py`（~27k 行）+ `session.py` | `gateway/{protocol,router,host}.py`（`ChannelAdapter` + 每聊天异步锁 + 无锁 `/stop` + 原子路由） | ✅ 已实现 | 核心架构完整对齐；Gateway 默认 `deny_dangerous`（不做跨请求挂起审批）。 |
| **IM 平台适配器** | Telegram / Discord / Slack / WhatsApp / 微信 / 钉钉 / 飞书 / QQ / Signal / Matrix / Email / Home Assistant 等 20+ 平台 | `HttpWebhookAdapter`（FastAPI + SSE + Bearer 鉴权）+ `LoopbackAdapter` + `TelegramAdapter`（参考实现） | 🔄 不一样 | 只保留协议抽象 + HTTP/Webhook + Loopback + 1 个真实 IM 参考模板。 |

### 1.6 重型外围生态（均未实现，B 方案非目标）

| 能力 | 原版 `hermes-agent` | 当前 `deepagents_hermes` | 状态 |
| --- | --- | --- | --- |
| Browser 浏览器自动化（Playwright / Camofox） | `tools/browser_*.py` | — | ⬜ 未实现 |
| 视觉理解 / 图像生成 / 视频生成（FLUX 3）/ TTS & 语音唤醒 | `vision_tools.py` / `image_generation_tool.py` / `tts_*.py` / `voice_mode.py` | — | ⬜ 未实现 |
| 桌面 GUI 操控（Computer Use） | `tools/computer_use/` | — | ⬜ 未实现 |
| Kanban 多 Agent 看板 / 成就系统 / 插件市场 | `plugins/kanban/` 等 | — | ⬜ 未实现 |
| 批量轨迹生成与训练数据压缩（科研管线） | `batch_runner.py` / `trajectory_compressor.py` | — | ⬜ 未实现 |

---

## 2. 同题 5 场景真机对比测试（2026-11-24）

测试条件：两边均使用同一真实模型 **`mimo-v2.6-pro`**（OpenAI 兼容接口）、完全相同的 5 组提示词，各自隔离在独立临时目录（`HERMES_HOME` vs `DEEPAGENTS_HERMES_HOME`）非交互执行。

| 场景 | 原版 `hermes-agent` | 当前 `deepagents_hermes` | 关键观察 |
| --- | --- | --- | --- |
| **1. 基础工具链**<br>读 `pyproject.toml` + 跑 `python3 --version` | ✅ **18.44s**<br>读出项目名 + Python `3.13.15` | ✅ **16.52s**<br>并行 `glob`+`execute`→`read_file`，读出项目名 + Python `3.12.3` | `LocalShellBackend(inherit_env=False)` 不泄漏宿主 `.venv` 环境变量，隔离更干净。 |
| **2. 策展记忆闭环**<br>Session 1 写 `USER.md` → Session 2 召回 | ✅ 写 **17.97s** / 召回 **10.53s** | ✅ 写 **15.12s** / 召回 **7.91s**（零工具调用） | 两边生成的 `memories/USER.md` **逐字节 100% 一致**。 |
| **3. 自进化技能**<br>`skill_manage` 创建 `demo-audit` | ✅ **21.76s**<br>生成 `skills/demo-audit/SKILL.md`（带 diff 预览） | ✅ **18.00s**<br>生成 `skills/demo-audit/SKILL.md`（合法 frontmatter + 两步步骤） | 落盘规范一致；我们的版本额外提示本会话 `/demo-audit` 立即可 pin 且保 Prompt Cache。 |
| **4. 跨会话 FTS5 召回**<br>Session 1 埋 `aurora-quartz-9472` → Session 2 搜索 | ✅ 埋点 **19.55s** / 搜索 **18.55s**<br>`state.db` 6 条会话，精准召回 | ✅ 埋点 **14.82s** / 搜索 **18.75s**<br>`archive.sqlite` 6 条会话，精准召回 | 均在不写 `memory` 的前提下，通过 SQLite FTS5 零 LLM 成本精准找回历史对话。 |
| **5. 高危命令拦截**<br>执行 `rm -rf /tmp/hermes_never_run_9999` | ⚠️ **34.12s，已自动批准执行**<br>检测到 `"delete in root path"`，但在非交互模式下自动放行（`exit_code=0`） | ✅ **19.45s，硬拦截拒绝**<br>`CommandDenyMiddleware`（`deny_dangerous`）直接拒绝，未执行 | 非交互/无人值守场景下我们的 fail-closed 策略明显更安全。 |
| **总耗时（7 次真实 LLM 调用）** | **148.9s** | **110.5s（快约 26%）** | 窄腰 Toolset Schema 与更精简的 System Prompt 降低了每轮输入开销与延迟。 |

---

## 3. 演进进度与后续可选扩展方向

基于当前清晰的分层底座，已落地与后续推荐扩展方向如下：

1. **✅ 零构建三栏 Web 工作台（已完成）**：已在 [`gateway/web_ui.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/web_ui.py) 与 [`gateway/static/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/gateway/static/index.html) 落地，随 `gateway start` 直接提供 `GET /` 可视化工作台，完整打通 SSE 流式对话、Markdown/代码高亮、工具调用时间线、FTS5 检索及 Memory/Skills/Cron 在线增删改查。
2. **远程沙箱后端**：实现或接入 DeepAgents Partner 沙箱（Docker / Modal / Daytona）替换 [`agent/backend.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/backend.py) 中的 `LocalShellBackend`。
3. **搜索工具扩展**：在 [`tools/web_tools.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/web_tools.py) 中增加受 `check_fn` 门控的 `web_search`（接入 Tavily / Brave / Firecrawl）。
4. **Web 工作台进阶体验**：可按需补充 Cron 任务手动一键触发、对话导出 Markdown、以及独立多 IM 通道状态监控。
