# Luban 主 Agent 与子 Agent 协作机制深度解析

本文聚焦 Luban 中**主 Agent 与子 Agent 的角色分工、底层数据流、生命周期、`isolated` vs `fork` 上下文机制、并行与串行边界**，并结合 **Superpowers（头脑风暴 → 写设计 → 写规划 → SDD）** 完整还原它们在真实工程任务中的协作全貌。

源码对照入口：[luban/agent/subagents.py](../luban/agent/subagents.py) 与 [luban/agent/factory.py](../luban/agent/factory.py)。

---

## 1. 整体拓扑：1 个主 Agent + 3 类默认子 Agent（+ 1 个可选 `worker`）

在默认配置下，Luban 由 **1 个主 Agent** 和 **3 类子 Agent** 组成（`general-purpose`、`researcher`、`reviewer`），代码里还预留了默认关闭的第 4 类子 Agent `worker`（`enable_fork_worker=True` 开启）。

在 [factory.py](../luban/agent/factory.py#L194-L217) 中，它们的装配方式非常直观：

```python
subagents = [
    build_general_purpose_subagent(...),   # 返回单个 SubAgent：覆盖框架默认的 general-purpose
    *build_default_subagents(...),         # 解包列表：[researcher, reviewer]（可选含 worker）
]
```

这里有两点必须先建立准确认知：
1. **星型主从结构（Hub-and-Spoke）**：**只有主 Agent 直接面对用户**；子 Agent 本质上是主 Agent 手里的一个特殊工具 **`task(subagent_type=..., description=...)`**。子 Agent 彼此之间**不直接通信**，也不能绕过主 Agent 直接向用户汇报。
2. **配置是“岗位模板”，不是“只能运行 1 个实例”**：`general-purpose`、`researcher`、`reviewer` 是 3 种岗位规格；运行时主 Agent 可以按需拉起多个同类型实例。

### 主 Agent 的双重角色

* **面对简单/局部任务时（一线全栈工程师）**：读几个文件、修单点 Bug、改局部代码，**完全不触发任何子 Agent**，主 Agent 直接用文件工具和 Shell 自己干完。
  * 在 [factory.py](../luban/agent/factory.py#L52-L53) 的基础系统提示词和 [subagents.py](../luban/agent/subagents.py#L130-L135) 的 `researcher` 描述中，都刻意加入了**负面引导**（*`Do NOT use for routine local code reading, single-repo debugging...`*），防止模型把读 2 个本地文件的小事也派给子代理，白白浪费几十秒和大量 Token。
* **面对复杂大工程时（产品经理 + 技术总监）**：负责与用户多轮对话明确需求、做方案取舍、输出设计文档、拆分实施任务、写任务单委派开发、派独立审校验收、打回返工，最后汇总交付。

---

## 2. 为什么要建立这三个默认子代理？

传统 LangChain 多智能体习惯按“业务部门”拆子代理（如客服、财务、写作）；而 Luban 拆出这三个子代理，是为了解决**单靠主 Agent 一个人硬干时绕不开的 3 个工程硬伤**：

### 2.1 `general-purpose` → 解决「重任务撑爆主上下文」

* **痛点**：如果要完成一个复杂子任务，需要读 20 个文件、跑 10 次命令、处理几万字编译/测试日志——如果全部留在主对话历史里，主 Agent 会迅速变慢、变贵，而且模型注意力会被大量中间垃圾日志稀释。
* **解法**：把重任务扔进 `general-purpose` 的隔离上下文里干完，**只把最终几百字的结论带回主对话**，几万字中间过程随用随弃。
* **为什么要专门写 `build_general_purpose_subagent()` 覆盖框架默认版？**
  DeepAgents 框架本身自带一个默认 `general-purpose`，但原版不认识 Luban 的安全策略、技能列表、熔断器和备用模型。显式构造同名 `general-purpose` 原地覆盖后，**强制把主 Agent 的 `LubanSkillsMiddleware`、`LoopGuardMiddleware`、`CommandDenyMiddleware`、`ModelFallbackMiddleware` 和 `interrupt_on` 全部下传**，彻底堵住“主 Agent 拦住了高危命令，却被子代理绕过执行”的漏洞。

### 2.2 `researcher` → 解决「大范围调研既污染上下文，又怕误操作」

* **痛点**：调研任务往往要广撒网翻几十个文件、搜历史会话（`session_search`）、抓外部网页文档（`web_fetch`）。放主 Agent 里会严重污染上下文；放 `general-purpose` 里又带着写文件和 Shell 权限，一旦外部网页里藏着 Prompt 注入或模型手滑改了文件就很危险。
* **解法**：`researcher` 既是隔离上下文，又是**物理级只读沙箱**——彻底剥夺写文件和 Shell 权限，只保留只读文件（`ls/read_file/glob/grep`）+ `session_search` + `web_fetch`。

### 2.3 `reviewer` → 解决「自己审自己会护短（确认偏误）」

* **痛点**：让刚写完代码的主 Agent 自查“有没有 Bug”，因为它的上下文里全是自己刚才的推理路径，模型极容易顺着自己的惯性说“没问题”（确认偏误 / confirmation bias），漏掉边界条件与回归问题。
* **解法**：`reviewer` 在**完全空白的只读上下文**里启动，看不到主 Agent 的任何“辩解”，只能通过只读 [`git_inspect`](../luban/tools/git_readonly_tool.py)（支持只读 `status` / `diff` / `diff_staged` / `log` / `show`）和只读文件工具直接核查真实改动，并按 `_REVIEWER_SYSTEM_PROMPT` 强制输出：
  * 明确裁决：`PASS` | `REVISE` | `UNCERTAIN`
  * 严格区分 **Blocking Issues**（阻塞项）与 **Non-blocking Suggestions**（非阻塞建议）
  * 每一条结论必须附带真实的 `file:line` 证据
* **`reviewer` 不只审主 Agent 的代码**：它根本不在乎代码是谁写的，只认工作区里真实的 Git 变更和源码文件。你可以：
  1. 在 IDE 里自己手写完代码后，直接敲 `/review` 或 `/review 重点检查并发和边界条件`；
  2. 审历史提交或指定模块（如 `/review 审查最近 3 个 commit`）；
  3. 审主 Agent 或 `general-purpose` 刚落盘的改动。

### 2.4 物理级只读沙箱是怎么实现的？

光靠在 Prompt 里叮嘱“不要改文件”并不可靠。在 [subagents.py](../luban/agent/subagents.py#L43-L65) 中，`researcher` 和 `reviewer` 挂载了自定义的 `_BackendAwareFilesystemMiddleware`：
* 它将 `.name` 固定返回 `"FilesystemMiddleware"`，利用 DeepAgents 的**槽位原地替换机制**，把框架默认自带的完整文件+Shell 中间件替换为只暴露 `["ls", "read_file", "glob", "grep"]` 的只读版本——**模型连 `write_file`、`edit_file`、`execute` 的工具定义都看不到**；
* 同时实现 `bind_backend()` 钩子，支持延迟绑定父 Agent 的 `CompositeBackend`。

---

## 3. 工作方式、数据流向与生命周期

### 3.1 完整数据流向

在底层，派发子 Agent 只是一次普通的工具调用（`task`）：

```text
[用户]
  │  发送需求（或 /review）
  ▼
[主 Agent（完整对话上下文）]
  │  推理后调用：task(subagent_type="reviewer", description="任务单...")
  ▼
[子 Agent（独立子图）]
  │  • isolated 模式：只收到 description 这条任务单，看不到主 Agent 历史对话
  │  • 共享同一个工作区磁盘（同一个 CompositeBackend）
  │  • 若 general-purpose 触发高危 Shell，interrupt_on 会穿透回主 Runtime 弹出人工审批
  │
  │  ┌──▶ 调用只读文件 / git_inspect / web_fetch / execute ...
  │  │        │
  │  │        ▼
  │  └── 返回大量原始代码/日志（全部留在子上下文内，受 LoopGuard 熔断保护）
  │
  │  产出精炼总结文本（结果单）
  ▼
[作为 ToolMessage 返回给主 Agent] ──▶ 该子 Agent 实例立刻销毁！
  │
  ▼
[主 Agent]
  │  主上下文里只多了这一段精炼结果单；整合后回复用户，或继续下一步派发
  ▼
[用户]
```

### 3.2 生命周期真相：不是等验收完才销毁，而是每次都是一次性的

很多初学者会以为：`general-purpose` 改完代码后还“活着”等 `reviewer` 验收，如果不通过就在原上下文里继续改。**真实情况并非如此**——在 `deepagents` 里，子 Agent 没有跨轮次常驻的 `thread_id`，**每次 `task(...)` 返回结果单的瞬间，该子 Agent 实例就彻底销毁了**。

一次带返工的完整周期其实是这样的：

```text
1. 主 Agent 派发 general-purpose (#1) 开发
     └── 改完代码落盘，返回结果单 ──▶ general-purpose (#1) 立刻销毁

2. 主 Agent 派发 reviewer (#1) 独立验收
     └── 用 git_inspect + read_file 核查真实磁盘改动（不轻信 #1 的结果单汇报）
     └── 返回 REVISE + file:line 阻塞清单 ──▶ reviewer (#1) 立刻销毁

3. 主 Agent 把阻塞清单整理进新任务单，重新派发全新的 general-purpose (#2)
     └── 在干净上下文里修复问题并跑单测 ──▶ general-purpose (#2) 立刻销毁

4. 主 Agent 派发全新的 reviewer (#2) 复审
     └── 返回 PASS ──▶ reviewer (#2) 立刻销毁
```

> **顺带看一个保护细节（熔断策略差异）**：
> 主 Agent 的 `LoopGuardMiddleware` 设的是 `raise_on_trip=True`（连续失败 3 次直接抛异常终止整轮）；而**所有子 Agent 里都刻意设成了 `raise_on_trip=False`**。这样某个子代理撞墙熔断时，不会把整个主对话直接炸掉，而是温和地把熔断错误作为结果单交回主 Agent，由主 Agent 决定换思路或亲自接手。

---

## 4. 「一次性外包（`isolated`）」vs「一次性影分身（`fork` / `worker`）」

这是理解子代理上下文机制最核心的一组对比：

### 4.1 `isolated` 模式（`general-purpose` / `researcher` / `reviewer`）= 按单结算的一次性外包

* **接单开工**：只拿到主 Agent 写的一张任务单（`description`），完全不知道之前主线聊过什么；
* **按岗位发门禁卡**：`researcher` / `reviewer` 只发只读门禁，`general-purpose` 发读写门禁但受统一安全策略约束；
* **干完即走**：成果落盘、交一份结果单，上下文立刻清空。
* **直接推论**：因为外包看不到你和主 Agent 之前的对话，**主 Agent 写任务单的质量决定了外包的产出质量**——任务单必须包含清晰的目标、涉及文件路径、约束条件与验收标准。

### 4.2 `fork` 模式（可选 `worker`）= 带全套有效记忆快照的一次性影分身

* **相同点**：它同样是一次性的——领活、在分叉里干完、只交回一份结果单，分叉期间产生的几十步中间日志全部丢弃，绝不污染主线。
* **核心区别（接手了什么上下文？）**：
  对照 `deepagents/middleware/subagents.py` 的 `_fork_messages()` 源码：
  1. 它接手的是主 Agent 当前的 **有效对话历史（effective conversation）完整快照**——如果主 Agent 之前做过 `/compress` 或触发过自动摘要压缩，`worker` 接手的是**压缩整理后的有效历史**，不会把陈年垃圾再塞回来；
  2. **极其精妙的 Prompt Cache 复用设计**：
     ```text
     主 Agent 当前请求：[主 System Prompt] + [有效历史消息]
                                │
                                ▼  Fork（原封不动复制完整前缀）
     worker 发出的请求：[主 System Prompt] + [有效历史消息] + [worker 专属指令 + 本次任务单]
                                                                    ▲
                                                 只追加在最末尾，不改前面任何字！
     ```
     `worker` **绝不替换开头的 System Prompt**，而是把自己的专属指令和任务单追加在最后一条消息里。从 LLM 服务端看，前面 95% 的前缀与主 Agent 刚才发的请求一字不差，直接**命中 Prompt Cache**，响应极快且成本极低。

### 4.3 怎么选 `isolated` 还是 `fork`？

* **选 `isolated`**：任务相对独立、怕被主线历史带偏（尤其是 `reviewer` 代码审查、广撒网调研 `researcher`、按明确规格执行的 `general-purpose`）。
* **选 `fork`**：子任务强依赖前面几十轮复杂的讨论背景，主 Agent 要把前因后果重新概括成任务单成本太高，直接带快照分叉出去干完带回结果最省事。

---

## 5. 什么时候触发子 Agent？并行还是串行？

### 5.1 触发方式（自主判断 + 显式命令）

| 场景 | 触发对象 | 触发机制 |
| :--- | :--- | :--- |
| 日常看代码、修小 Bug、改 1~2 个文件 | **不触发**（主 Agent 自己干） | 基础 Prompt 与负面引导约束，避免无谓派发开销 |
| 重型独立子任务（步骤多、日志多） | `general-purpose` | **主 Agent 自主触发**：按工具描述判断需要上下文隔离 |
| 跨历史会话 / 外部网页文档广撒网调研 | `researcher` | **主 Agent 自主触发**（或用户口头要求调研） |
| 代码审查 / 改动验收 | `reviewer` | **1. 用户显式触发**：输入 `/review [关注点]`<br>**2. 主 Agent 自主触发**：完成较大改动后或用户口头要求审校 |

> 注意：`reviewer` **默认不会**在 `general-purpose` 跑完后自动串联触发（否则每个小任务都要额外多花一轮审查时间和 Token），而是由主 Agent（如执行 SDD 技能时）或用户输入 `/review` 按需接力。

### 5.2 并行还是串行？

底层机制（LangGraph `ToolNode`）**原生支持真并行**：只要主 Agent 在同一轮响应里同时发出多个 `task(...)` 工具调用，框架就会并发启动多个独立的子代理实例同时跑，全部结束后一起回收结果单。

但具体到业务上，能不能并行取决于**会不会互相踩文件**：

* **只读调研 / 多视角审查（多个 `researcher` / `reviewer`）→ 天然安全真并行**
  例如主 Agent 同时派 3 个 `researcher` 分别调研前端、后端、数据库，互不写文件，速度直接翻倍。
* **改代码类任务（如 SDD）→ 默认串行逐个推进**
  目前 Luban 中所有子代理共享同一个 `workspace_dir`（见 [backend.py](../luban/agent/backend.py)），没有为每个子代理自动分配独立的 `git worktree` 副本。如果两个 `general-purpose` 同时改代码，容易互相覆盖文件或让测试互相干扰。
  * **但即便串行，也不是“同一个子代理一直干”**：Task 1 跑完销毁、Task 2 新起一个全新空白上下文的实例，绝不会越干上下文越乱。
  * 若确认两个写任务修改的文件集合完全无交集、无先后依赖，理论上也可以并行派发。
  * 未来如果要支持多个写代码子代理大规模真并行，标准工程解法是给每个子代理自动分配独立的 **`git worktree`**，各改各的分支，最后由主 Agent 统一合并（merge）并做集成测试。

---

## 6. 完整实战案例：Superpowers（头脑风暴 → 写设计 → 写规划 → SDD）如何跑起来？

把上面所有机制串在一起，看一个完整的大工程场景——在 Luban 中使用 **Superpowers** 技能流：

```text
[用户提出新功能需求]
      │
      ▼
┌────────────────────────────────────────────────────────────────────┐
│ 主 Agent（LubanSkillsMiddleware 首轮已冻结技能索引：名称 + 简短描述）│
└────────────────────────────────────────────────────────────────────┘
      │  1. 匹配并 read_file("brainstorming/SKILL.md")
      ▼
┌────────────────────────────────────────────────────────────────────┐
│ 阶段 1：头脑风暴 & 写设计（主 Agent = 产品经理 + 架构师）            │
│  • 自己用 read_file / grep 调研项目现状                             │
│  • 与用户多轮对话澄清需求、给出 2~3 个方案对比                       │
│  • 用户拍板后，write_file 落盘 design.md（成为后续唯一事实来源）     │
└────────────────────────────────────────────────────────────────────┘
      │  2. 技能指引 read_file("writing-plans/SKILL.md")
      ▼
┌────────────────────────────────────────────────────────────────────┐
│ 阶段 2：写实施规划（主 Agent = 技术总监）                            │
│  • 按设计拆解为 Task 1 .. Task N（含精确文件、单测命令、验收标准）   │
│  • write_file 落盘 plan.md                                         │
└────────────────────────────────────────────────────────────────────┘
      │  3. 技能指引 read_file("subagent-driven-development/SKILL.md")
      ▼
╔════════════════════════════════════════════════════════════════════╗
║ 阶段 3：SDD 编排循环（主 Agent = 调度中枢，按 Task 逐一推进）        ║
║                                                                    ║
║   ┌──▶ ① 派发开发（外包 #k）                                        ║
║   │       主 Agent 调用 task("general-purpose", Task k 完整规范)    ║
║   │             │                                                  ║
║   │             ▼                                                  ║
║   │      [general-purpose · 空白隔离上下文]                         ║
║   │       改代码 + 跑单测 → 落盘工作区 → 回传结果单 ──▶ 立刻销毁     ║
║   │             │                                                  ║
║   │             ▼                                                  ║
║   │    ② 派发独立审校（外包质检）                                   ║
║   │       主 Agent 调用 task("reviewer", Task k 验收标准)           ║
║   │             │                                                  ║
║   │             ▼                                                  ║
║   │      [reviewer · 空白只读上下文]                                ║
║   │       git_inspect + read_file 核查真实磁盘改动 ──▶ 立刻销毁     ║
║   │       （只认真实代码与 diff，不轻信开发结果单的口头汇报）        ║
║   │             │                                                  ║
║   │       ┌─────┴─────────────────┐                                ║
║   │       ▼                       ▼                                ║
║   └── REVISE（file:line）       PASS ──▶ 标记 Task k 完成           ║
║       主 Agent 整理阻塞项                 进入 Task k+1             ║
║       新起 general-purpose 返工                                     ║
╚════════════════════════════════════════════════════════════════════╝
      │
      ▼
[全部 Task 通过 → 主 Agent 汇总成果交付给用户]
```

**这套协作最优雅的地方在于**：
* **主 Agent 的上下文始终保持清爽**：全程只有用户需求、设计/计划进度以及每个 Task 的精炼结论，哪怕做完 10 个 Task 也不会撑爆上下文；
* **流程完全解耦**：头脑风暴 → 写设计 → 写规划 → SDD 开发+审校循环，全部是写在 `SKILL.md` 里的软编排；底层执行引擎永远只需要这 **1 个主 Agent + 3 类隔离型子代理**，想换任何其他工作流，只需换一套 `SKILL.md`，一行 Python 代码都不用改。
