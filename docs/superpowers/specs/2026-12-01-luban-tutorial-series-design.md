# Luban 源码学习与 Agent 实战教程系列设计文档

> 日期：2026-12-01  
> 产出目录：`docs/tutorial/`（共 9 篇：`00-README.md` ~ `08-build-your-own-agent.md`）  
> 目标读者：希望通过精读 Luban 真实源码掌握生产级 AI Agent 工程方法，并能独立构建其他领域 Agent 应用的开发者

---

## 1. 背景与目标（Intent & Why）

当前仓库已有的 `docs/00`～`05` 文档是早期 `deepagents_hermes` 原型阶段的调研笔记，大量路径指向旧目录（`src/deepagents_hermes/`、`cron/`、`gateway/`），已无法作为当前 `luban/` 代码库的学习指南。

本教程系列以当前真实的 `luban/` 扁平源码为基础，把**「从入口一路追到底层调用链」**与**「架构原理 + 核心源码精读 + 动手实验 + 迁移方法论」**融为一体，帮助读者：
1. 彻底理解 Luban 的全部核心功能与日常用法；
2. 掌握一个生产级 Agent 的分层架构、模块职责边界与关键工程权衡；
3. 读懂关键源码（而非流于概念），能够自信修改/扩展 Luban；
4. 提炼出可复用的 Agent 工程骨架，能够从零独立搭建其他垂直领域的 Agent 应用。

### Goals（目标）
- **100% 对齐当前真实代码**：所有文件路径、类名、函数签名、行号和配置字段必须与当前 `luban/` 源码一致，全部采用可点击的相对 Markdown 链接（如 `[session.py](../../luban/runtime/session.py)`，便于 GitHub 与本地 IDE 通用跳转）。
- **先全景调用链、再专题深挖、最后迁移实战**：用 `01` 跑通一条消息的完整一生，用 `02`~`07` 拆解 6 大可复用工程能力，用 `08` 收束为独立开发新 Agent 的设计蓝图。
- **统一清晰的四段式单篇模板**：每篇专题（`02`~`07`）均包含：
  1. **为什么这样设计**（要解决什么工程痛点 + 方案权衡）
  2. **调用链 / 架构图**（Mermaid `flowchart` 或 `sequenceDiagram`，遵守标准语法）
  3. **核心源码精读**（只摘录最关键的 10~30 行代码片段 + 逐段解读 + 精确源码路径）
  4. **动手小实验 & 迁移要点**（给出一个可在 5 分钟内验证的小改动或测试命令，并总结迁移到新 Agent 时的复用准则）
- **篇幅克制、高信息密度**：每篇控制在 **180~280 行**左右，拒绝复制粘贴整文件代码，拒绝空泛概念堆砌。

### Non-Goals（非目标）
- 不修改或删除旧的 `docs/00`～`07` 历史调研与评测报告（保留历史档案，避免破坏已有引用）。
- 不在本教程编写任务中改动任何 `luban/` 业务代码（纯文档建设 + 在 `README.md` 文档表中挂入入口链接）。
- 不逐行翻译第三方库（LangChain / LangGraph / DeepAgents / FastAPI）的官方文档，只聚焦 Luban 如何使用与扩展它们。

### Anti-Goals（反目标）
- **禁止脱离代码的“空气文档”**：不允许出现臆造的函数名、旧的 `dhermes` / `deepagents_hermes` 文件路径或过时 UI 描述。
- **禁止字典式流水账**：不能把教程写成“每个文件列个函数清单”，必须始终讲清“为什么这样设计、数据怎么流转、不这样做会踩什么坑”。

---

## 2. 备选方案与选型（Approaches）

| 方案 | 结构 | 取舍 |
| :--- | :--- | :--- |
| **方案 1（已选定）** | `00` 总览 + `01` 全链路追踪 + `02`~`07` 6 大工程专题 + `08` 从零构建新 Agent（共 9 篇） | 兼顾“端到端调用链”与“可复用工程能力精读”，每篇聚焦、可独立阅读又层层递进 |
| **方案 2** | 5 篇轻量速通版 | 阅读快，但单篇塞入过多跨层内容，无法同时兼顾源码精读与迁移练习 |
| **方案 3** | 按 `luban/` 每个子目录写 1 篇（11+ 篇） | 割裂跨模块的真实数据流，读完只见树木不见森林，不利于独立搭建新 Agent |

---

## 3. 9 篇教程详细目录与源码锚点

所有文件位于 `docs/tutorial/`，并在 `README.md` 第 4 节文档表中添加置顶入口链接。

1. **`docs/tutorial/00-README.md`（教程总览与学习地图）**
   - 内容：Luban 核心能力地图、6 层架构全景图（Mermaid）、快速启动验证（`luban` / `luban web` / `pytest`）、按读者目标推荐的阅读路线、9 篇教程索引表。
2. **`docs/tutorial/01-request-lifecycle.md`（一条消息的完整一生：从入口到底层调用链）**
   - 核心源码锚点：`luban/cli/app.py`、`luban/cli/repl.py`、`luban/web/server.py`（`/v1/chat` SSE）、`luban/runtime/session.py`（`run_turn`）、`luban/agent/factory.py`、`luban/storage/session_archive.py`。
   - 重点：用一张完整的 `sequenceDiagram` 串起 CLI/Web 两条入口如何汇聚到同一个 `AgentSessionRuntime.run_turn()`，以及流式事件（`TextDelta` / `ToolCallStart` / `ToolCallResult` / `TurnCompleted`）如何原路推回终端和浏览器。
3. **`docs/tutorial/02-config-and-architecture.md`（扁平分层架构、配置模型与密钥隔离）**
   - 核心源码锚点：`luban/config/schema.py`（`HermesConfig`、`LoopConfig`、`MemoryConfig` 等）、`luban/config/paths.py`、`luban/config/loader.py`（`0600` `.env` 原子写）、`luban/config/logging.py`（`redact_secrets`）。
   - 重点：为什么严格单向依赖（防止 `cli` ↔ `web` 循环导入的实战案例：`input_expander.py` 下沉到 `runtime/`）、配置与密钥分离、日志脱敏。
4. **`docs/tutorial/03-agent-assembly-and-middleware.md`（Agent 装配、CompositeBackend 与中间件插槽）**
   - 核心源码锚点：`luban/agent/factory.py`（`build_hermes_agent`）、`luban/agent/backend.py`、`luban/agent/models.py`（`create_chat_model` / `unwrap_chat_model`）、`luban/middleware/context.py`。
   - 重点：DeepAgents 中间件装配顺序为何至关重要、同名槽位原地替换（`FilesystemMiddleware`、`SkillsMiddleware`）、`RunnableWithFallbacks` 拆包、`CompositeBackend` 虚拟路径与权限边界。
5. **`docs/tutorial/04-tools-mcp-and-security.md`（窄腰工具体系、MCP 热加载与安全防线）**
   - 核心源码锚点：`luban/tools/registry.py`（`ToolsetRegistry` + `check_fn`）、`luban/tools/mcp_loader.py`、`luban/tools/web_tools.py`（SSRF 防护）、`luban/security/command_detector.py`、`luban/security/approval.py`、`luban/security/threat_scanner.py`、`luban/middleware/command_deny.py`。
   - 重点：窄腰工具哲学、MCP `stdio`/`streamable_http`/`sse` 接入与运行时热重载、CLI 交互式 HITL 审批 vs Web 非交互拦截。
6. **`docs/tutorial/05-memory-skills-and-archive.md`（记忆系统、渐进式技能、学习反思与 FTS5 归档）**
   - 核心源码锚点：`luban/memory/store.py`（文件锁、原子写、Drift Guard、单轮失败封顶）、`luban/middleware/memory.py`（首轮冻结保 Cache）、`luban/middleware/learning_nudge.py`（下轮搭便车瞬态注入）、`luban/skills/manager.py`、`luban/middleware/skills.py`（同会话 Pin 不破 Cache）、`luban/storage/session_archive.py`（SQLite FTS5 + 压缩谱系去重）。
   - 重点：为什么“会话内 Prompt Cache 守恒”统领了整个记忆和技能模块的设计。
7. **`docs/tutorial/06-reliable-runtime-and-reviewer.md`（生产级运行时：有界循环熔断、状态修补、独立评审与可观测性）**
   - 核心源码锚点：`luban/middleware/loop_guard.py`（`ContextVar` 隔离、`max_iterations`、`GraphBubbleUp` 透传、`execute` 非零退出码检测）、`luban/runtime/session.py`（`max_turn_seconds` HITL 暂停计时、`_repair_interrupted_turn` 闭合 `tool_calls`）、`luban/tools/git_readonly_tool.py`、`luban/agent/subagents.py`（隔离只读 `reviewer`）、`luban/runtime/commands.py`（`/review` 等斜杠命令）、`luban/storage/models.py`（`runs` 表）。
   - 重点：直接呼应 `docs/GEMINI_zh.md` 的 Guard + Review + Observability 原则，讲清不修补 `tool_calls` 为什么会导致 HTTP 400、为什么不能用单例实例属性存并发计数器。
8. **`docs/tutorial/07-cli-and-web-workbench.md`（双端交互层：CLI REPL 与零构建模块化 Web 工作台）**
   - 核心源码锚点：`luban/cli/repl.py`、`luban/cli/tui.py`、`luban/runtime/input_expander.py`（`@path` / `!cmd`）、`luban/web/server.py`、`luban/web/web_ui.py`、`luban/web/providers.py`、`luban/web/static/{app,sidebar,composer,inspector,providers,markdown}.js`。
   - 重点：如何让 CLI 和 Web 共享同一套运行时逻辑；零构建前端如何靠 `window.DH` 保持 6 模块清晰拆分、增量 DOM + `requestAnimationFrame` 消除流式闪烁，以及 `GET/PUT /v1/config` 单一配置源设计。
9. **`docs/tutorial/08-build-your-own-agent.md`（从零搭建你自己的 Agent 应用：可复用架构蓝图）**
   - 内容：将前 7 篇抽象为一张「从 0 到 1 构建生产级 Agent 的 6 步清单」（领域边界与窄腰工具 → 配置与密钥层 → 最小单 Agent + 中间件骨架 → 有界循环与安全护栏 → 分层记忆与评估测试 → CLI/Web 双端暴露），并以一个具体的非编码场景示例（如“本地文档研究与报告助手”）演示如何复用 Luban 的模块模式快速搭建。

---

## 4. 质量与验证标准

- **链接与路径校验**：写完后通过脚本自动验证 `docs/tutorial/*.md` 中所有相对文件链接（`../../luban/...`、`./0x-...`）均指向真实存在的文件，零死链。
- **代码真实性校验**：每篇引用的类名、函数名、配置项名均通过真实读取当前 `luban/` 源码确认，不凭记忆编造。
- **Mermaid 语法规范**：只使用标准 `flowchart` / `sequenceDiagram`，含括号或特殊字符的节点标签统一用双引号包裹，不使用 HTML 标签。
- **现有测试零回归**：只改动文档文件（`docs/tutorial/*` 与 `README.md`），不破坏任何代码与测试。
