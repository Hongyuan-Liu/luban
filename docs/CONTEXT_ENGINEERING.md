# Luban 上下文工程（Context Engineering）深度解析

在长会话、多工具、多轮演化的工程任务里，Agent 变笨、变慢、变贵甚至崩溃，80% 都是上下文管理失控导致的。

Luban 的上下文工程不是“把所有资料一股脑塞进 Prompt”，而是围绕 **5 道防线** 系统构建的：**分层精准装入 → 首轮冻结保缓存 → 隔离与截断降噪 → 两级自动压缩 + SQLite FTS5 档案馆兜底 → 可观测与可回滚**。

```text
[层 0] 7 行极简基础 Prompt              （factory.py，全局固定）
[层 1] 项目与身份上下文                 （SOUL.md / LUBAN.md / AGENTS.md，首轮冻结）
[层 2] 策展式长期记忆                   （MEMORY.md / USER.md，首轮冻结，硬字符上限）
[层 3] 技能索引目录                     （仅名称 + 简短描述，首轮冻结，正文按需读）
  ────────────── 以上为严格字节级不变的 System Prompt 前缀（高命中 Prompt Cache） ──────────────
[层 4] 对话历史 + 用户显式注入          （@file / !cmd / 本轮 /技能名 热注入）
  ├── 膨胀时：先截断旧工具大参数 ──▶ 达阈值由 LLM 总结早期历史（保留最近原话）
  └── 兜底库：完整原文永久写入 SQLite FTS5 档案馆（parent_session_id 血缘链表 + session_search）
```

---

## 1. 分层装入：只把高密度信息放进窗口

### 1.1 五大核心 Markdown 文件全景对照

Luban 把人写规范与 Agent 沉淀记忆清晰分流，避免互相污染：

| 文件名 | 存放位置 | 生效范围 | 谁来维护 | 存什么内容 | 体积控制 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`LUBAN.md`** | 项目仓库内（Git 根目录内） | 仅当前项目 | 开发者 / 团队 | Luban 专属的项目开发规范、测试命令、禁忌 | 20,000 字（留头留尾、砍中间） |
| **`AGENTS.md`** | 项目仓库内（Git 根目录内） | 仅当前项目 | 开发者 / 团队 | 业界通用的 AI Agent 仓库说明（Luban / Codex / OpenCode 等通用） | 20,000 字（留头留尾、砍中间） |
| **`MEMORY.md`** | `~/.luban/memories/MEMORY.md` | 全局（跨项目） | Agent 自动写 + 用户可改 | 环境事实、踩坑经验、长期技术结论 | **2,200 字**（硬上限，自我策展） |
| **`USER.md`** | `~/.luban/memories/USER.md` | 全局（跨项目） | Agent 自动写 + 用户可改 | 你个人的画像、语言偏好、代码风格习惯 | **1,375 字**（硬上限，自我策展） |
| **`SOUL.md`**（可选） | `~/.luban/SOUL.md` | 全局（跨项目） | 用户手写 | Agent 的基础人设与全局行为准则 | 20,000 字 |

* **`AGENTS.md` 与 `LUBAN.md` 可同时生效**：加载顺序为先 `SOUL.md` → 再 `LUBAN.md` → 再 `AGENTS.md`（各自取 Git 边界内距当前工作区最近的 1 份）。推荐把团队共用的仓库规范放 `AGENTS.md` 提交进 Git，对 Luban 的专属约束放 `LUBAN.md`。

### 1.2 项目规则发现与 3 道安全清洗（[luban/middleware/context.py](../luban/middleware/context.py)）

1. **Git 边界内向上查找**：从 `workspace_dir` 逐级向上寻找规则文件，但**严格止步于 `.git` 根目录**（`_search_dirs_within_git_boundary`），防止越界加载无关上层目录的文件。
2. **防 Prompt 注入扫描**：剥离 BOM 与 YAML frontmatter 后，所有规则文件必须经过 [ThreatScanner](../luban/security/threat_scanner.py) 扫描——若克隆的陌生仓库在 `AGENTS.md` 中藏匿恶意注入指令，整份文件直接被拦截替换为 `[BLOCKED: ... Content not loaded.]`。
3. **75% 头部 + 25% 尾部智能截断**：文档开头通常是背景与核心架构，末尾往往是最新补充的禁忌事项。超长文件不做粗暴截尾，而是保留前 75% + 后 25%，中间插入 `[...truncated: read <path> for full text]`，需要全文时模型可自行 `read_file`。

### 1.3 策展式长期记忆（[luban/memory/store.py](../luban/memory/store.py)）

* `MEMORY.md`（默认 2200 字）与 `USER.md`（默认 1375 字）内部条目以 `\n§\n` 分隔，文件写入采用跨平台文件锁 + 原子替换。
* 注入 System Prompt 时会显式附上配额占用（如 `MEMORY (850/2200 chars, 38%)`），让模型感知剩余空间——快满时通过 `replace` 合并精简旧条目，做到**自我策展（Curated）**而非无限追加。

### 1.4 渐进式技能加载与同会话热插拔（[luban/middleware/skills.py](../luban/middleware/skills.py)）

* **常态省 Token**：初始只把所有未禁用技能的 **名称 + 一句话描述 + 路径** 放进 System Prompt；真正匹配到任务时，Agent 再用 `read_file` 按需读完整 `SKILL.md`。
* **同会话热注入（`pinned_skills`）**：用户在本会话通过 `/技能名` 点名技能（甚至这个技能是**本会话中途刚刚新建的**，还不在首轮冻结的索引里）时，`LubanSkillsMiddleware.before_model()` 会直接去 `backend` 探测加载它并作为本轮消息上下文注入，**绝不改动 `skills_metadata` 和 System Prompt 前缀**。

### 1.5 用户输入侧显式注入（[luban/runtime/input_expander.py](../luban/runtime/input_expander.py)）

* **`@file` / `@dir`**：发给模型前自动展开工作区源码或目录树（带路径防逃逸与体积上限），省去模型多跑一轮 `read_file`。
* **`!cmd`**：先在本地执行 Shell 命令（如 `!pytest -q`），将命令、退出码与输出打包附带到下一轮提问上下文。

---

## 2. 首轮冻结：死守 Prompt Cache 命中率

### 2.1 为什么必须保证前缀一字不变？

主流 LLM 服务端的 **Prompt Cache（KV Cache 复用）** 采用**严格字节前缀匹配**：
* 只要 `[System Prompt + 工具定义 + 前 N 轮历史]` 前缀与上一轮完全一致，服务端直接跳过 Prefill 计算，缓存命中部分费用通常仅原价的 **10%~25%**，首字延迟大幅下降。
* 如果每轮动态拼接当前时间戳，或者中途重读磁盘把刚写入的记忆拼进 System Prompt，**只要开头变 1 个字符，后面几万 Token 的缓存就会瞬间全部失效**。

### 2.2 三路统一冻结的实现套路

[LubanContextMiddleware](../luban/middleware/context.py)、[LubanMemoryMiddleware](../luban/middleware/memory.py)、[LubanSkillsMiddleware](../luban/middleware/skills.py) 采用完全一致的冻结设计：

1. 在 LangGraph `AgentState` 中声明私有持久化字段（带 `PrivateStateAttr`）：`frozen_context`、`frozen_memory_block`、`skills_metadata`。
2. **仅第 1 轮 `before_agent` 读盘并冻结**，第 2..N 轮（包括 `/resume` 恢复历史会话）直接 `return None` 跳过，绝不重读磁盘。
3. 每次 `wrap_model_call` 直接从私有 State 取出冻结文本追加到 `system_message`，保证整条会话的 System Prompt 前缀**字节级恒定**。

### 2.3 中途改了记忆或新建了技能，当前会话怎么知道？

* 写入操作会**立即原子落盘**（保证持久化不丢）；
* 在当前会话里，Agent 自己刚调用过 `memory` / `skill_manage` 工具，**工具调用与返回结果本身就在对话历史末尾**，模型已经清清楚楚知道自己刚写入了什么，完全不需要去改 System Prompt 开头；
* 下次开启新会话（`/new` 或 `/clear`）时，新一轮 `before_agent` 自动读盘冻结最新快照。

---

## 3. 隔离与截断：阻止脏数据污染主上下文

1. **隔离型子代理**（[luban/agent/subagents.py](../luban/agent/subagents.py)）：把需要读几十个文件、产生几万字日志的重任务（`general-purpose`）、广撒网调研（`researcher`）、独立代码审校（`reviewer`）全部丢进 `isolated` 子图，中间过程随用随弃，主上下文只回收几百字的精炼结果单。
2. **工具输出硬上限**：`grep` 限制最大返回条数（200）、`web_fetch` 流式限字节截断、上下文与记忆均设硬字符上限，防止一次失控输出直接打爆窗口。

---

## 4. 自动压缩机制与 SQLite FTS5 档案馆兜底

### 4.1 不是向量化，而是「两级非破坏性 LLM 压缩」

Luban **不做向量化（Embedding / RAG）压缩**——因为编程与推理对话强依赖时间因果顺序和最新决策状态，切片向量检索容易把已废弃方案与当前方案混在一起，还会引入额外的 Embedding 模型依赖。

相反，[factory.py](../luban/agent/factory.py#L91-L117) 挂载的 `SummarizationMiddleware`（以及 [_state_ops.py](../luban/runtime/_state_ops.py) 的手动 `/compact`）采用**两级非破坏性 LLM 压缩**：

```text
原始长对话：[很早的消息 1..20（含大段旧代码参数）] + [最近几轮消息 21..25]
                              │
                              ▼  第 1 级：截断旧工具调用的大体积参数（truncate_args_settings）
                              ▼  第 2 级：达阈值时把早期消息 1..20 发给当前 LLM 生成摘要
                              │
发给 LLM 的上下文：[摘要消息 summary_message] + [原样保留的最近消息 21..25]
```

* **保留最近原话（`keep`）**：确保当前手头正在干的工作上下文连续不断片；
* **摘要常驻当前上下文最前面**：存在 LangGraph 状态的 `_summarization_event` 中，后续每轮自动拼在最近消息之前；
* **非破坏性 & 兜底降级**：原消息绝不从数据库物理删除；手动 `/compact` 若遇摘要模型异常，会自动降级为规则兜底摘要。

### 4.2 当前总结如何跟 SQLite 档案馆连在一起？

靠 **`thread_id` + 压缩血缘链（`parent_session_id`）** 两条线精密对接（见 [luban/middleware/session_archive.py](../luban/middleware/session_archive.py#L217-L237)）：

1. 无论压缩多少次，整条对话的 `thread_id` 保持不变；
2. 每轮结束 `after_agent` 检查 `state["_summarization_event"]["cutoff_index"]` 是否更新——一旦检测到新压缩：
   * 立刻把截断点之前的完整原话封存进当前归档段（`seg_1`，标记 `end_reason="compression"`）；
   * 调用 `split_session_on_compression()` 新开归档段（`seg_2`），并把 **`seg_2.parent_session_id` 指向 `seg_1.session_id`**。

```text
SQLite FTS5 档案馆（共享同一个 thread_id）：
  [seg_1：第 1 次压缩前完整原话] ◀── parent_session_id ── [seg_2：压缩后对话] ◀── ...
```

### 4.3 多轮压缩后主上下文痕迹全无：怎么知道去查 & 怎么精准找到？

**怎么知道要去档案馆找？（3 个永不被压缩洗掉的信号）**
1. `session_search` 工具定义每一轮都常驻 Tool Schema，Agent 始终知道自己有档案馆可查；
2. 用户提问里的任何历史线索（如“*上次修 Windows `fcntl` 报错怎么改的*”、“*把最早那段 SQL 原文贴出来*”）或上下文缺口就是触发信号；
3. 长期核心索引沉淀在永不压缩的 `MEMORY.md` 里。

**不需要记住 `session_id`，靠三步漏斗检索精准捞回原文**（[session_search_tool.py](../luban/tools/session_search_tool.py)）：

```text
不知道在哪（主上下文已无痕迹）
  ├── 有关键词 ──▶ 1. discover(query="关键词")  ──▶ SQLite FTS5 倒排索引秒出命中的 session_id + 片段 + 行号
  └── 没关键词 ──▶ 1. browse(limit=10)          ──▶ 按时间倒序浏览所有会话与压缩段目录
                          │
                          ▼  拿到 session_id 与大致位置
                    2. scroll(session_id="...", center_index=42, window=6)
                          └──▶ 像翻书一样只拉取命中点前后一小段完整原文，不撑爆窗口
```

### 4.4 唯一盲区与工程最佳实践

这套机制唯一的盲区是 **「完全无提示的隐性遗忘」**：如果某条早期口头约定在多轮压缩中被洗掉、没记进 `MEMORY.md` 或文件、且用户后续也完全没提起相关词，Agent 不会无缘无故去翻档案馆。

因此推荐 **三层记忆各司其职**：
* **长期不变的规则与偏好** → 写进项目 `LUBAN.md` / `AGENTS.md` 或全局 `MEMORY.md` / `USER.md`（永不压缩）；
* **大工程的设计稿与实施计划** → `write_file` 落盘成 Markdown 文件（磁盘永久可读）；
* **偶发需要回忆的历史原话与细节** → 交给 SQLite FTS5 档案馆，随时由 `session_search` 精准捞回。

---

## 5. 可观测与可回滚：人机协同控上下文

通过 [luban/runtime/commands.py](../luban/runtime/commands.py) 暴露了一整套透明控制命令：
* `/context`：查看当前上下文窗口、消息数与记忆字符配额占比；
* `/usage`：查看累计 Token 消耗与 Prompt Cache 命中率；
* `/compact [聚焦点]`：主动按指定重点触发一次聚焦压缩；
* `/undo` / `/retry`：一旦某轮跑偏污染了上下文，基于 LangGraph Checkpointer 精确回滚抹除该轮轨迹；
* `/clear` / `/new`：一键归档当前段并开启干净新线程。
