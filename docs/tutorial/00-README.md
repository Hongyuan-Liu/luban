# Luban 源码学习与 Agent 实战教程

> 基于真实 `luban/` 扁平源码编写的生产级 AI Agent 工程教程。  
> 从一条消息的完整调用链出发，拆解配置、装配、工具安全、记忆技能、有界运行时与双端交互 6 大核心能力，最后收束为从零搭建垂直领域 Agent 的可复用蓝图。

---

## 1. 这套教程解决什么问题

阅读 AI Agent 开源项目时，最常见的两个困境是：要么只看到顶层概念图却落不到代码，要么一头扎进几千行文件里迷失方向。

Luban（鲁班）基于 `deepagents==0.7.41` + LangChain / LangGraph 原语构建，代码量克制但完整实现了生产级本地 Agent 的全部核心工程机制。本教程全部锚定当前真实源码，带你完成四件事：

1. **看懂全貌**：用一条用户消息打通 CLI、Web、Runtime、LangGraph、Middleware、Storage 的完整调用链；
2. **理解权衡**：不止讲“怎么写”，更讲清“为什么这样设计、不这样做会踩什么坑”（如 Prompt Cache 守恒、并发状态隔离、中断 `tool_calls` 修补）；
3. **精读源码**：每章只摘录最关键的 10–30 行核心代码，配合精确源码路径与 5 分钟可跑通的本地实验；
4. **迁移复用**：提炼出不绑定编程场景的 Agent 工程骨架，帮助你独立构建其他领域的 Agent 应用。

---

## 2. Luban 核心能力地图

| 能力域 | 核心源码目录 | 关键工程特性 |
| :--- | :--- | :--- |
| **双端交互入口** | [luban/cli/](../../luban/cli/)、[luban/web/](../../luban/web/) | Rich + Prompt Toolkit 终端 TUI、零构建三栏 Web 工作台、统一配置中心、无闪烁 SSE 流式输出 |
| **统一会话运行时** | [luban/runtime/](../../luban/runtime/) | `AgentSessionRuntime` 异步事件流、HITL 暂停恢复、`/undo` `/retry` `/compress` `/review`、中断状态修补 |
| **Agent 装配与后端** | [luban/agent/](../../luban/agent/) | `build_hermes_agent` 统一装配、`CompositeBackend` 虚拟路径沙箱、多模型 Fallback、只读 `reviewer` 子代理 |
| **中间件管线** | [luban/middleware/](../../luban/middleware/) | 冻结上下文与记忆、学习反思搭便车提醒、渐进技能 Pin、有界循环熔断、增量归档、非交互拦截 |
| **工具与安全防线** | [luban/tools/](../../luban/tools/)、[luban/security/](../../luban/security/) | 窄腰工具注册表、MCP 热加载、SSRF 防护 `web_fetch`、高危命令正则检测与 `[y/s/a/n/e]` 审批 |
| **记忆、技能与归档** | [luban/memory/](../../luban/memory/)、[luban/skills/](../../luban/skills/)、[luban/storage/](../../luban/storage/) | `MEMORY.md`/`USER.md` 字符预算与文件锁、`SKILL.md` 渐进披露、SQLite Checkpointer + FTS5 全文归档 |
| **配置与密钥底座** | [luban/config/](../../luban/config/) | Pydantic v2 配置模型、`~/.luban/config.yaml` 与 `0600` `.env` 物理隔离、日志/异常全链路密钥脱敏 |

---

## 3. 6 层扁平架构全景图

Luban 采用严格的**单向分层依赖**：上层只依赖下层，同层入口（`cli/` 与 `web/`）绝不互相耦合，所有共享编排逻辑下沉至 `runtime/`，所有基础契约沉淀在 `config/`。

```mermaid
flowchart TD
    L6["L6 入口层: cli/ (TUI 与 Click 命令) | web/ (FastAPI 与零构建前端)"]
    L5["L5 运行时层: runtime/ (AgentSessionRuntime, RuntimeEvent, 斜杠命令, input_expander)"]
    L4["L4 装配层: agent/ (build_hermes_agent, CompositeBackend, Models, SubAgents)"]
    L3["L3 扩展层: middleware/ (7 个核心中间件) | tools/ (ToolsetRegistry, MCP, web_fetch)"]
    L2["L2 领域层: memory/ | skills/ | security/ | storage/"]
    L1["L1 基础层: config/ (HermesPaths, HermesConfig, 0600 .env, redact_secrets)"]
    SDK["底层框架: DeepAgents 0.7.41 + LangChain / LangGraph"]

    L6 --> L5
    L5 --> L4
    L4 --> L3
    L3 --> L2
    L2 --> L1
    L4 --> SDK
```

> 关键设计直觉：`cli/` 和 `web/` 本质上只是 `AgentSessionRuntime` 的两层“薄皮肤”——前者把 `RuntimeEvent` 渲染成终端流与交互审批，后者把同一种 `RuntimeEvent` 编码为 SSE 事件流发给浏览器。

---

## 4. 5 分钟快速启动与离线验证

在开始精读源码前，建议先确认本地环境能正常跑通 CLI、Web 与离线测试套件。所有离线单元测试均无需外部 API Key。

### 4.1 离线测试与代码检查（推荐第一步）

```bash
# 运行完整离线单元与集成测试（零外部网络请求，无需 API Key）
.venv/bin/pytest -q -W error

# 静态代码与格式检查
.venv/bin/ruff check luban tests
```

### 4.2 启动交互式终端或 Web 工作台

```bash
# 查看 CLI 帮助与子命令结构
luban --help

# 查看当前生效配置（行为配置位于 ~/.luban/config.yaml，密钥独立存于 ~/.luban/.env）
luban config show

# 启动交互式终端 TUI（首次使用可先启动 luban web 配置模型与 API Key）
luban

# 启动本地三栏 Web 工作台（默认监听 http://127.0.0.1:8765）
luban web

# 单次非交互执行（适合脚本化调用与评测）
luban run "列出当前工作区根目录的文件" --workspace .
```

---

## 5. 按目标推荐的阅读路线

不同背景的读者可以按需选择切入路径，而不必机械从头翻到尾：

- **路线 A：想快速理解项目全貌并开始二次开发**  
  按顺序通读：`01` → `02` → `03` → `04` → `06`。读完即可看懂全部请求流向，并安全地新增工具、中间件或配置项。
- **路线 B：专注研究生产级 Agent 工程机制（Cache / 记忆 / 熔断 / 评审）**  
  直奔核心专题：`01` → `03` → `05` → `06`。重点吸收 Prompt Cache 守恒、有界记忆、并发 `ContextVar` 熔断与 `tool_calls` 状态修补。
- **路线 C：计划从零搭建一个全新领域的 Agent 应用**  
  先看骨架再看蓝图：`01` → `02` → `04` → `08`，遇到具体子系统（如记忆、Web 流式渲染）再回头查阅 `05`、`06`、`07`。

---

## 6. 读源码前先对齐 6 个核心术语

在正式进入第 01 章之前，先对齐 Luban 代码中反复出现的 6 个关键概念，阅读源码时就能一眼看穿字段意图：

| 术语 / 标识符 | 真实含义 | 常见误区与关键区别 |
| :--- | :--- | :--- |
| **`thread_id` vs `session_id`** | `thread_id` 是 LangGraph Checkpointer 的对话线程键；`session_id` 是 `SessionArchive` 里的归档分段 ID | 同一个 `thread_id` 在触发 `/compress` 或自动压缩后会切分出新的 `session_id`（通过父子谱系关联），两者不是 1:1 |
| **`HermesAgentBundle`** | [factory.py](../../luban/agent/factory.py) 返回的装配产物，打包了编译后的 `graph`、`backend`、`memory_store`、`skill_manager`、`approval_policy`、`session_archive` | 运行时切换模型或配置时，只需重建整个 `HermesAgentBundle` 并继承旧的审批白名单，无需重启进程 |
| **`RuntimeEvent`** | [events.py](../../luban/runtime/events.py) 定义的 7 种不可变事件（`TextDelta`、`ToolCallStart`、`ToolCallResult`、`ApprovalRequired`、`StatusNotice`、`TurnCompleted`、`TurnError`） | 运行时只产出事件，不碰终端打印也不碰 HTTP/SSE 编码，保证 CLI 与 Web 行为严格一致 |
| **Prompt Cache 守恒** | 在单会话生命周期内冻结系统上下文、记忆快照与技能索引，避免每轮改写 System Prompt 导致前缀缓存失效 | 记忆更新和反思提醒不会原地改写系统提示词，而是延迟到下一轮或以瞬态消息搭便车注入 |
| **窄腰工具体系** | 只给模型极少数高正交的基础原语（文件读写、Shell、检索、记忆、技能），拒绝堆砌几十个重叠工具 | 工具数量越少，模型选择越稳定、System Prompt 越短、安全审计面也越小 |
| **双轨 SQLite** | `checkpoints.sqlite`（LangGraph 状态机快照，支撑 `/undo` `/retry`）+ `archive.sqlite`（FTS5 全文检索 + `runs` 单轮遥测） | 前者面向图状态恢复，后者面向人类浏览、零 LLM 成本检索与可观测性统计，各司其职 |

---

## 7. 教程完整目录（共 9 篇）

| 章节 | 标题 | 核心源码锚点 | 学完你将掌握 |
| :---: | :--- | :--- | :--- |
| **00** | [教程总览与学习地图](./00-README.md) | [README.md](../../README.md) | Luban 全局能力地图、6 层依赖结构与本地验证方式 |
| **01** | [一条消息的完整一生：从入口到底层调用链](./01-request-lifecycle.md) | [app.py](../../luban/cli/app.py)、[repl.py](../../luban/cli/repl.py)、[server.py](../../luban/web/server.py)、[session.py](../../luban/runtime/session.py) | CLI/Web 如何汇聚到 `run_turn()` 及事件如何流式回传 |
| **02** | [扁平分层架构、配置模型与密钥隔离](./02-config-and-architecture.md) | [schema.py](../../luban/config/schema.py)、[paths.py](../../luban/config/paths.py)、[loader.py](../../luban/config/loader.py)、[logging.py](../../luban/config/logging.py) | 单向依赖治理、Pydantic 配置、`0600` `.env` 与日志脱敏 |
| **03** | [Agent 装配、CompositeBackend 与中间件插槽](./03-agent-assembly-and-middleware.md) | [factory.py](../../luban/agent/factory.py)、[backend.py](../../luban/agent/backend.py)、[models.py](../../luban/agent/models.py)、[context.py](../../luban/middleware/context.py) | 中间件装配顺序、槽位原地替换、Fallback 拆包与沙箱边界 |
| **04** | [窄腰工具体系、MCP 热加载与安全防线](./04-tools-mcp-and-security.md) | [registry.py](../../luban/tools/registry.py)、[mcp_loader.py](../../luban/tools/mcp_loader.py)、[command_detector.py](../../luban/security/command_detector.py)、[approval.py](../../luban/security/approval.py) | 窄腰工具设计、MCP 接入、SSRF 防护与双端高危命令拦截 |
| **05** | [记忆系统、渐进式技能、学习反思与 FTS5 归档](./05-memory-skills-and-archive.md) | [store.py](../../luban/memory/store.py)、[memory.py](../../luban/middleware/memory.py)、[skills.py](../../luban/middleware/skills.py)、[session_archive.py](../../luban/storage/session_archive.py) | Prompt Cache 守恒如何统领记忆冻结、技能 Pin 与增量归档 |
| **06** | [生产级运行时：有界循环熔断、状态修补、独立评审与可观测性](./06-reliable-runtime-and-reviewer.md) | [loop_guard.py](../../luban/middleware/loop_guard.py)、[session.py](../../luban/runtime/session.py)、[subagents.py](../../luban/agent/subagents.py)、[models.py](../../luban/storage/models.py) | `ContextVar` 熔断、中断 `tool_calls` 修补、只读 `reviewer` 与 `runs` 遥测 |
| **07** | [双端交互层：CLI REPL 与零构建模块化 Web 工作台](./07-cli-and-web-workbench.md) | [tui.py](../../luban/cli/tui.py)、[input_expander.py](../../luban/runtime/input_expander.py)、[web_ui.py](../../luban/web/web_ui.py)、[app.js](../../luban/web/static/app.js) | `@path`/`!cmd` 展开、零构建前端模块化与无闪烁流式渲染 |
| **08** | [从零搭建你自己的 Agent 应用：可复用架构蓝图](./08-build-your-own-agent.md) | 全栈方法论总结 | 6 步构建清单 + 非编码领域 Agent（本地文档研究助手）实战蓝图 |

---

## 8. 延伸阅读

- 日常使用与命令速查：[docs/USAGE.md](../USAGE.md)
- 项目架构演进路线：[docs/ROADMAP.md](../ROADMAP.md)
- 准备好了？直接进入 **[第 01 章：一条消息的完整一生](./01-request-lifecycle.md)**，从真实入口一路追到底层！
