# 从「静态多智能体路由」到「通用 Agent 架构」：Luban 范式演进与代码导读

如果你之前做过基于 LangChain / LangGraph 的智能体项目，大概率非常熟悉这样一种经典架构：**1 个主智能体（Supervisor / Router）+ N 个按业务划分的子智能体（如规划、检索、编码、报告），每个子智能体写死一套 System Prompt 并绑定若干专用工具**。

当你打开 Luban 的代码库时，会明显感觉到这套思路变了——系统不再围绕“拆几个业务角色”来组织，而是围绕**通用能力底座、动态技能、上下文隔离、横切中间件与持久化运行时**来构建。

本文系统梳理这两种范式的本质差异，并将每一条设计思想精准映射到 Luban 的真实源码，帮助你把既有的 LangChain 经验平滑迁移到现代通用 Agent（DeepAgents / Claude Code 一代）的工程架构上。

---

## 1. 为什么传统「静态多智能体路由」会遇到瓶颈？

在早期模型推理与工具使用能力较弱时，把大任务拆成 3~5 个职责单一的子智能体是非常有效的手段：每个子智能体提示词短、工具少、不容易跑偏。但随着任务复杂度上升，这种架构会逐渐暴露 4 个结构性瓶颈：

1. **能力扩展成本高**：每增加一类新任务，就要改 Python 代码——加一个 SubAgent、写一段 Prompt、注册一组工具、还要改 Supervisor 的路由说明。
2. **路由与交接损耗大**：主代理把任务交给子代理时，往往只能传一段摘要；子代理缺上下文容易答非所问，而把完整历史全塞进去又会迅速撑爆 Token。
3. **跨领域组合僵化**：真实工程任务常常是混合型的（例如“查一下昨天的报错日志 → 定位代码里的竞态条件 → 修完补单测 → 顺便更新文档”），很难被切进某一个固定业务角色。
4. **工程治理散落各处**：防死循环、高危命令拦截、长期记忆注入、Token 统计与对话归档这些横切关注点，如果不抽象成独立层，就会被迫揉进每个节点的 Prompt 或 Graph 分支里。

```mermaid
flowchart LR
    subgraph Old["传统范式：静态多智能体路由"]
        direction TB
        Sup["Supervisor 主代理<br/>（写死路由提示词）"]
        Sup --> A1["业务子代理 A<br/>固定 Prompt + 专用工具"]
        Sup --> A2["业务子代理 B<br/>固定 Prompt + 专用工具"]
        Sup --> A3["业务子代理 C<br/>固定 Prompt + 专用工具"]
        Sup --> A4["业务子代理 D<br/>固定 Prompt + 专用工具"]
    end

    subgraph New["Luban 范式：强通用主核 + 动态扩展 + 横切治理"]
        direction TB
        MW["正交 Middleware 管道<br/>（上下文 / 记忆 / 技能 / 熔断 / 审批 / 归档）"]
        Core["通用主 Agent<br/>（极简基础 Prompt + 文件/Shell/Web/MCP 原语）"]
        Skills["动态 Skills（SKILL.md）<br/>按需加载 · 可自进化"]
        Iso["隔离型 SubAgents<br/>（只读调研 / 独立审校 / 重任务隔离舱）"]
        MW --> Core
        Core <--> Skills
        Core <--> Iso
    end
```

---

## 2. 新旧范式全景对照

| 维度 | 传统 LangChain 静态多智能体 | Luban（DeepAgents 通用 Agent 范式） |
| :--- | :--- | :--- |
| **底层框架** | LangChain + 手写 LangGraph 路由图 | 依然是 LangChain + LangGraph（由 `deepagents` 封装通用执行循环） |
| **能力扩展方式** | 新增 SubAgent 类 + 写死 Prompt + 绑专用工具 | 通用底座原语（文件 / Shell / Web / MCP）+ 声明式 `SKILL.md` |
| **子智能体分工依据** | 按**业务角色**划分（如客服、分析、写作） | 按**上下文隔离**与**权限沙箱**划分（如只读调研、独立代码审查） |
| **提示词组织** | 超长静态 System Prompt 写死在代码中 | 7 行极简基础 Prompt + 各 Middleware 按需冻结注入 |
| **安全与可靠性控制** | 靠 Prompt 叮嘱或在工具内零散加 `if` | 统一 `ApprovalPolicy` + `CommandDenyMiddleware` + `LoopGuardMiddleware` |
| **执行形态** | 单次 `invoke()` 跑完即止的脚本/流水线 | 持久化会话 Runtime（支持 HITL 挂起审批、`/undo`、`/compress`、热切换） |
| **记忆与学习** | 无持久化或简单向量检索 | 双轨 SQLite（Checkpoint + FTS5 归档）+ 策展式 `MEMORY.md` + 自建技能 |

---

## 3. 核心演进一：能力扩展从「写死子智能体」→「通用原语 + 动态 Skills」

### 3.1 通用底座原语 + 虚拟文件系统

现代 Coding / Research Agent 的第一原则是：**与其为 100 种任务写 100 个专用工具，不如把“读写文件 + 检索 + Shell + 网络”这组图灵完备的原语做到安全、可控、好用**。

在 Luban 中，文件与 Shell 能力并不是让 Agent 裸调宿主机 `os`/`subprocess`，而是由 [luban/agent/backend.py](../luban/agent/backend.py) 组装为 `CompositeBackend`：

* **虚拟根路径 `/`** 映射到当前项目 `workspace_dir`，所有路径解析都经过防逃逸校验（`_normalize_search_root`）；
* **细粒度读写权限**（`FilesystemPermission`）由 `build_luban_backend()` 统一生成，既支持只读模式（`read_only=True`），也支持把额外的技能目录以只读方式挂载进虚拟路径（`mount_extra_skill_dirs`）；
* **高性能搜索**：内置 `ripgrep` 优先的正则/字面量搜索与结果数量上限保护。

领域工具则通过 [luban/tools/registry.py](../luban/tools/registry.py) 的窄腰 `ToolsetRegistry` 按 `check_fn` 条件按需挂载，包括长期记忆（`memory`）、技能管理（`skill_manage`）、历史会话检索（`session_search`）、带 SSRF 防护的网页抓取（`web_fetch`）以及可选的 MCP 外部工具（[mcp_loader.py](../luban/tools/mcp_loader.py)）。

### 3.2 用 `SKILL.md` 取代“业务子智能体 Prompt”

专业领域的工作流和 SOP（例如“如何规范地写一份重构方案”“如何排查某类线上故障”“如何创建新技能”）不再写死在 Python 代码里，而是以 **Skill** 的形式存放在磁盘上：

* **技能发现与安全校验**：[luban/skills/manager.py](../luban/skills/manager.py) 中的 `SkillManager` 负责扫描技能目录、校验 YAML frontmatter、限制路径不越界，并通过 [ThreatScanner](../luban/security/threat_scanner.py) 扫描潜在的 Prompt 注入和凭证泄露。
* **技能包安装生态**：[luban/skills/installer.py](../luban/skills/installer.py) 支持直接从 GitHub `owner/repo`、Git URL 或本地目录安装和卸载技能包。
* **自进化闭环**：通过 [skill_manage_tool.py](../luban/tools/skill_manage_tool.py) 和 [LearningNudgeMiddleware](../luban/middleware/learning_nudge.py)，Agent 在解决复杂问题后，可以把可复用的经验沉淀成新的 `SKILL.md`，下次直接复用，而无需开发者修改一行 Agent 代码。

### 3.3 为什么强调「会话冻结」与 Prompt Cache？

如果把项目规则、长期记忆、技能目录每轮都重新读取并拼进 System Prompt，一旦中途写入了一条新记忆，整个 System Prompt 前缀就会变化，导致 LLM 的 **Prompt Cache 全部失效**（延迟飙升、费用翻倍）。

Luban 的做法非常克制（见 [LubanContextMiddleware](../luban/middleware/context.py)、[LubanMemoryMiddleware](../luban/middleware/memory.py)、[LubanSkillsMiddleware](../luban/middleware/skills.py)）：

* 在**会话第一轮（`before_agent`）**加载项目上下文（`LUBAN.md` / `CLAUDE.md` / `AGENTS.md`）、长期记忆（`MEMORY.md` / `USER.md`）和技能索引，并把渲染好的文本块**冻结在当前 thread 的私有 State 中**；
* 同一会话后续轮次始终复用这份冻结前缀，确保 Prompt Cache 高命中率；
* 新写入的记忆/技能会立刻落盘，在**下一次新会话**生效。

---

## 4. 核心演进二：子智能体从「按业务分工」→「按上下文隔离与权限沙箱分工」

Luban 并没有抛弃子智能体，而是在 [luban/agent/subagents.py](../luban/agent/subagents.py) 中彻底重构了子智能体的定位：

| 子智能体 | 定位（解决什么问题） | 权限与工具边界 | 上下文模式 |
| :--- | :--- | :--- | :--- |
| **`general-purpose`** | **重任务上下文隔离舱**：把会产生大量中间日志/文件读取的子任务隔离出去，只把结果摘要带回主对话 | 继承主 Agent 的技能、安全策略、熔断器和 Fallback 模型 | `isolated`（独立干净上下文） |
| **`researcher`** | **只读调研员**：在大规模代码库、历史会话或外部网页中做广泛信息采集，避免污染主上下文 | 严格只读文件工具（`ls/read_file/glob/grep`）+ `session_search` + `web_fetch` | `isolated` |
| **`reviewer`** | **独立代码审校者**：消除主 Agent“自己写的代码自己护短”的确认偏误，独立验证改动与边界条件 | 严格只读文件工具 + 只读 [`git_inspect`](../luban/tools/git_readonly_tool.py)，**严禁写文件和执行 Shell** | `isolated` |
| **`worker`**（可选） | **分叉执行器**：需要继承当前上下文背景去并行推进某个子任务时启用 | 受主安全策略与熔断约束 | `fork` |

这里有两条非常关键的工程原则：

1. **隔离优先于分工**：日常局部改代码、修 Bug，主 Agent 直接自己动手（见 [factory.py](../luban/agent/factory.py#L52-L53) 的指引），只有需要**上下文隔离**或**独立视角/只读沙箱**时才派发子代理。
2. **安全护栏强制下传**：所有子代理都显式挂载了与主代理一致的 `ApprovalPolicy`、`CommandDenyMiddleware` 和 `LoopGuardMiddleware`，防止“主代理拦住了高危命令，却被子代理绕过执行”。

---

## 5. 核心演进三：工程治理从「Prompt/Graph 硬编码」→「正交 Middleware 栈」

如果你用过 FastAPI / Django / Express 的中间件，就会立刻明白 Luban 的 [luban/middleware/](../luban/middleware/__init__.py) 在做什么：它把所有**与具体业务无关、但对可靠性和可观测性至关重要的横切能力**，拆成彼此正交的 `AgentMiddleware`。

每个中间件可以在 Agent 生命周期的不同钩子上切入：
* `before_agent` / `abefore_agent`：本轮开始前（如首轮冻结记忆、重置计数器）；
* `wrap_model_call` / `awrap_model_call`：包裹每次 LLM 调用（如注入冻结的 System Block、模型降级 Fallback、统计迭代次数）；
* `wrap_tool_call` / `awrap_tool_call`：包裹每次工具调用（如拦截高危 Shell、统计连续失败次数并熔断）；
* `after_agent` / `aafter_agent`：本轮结束后（如异步归档消息与 Token 用量、判断是否注入反思轻推）。

在 [luban/agent/factory.py](../luban/agent/factory.py#L199-L272) 中，主 Agent 装配了完整的 **10 层中间件管道**：

```mermaid
flowchart TD
    In(["用户输入 / Runtime 触发"]) --> M1["1. SummarizationMiddleware<br/>上下文达阈值自动摘要压缩"]
    M1 --> M2["2. FilesystemMiddleware<br/>注入虚拟文件系统与 Shell 工具（可切换只读）"]
    M2 --> M3["3. LubanContextMiddleware<br/>冻结项目规则文件 + 注入安全扫描"]
    M3 --> M4["4. LubanMemoryMiddleware<br/>冻结 MEMORY.md / USER.md"]
    M4 --> M5["5. LearningNudgeMiddleware<br/>零额外 LLM 调用的反思沉淀轻推"]
    M5 --> M6["6. SessionArchiveMiddleware<br/>对话、Token 与压缩血缘写入 SQLite FTS5"]
    M6 --> M7["7. LoopGuardMiddleware<br/>工具连续失败熔断 + 单轮最大迭代保护"]
    M7 --> M8["8. CommandDenyMiddleware<br/>deny_dangerous 模式下直接拦截高危 Shell"]
    M8 --> M9["9. ModelFallbackMiddleware<br/>主模型异常自动切换备用模型"]
    M9 --> M10["10. LubanSkillsMiddleware<br/>技能索引加载与同会话固定"]
    M10 --> Out(["CompiledStateGraph 执行"])
```

> **设计巧思 —— 槽位原地替换（In-Place Slot Replacement）**
> `deepagents.create_deep_agent()` 默认会装配一套内置中间件（如 `FilesystemMiddleware`、`SummarizationMiddleware`、`SkillsMiddleware`、`SubAgentMiddleware`）。只要 Luban 自定义的中间件保持相同的 `.name` 属性（例如 `LubanSkillsMiddleware` 保留 `name="SkillsMiddleware"`，关闭子代理时的 `_DisabledSubAgentMiddleware` 保留 `name="SubAgentMiddleware"`），框架就会**原地替换默认槽位**，既保留了框架的编排顺序，又避免重复注入。

---

## 6. 核心演进四：执行模型从「一次性 Chain」→「有状态持久化 Runtime」

在传统脚本式 Agent 中，程序跑完一次 `graph.invoke()` 就结束了。而 Luban 把所有执行控制权收拢在 [luban/runtime/session.py](../luban/runtime/session.py) 的 `AgentSessionRuntime` 中，CLI（[repl.py](../luban/cli/repl.py)）和 Web 工作台（[server.py](../luban/web/server.py)）共享同一套运行时引擎。

它解决了 4 个生产级问题：

### 6.1 双轨 SQLite 存储
* **执行态轨迹**（[checkpointer.py](../luban/storage/checkpointer.py)）：LangGraph 异步 SQLite Checkpointer，保存每一步图状态快照，支撑断点恢复、HITL 人工审批恢复与 `/undo` 回滚。
* **检索态归档**（[session_archive.py](../luban/storage/session_archive.py)）：线程安全的 SQLite + FTS5 全文检索库，记录完整对话、项目工作区 `workspace_dir`、Token 用量、压缩血缘（`parent_session_id`）以及每次运行的遥测记录（`runs` 表），支撑跨会话检索与 Web 工作台展示。

### 6.2 三态安全策略与 HITL 断点审批
通过 [ApprovalPolicy](../luban/security/approval.py) 与 [DangerousCommandDetector](../luban/security/command_detector.py)，Luban 支持三种可随时动态切换（TUI 中按 `Shift+Tab` 或执行 `/mode`）的 Shell 安全策略：
* **`prompt`（默认）**：通过 `create_deep_agent(..., interrupt_on=...)` 在执行高危命令前触发 LangGraph 中断（Interrupt），向用户发出 `ApprovalRequired` 事件；用户批准（本次放行 / 会话白名单 / 永久白名单）或拒绝后，Runtime 从断点恢复执行。
* **`deny_dangerous`**：由 `CommandDenyMiddleware` 直接拦截高危命令，适合非交互/自动化场景。
* **`yolo`（`auto_allow`）**：全放行，适合完全信任的沙箱环境。

### 6.3 异常自愈与边界保护
* **有界执行**：单轮执行受 `LoopConfig`（`max_iterations`、`max_consecutive_tool_failures`、`turn_timeout_seconds`）约束；
* **中断/取消后的状态修复**：如果用户中途取消或发生超时，且 LangGraph 状态停留在“已发出 `tool_call` 但缺少对应 `ToolMessage`”的半吊子状态（会导致下次调用 LLM 直接报 400 协议错误），`AgentSessionRuntime` 会自动补齐合成错误消息修复状态，保证会话可继续进行（同时小心跳过处于 HITL 挂起等待审批的中断，不破坏挂起的审批流）。

### 6.4 丰富的运行时控制能力
借助 [_state_ops.py](../luban/runtime/_state_ops.py) 和 [commands.py](../luban/runtime/commands.py)，用户在会话进行中可以随时：
* `/undo`：沿 Checkpoint 精确回滚上一轮对话；
* `/compress`：主动压缩当前上下文并保留血缘指针；
* `/model`、`/mode`、热切工作区 `set_workspace()`：在不丢失应用进程的情况下原地重建图或切换配置；
* `@file/@dir` 与 `!cmd`（[input_expander.py](../luban/runtime/input_expander.py)）：在发送给模型前自动展开工作区文件引用或注入本地命令输出。

---

## 7. 总装实战：沿着 `factory.py` 串起全景

如果你想用最短时间把上面的概念全部落实到代码上，直接通读不到 300 行的 [luban/agent/factory.py](../luban/agent/factory.py)。核心入口 `build_luban_agent()` 清晰地分为 6 步：

1. **实例化领域服务**（L131–L149）：创建 `CuratedMemoryStore`、`SkillManager`、`SessionArchive`、`ApprovalPolicy`。
2. **构建虚拟文件系统**（L151–L157）：调用 `build_luban_backend()` 挂载工作区与权限规则，并用 `mount_extra_skill_dirs()` 挂入额外技能目录。
3. **拆解主模型与 Fallback 链**（L159–L161）：`unwrap_chat_model()` 分离主模型与备用模型列表，保留主模型元数据供摘要阈值计算使用。
4. **注册领域工具与声明式子代理**（L163–L197）：通过 `ToolsetRegistry` 生成工具列表，并构造继承统一安全策略的 `general-purpose` / `researcher` / `reviewer`。
5. **拼装 10 层 Middleware 栈**（L199–L272）：按顺序挂载摘要、文件系统、上下文、记忆、轻推、归档、熔断、高危拦截、Fallback、技能中间件。
6. **编译图并返回 `LubanAgentBundle`**（L274–L295）：调用 `create_deep_agent()` 编译出 `CompiledStateGraph`，并与各领域服务打包成 `LubanAgentBundle` 返回给 `AgentSessionRuntime`。

---

## 8. 选型思考：什么时候用通用 Agent，什么时候旧范式更合适？

并不是所有场景都要盲目追求通用 Agent，两种范式各有最适用的边界：

* **更适合 Luban 这类通用 Agent 范式的场景**：
  * 需求开放、路径不固定（编程、调试、代码审查、技术调研、复杂数据分析）；
  * 需要持续演进能力，希望通过增删 Markdown 技能而非反复发版改代码来扩展；
  * 强调人机协作（HITL 审批、中途纠正、回滚、长会话记忆）。
* **依然适合“静态多智能体 / 确定性工作流（DAG）”的场景**：
  * 业务流程严格固定、合规要求极高（如金融审批流、固定步骤 ETL、客服工单分流）；
  * 需要对每一步的输入输出 Schema、延迟和成本做强确定性约束；
  * 模型能力较弱或成本极度敏感，需要靠拆小任务 + 极窄工具集来换取稳定性。

在真实生产中，两者也经常结合：**外层用确定性工作流把控业务里程碑，内层把开放式子环节交给一个带沙箱和熔断护栏的通用 Agent 去完成**。

---

## 9. 延伸阅读（源码精读路线）

如果你想继续按模块深入源码，可以直接衔接到本仓库的系列教程：

* [第 1 章：一次请求的完整生命周期](./tutorial/01-request-lifecycle.md)
* [第 2 章：配置系统与整体分层架构](./tutorial/02-config-and-architecture.md)
* [第 3 章：Agent 总装工厂与 Middleware 管道](./tutorial/03-agent-assembly-and-middleware.md)
* [第 4 章：工具注册表、MCP 与安全审批体系](./tutorial/04-tools-mcp-and-security.md)
* [第 5 章：长期记忆、自进化技能与双轨归档](./tutorial/05-memory-skills-and-archive.md)
* [第 6 章：高可靠运行时、熔断护栏与独立 Reviewer](./tutorial/06-reliable-runtime-and-reviewer.md)
