# 03 · 闭环自学习系统全链路解析

Hermes Agent 最具生命力的特征，是它不像一次性对话脚手架那样“聊完就忘”，而是由 **策展双层记忆（Memory）**、**自进化技能（Skills）**、**学习反思提醒（Learning Nudge）** 与 **跨会话全文检索（Session Search）** 四大组件咬合而成的自学习闭环。

本文将逐一拆解这四个组件在 Hermes 原型中的工程动机、防呆保护细节，以及它们如何在 **不破坏 Prompt Cache** 的前提下映射为 DeepAgents 扩展。

---

## 1. 闭环自学习全景流转图

```mermaid
flowchart LR
    Turn["多步工具执行轮次\n(如 bash/file/web/search)"] --> Nudge["LearningNudgeMiddleware\n达到阈值时设置 pending_learning_nudge"]
    Nudge -- "下一轮用户发消息\nrequest.override(messages=...)" --> Agent["Model 接收瞬态反思提示"]
    Agent -- "沉淀事实/偏好" --> MemTool["memory 工具 -> CuratedMemoryStore\n即时落盘 MEMORY.md / USER.md"]
    Agent -- "沉淀可复用流程" --> SkillTool["skill_manage 工具 -> SkillManager\n即时落盘 $HERMES_HOME/skills/{name}/"]
    MemTool -. "同会话保持 frozen_memory_block 不变\n下个 /new 会话生效" .-> NextMem["HermesMemoryMiddleware\n首轮冻结新版记忆块"]
    SkillTool -- "当前会话显式调用 /{name}\npinned_skills 探测后端" --> Pin["HermesSkillsMiddleware\n读取最新 SKILL.md 注入 HumanMessage"]
    SkillTool -. "下个 /new 会话\n自动进入索引" .-> NextSkill["HermesSkillsMiddleware\n首轮扫描新版 skills_metadata"]
    Turn --> ArchMW["SessionArchiveMiddleware\n写入 archive.sqlite FTS5"]
    ArchMW --> Search["session_search 工具\n零 LLM 成本 discover / scroll / browse"]
    Search --> Agent
```

---

## 2. 策展双层记忆：`CuratedMemoryStore` + `HermesMemoryMiddleware`

对照 Hermes [`tools/memory_tool.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/memory_tool.py)，本项目将存储与中间件拆分为 [`memory/store.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/memory/store.py)、[`memory/formatter.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/memory/formatter.py)、[`middleware/memory.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/memory.py) 与 [`tools/memory_tool.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/memory_tool.py)。

### 2.1 数据模型与字符预算设计

- **双文件分离**：`MEMORY.md` 存储 Agent 对环境/项目的长期笔记（默认上限 `2200` 字符）；`USER.md` 存储用户偏好与习惯画像（默认上限 `1375` 字符）。
- **为什么按字符数而非 Token 数计量？** 不同模型的 Tokenizer 不同，而策展记忆需要跨模型/跨 `/model` 切换保持确定性配额。
- **`§` 分隔符与单行/多行兼容**：条目之间以 `ENTRY_DELIMITER = "\n§\n"` 分隔，允许单个记忆条目内部包含多行（如列表或带解释的多行命令备忘），避免按 `\n` 拆行把一条记忆撕裂。
- **单工具 + 唯一短子串定位**：`memory(action="add"|"replace"|"remove", target="memory"|"user", content=..., old_text=...)`。`replace`/`remove` 不要求模型记忆索引下标或复制整段旧文本，而是通过 [`_resolve_match_index()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/memory/store.py#L290-L308) 做唯一子串匹配（仅当多条命中且其中恰好有一条与 `old_text` 完全相等时才精确放行，否则报错要求更具体子串）。

### 2.2 五重工程数据保护（复现 Hermes 实战经验）

| 保护机制 | 实现细节 | 解决的生产事故 |
| --- | --- | --- |
| **1. 文件锁 + 原子写** | `_file_lock()` 使用 `fcntl.flock(LOCK_EX)` 加锁 `.memory.lock`；`_write_atomic()` 先 `tempfile.mkstemp` + `os.fsync` 再 `os.replace` | 并发会话或子进程读写时出现半截写入/文件内容截断 |
| **2. 外部编辑漂移防护（Drift Guard）** | `_sync_and_check_drift_locked()` 在每次写前重算磁盘 SHA-256 与 `_last_hashes` 比对，并校验 `_serialize_entries(_parse_entries(raw)) == raw`；一旦不匹配，立即调用 `_create_drift_backup()` 生成 `.bak.<timestamp>` 备份并拒绝写回（对应 Hermes `issue #26045`） | 用户手工编辑或外部脚本修改 `MEMORY.md` 后被内存旧快照静默覆盖丢失 |
| **3. 不可读文件保护** | 若文件 `path.exists()` 但 `read_text()` 抛出 `OSError` / `UnicodeDecodeError`，立刻返回错误（对应 Hermes `_READ_FAILED` 哨兵） | 临时锁文件/编码错误时把已有记忆误当成 `[]` 写空抹除 |
| **4. 严格威胁扫描** | 写入前必须通过 `ThreatScanner.first_threat_message(cleaned, scope="strict")` | 被诱导将 API Key、SSH 后门或 Prompt Injection 写入持久记忆并永久污染后续全部会话 |
| **5. 单轮 3 次失败封顶** | `_MAX_FAILURES_PER_TURN = 3`（对应 Hermes `issue #42405`），空内容/超预算/匹配失败累计 3 次后返回跳过提示；由 [`HermesMemoryMiddleware.before_agent()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/memory.py#L73) 在每轮开始时调用 `reset_turn_failures()` 重置 | 记忆写满后模型死循环重试 `memory(add)` 直至耗尽 `recursion_limit` |

### 2.3 冻结快照 vs 实时工具反馈

`CuratedMemoryStore.load_from_disk()` 只在会话首轮由 `HermesMemoryMiddleware.before_agent()` 调用并把渲染结果（由 [`render_memory_system_block()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/memory/formatter.py#L12-L38) 生成，含字符使用率百分比）写入私有状态 `frozen_memory_block`。

- **会话中调用 `memory` 工具**：直接修改磁盘并返回最新的 `entries`、`char_count` 与 `char_limit`（见 [`MemoryResult`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/memory/store.py#L29-L40)），因此模型立刻知道写入结果，但 **`frozen_memory_block` 绝不刷新**，System Prompt 保持字节级不变。
- **下次 `/new` 新会话**：新 `thread_id` 首轮重新执行 `before_agent()`，自动加载包含刚才新记忆的快照。

---

## 3. 自进化技能：`HermesSkillsMiddleware` + `SkillManager`

技能（Skills）解决的是“过程性知识（How-To）”的渐进式披露——System Prompt 只放简短的 `name + description` 索引，真正需要时再读取完整 `SKILL.md` 与附属文件。

### 3.1 同会话创建的技能如何立刻可用而不破坏 Cache？

在 [`HermesSkillsMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/skills.py#L34-L192) 中，我们解决了渐进披露系统中一个典型两难问题：

1. **System Prompt 索引保持冻结**：`before_agent()` 沿用父类 `SkillsMiddleware`“仅当 `skills_metadata` 未加载时扫盘一次”的规则（并附加 `_filter_disabled()` 剔除 `config.skills.disabled`），保证本会话中途用 `skill_manage` 新建或编辑技能时，**System Prompt 中的技能目录索引绝不变动**。
2. **同会话显式 Pin 探测后端**：当用户在当前会话输入 `/<new-skill> [prompt]` 或传入 `pinned_skills=["<new-skill>"]` 时，原版 `SkillsMiddleware` 只查已冻结的 `skills_metadata` 字典，查不到就会静默忽略！
   为此 `HermesSkillsMiddleware` 覆写了 `before_model()` / `abefore_model()`，通过 `_prepare_pin_targets()` 与 `_resolve_pin_responses()`：
   - 若技能在 `skills_metadata` 中，直接使用已知 `skill["path"]`；
   - 若技能**不在** `skills_metadata` 中（且通过 `_is_safe_skill_name()` 校验无 `/`/`\`/`..` 且不以 `.` 开头），则**逆序遍历 `self.sources`**（保证后加载的用户 `/skills/` 优先级高于 `/builtin-skills/`），拼接 `<source>/<name>/SKILL.md` 调用 `self._backend.download_files()` / `adownload_files()` 实时读取并解析 frontmatter，再通过 SDK 的 `_pin_update()` 将其注入为带 `lc_source="pinned_skill"` 标记的 `HumanMessage` 同时用 `Overwrite([])` 清空 `pinned_skills`！
   - 这样既实现了**同会话零延迟启用新技能**，又完整守住了 System Prompt 前缀缓存（测试见 [`test_hermes_skills_middleware_pins_newly_created_skill_without_mutating_metadata`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/unit/test_middleware.py#L203-L250) 与 [`test_e2e_skill_create_cache_invariance_and_same_session_pin`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_agent_e2e.py#L108-L186)）。

### 3.2 `SkillManager` 安全围栏与自动回滚

[`skills/manager.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/skills/manager.py) 与 [`tools/skill_manage_tool.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/skill_manage_tool.py) 支撑 `create`、`edit`、`patch`、`delete`、`write_file`、`remove_file`、`list`、`read` 8 种动作，并强制落实以下安全约束（对应 Hermes [`tools/skill_manager_tool.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/skill_manager_tool.py)）：

- **命名与 Frontmatter 严格校验**：技能名必须满足 `^[a-z0-9][a-z0-9-]{0,63}$` 且与 YAML frontmatter 中的 `name` 一致；`description` 非空且不超过 1024 字符。
- **目录与符号链接隔离**：`_resolve_skill_dir()` 与 `_resolve_confined_file()` 逐段检查路径组件是否为 symlink 并校验 `.resolve().is_relative_to(skill_root)`，附属文件只允许放在 `references/`、`templates/`、`scripts/`、`assets/` 四类白名单子目录下。
- **`guard_agent_created` 扫描与原子回滚**：当 `skills.guard_agent_created=True`（默认开启）时，写盘后立即调用 `ThreatScanner(scope="strict")`；若命中威胁：
  - `create` 失败直接 `shutil.rmtree(skill_dir)` 删除整目录；
  - `edit` / `patch` 失败恢复 `previous` 内容；
  - `write_file` 失败恢复旧文件或清理新创建的空子目录。

---

## 4. 学习反思提醒：`LearningNudgeMiddleware`（下轮搭便车）

一个常见反模式是：在每次复杂任务结束时再悄悄发起一次额外的 LLM 调用问模型“你要不要总结技能？”——这既翻倍了末尾延迟，又可能污染最终回复。

[`LearningNudgeMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/learning_nudge.py#L38-L137) 采用**零额外 LLM 调用的“下轮搭便车瞬态注入”策略**：

1. **私有状态计数（`after_model` / `aafter_model`）**：
   - 使用 `PrivateStateAttr` 记录 `turns_since_learning`、`tool_calls_in_window`、`pending_learning_nudge`。
   - 若本步 `AIMessage.tool_calls` 调用了 `memory` 或 `skill_manage`，说明 Agent 已主动沉淀知识，立即将三个状态归零。
   - 若本步调用了其他工具，累计 `tool_calls_in_window`；当模型以纯文本结束本轮且满足 `turns_since_learning + 1 >= interval_turns`（默认 3）和 `tool_calls_in_window >= min_tool_calls`（默认 5）时，将 `pending_learning_nudge = True` 并归零计数器——**当前轮立刻返回用户，零额外延迟**。
2. **下轮瞬态注入（`wrap_model_call` / `awrap_model_call`）**：
   - 当下一轮用户继续提问时，若 `request.state.get("pending_learning_nudge")` 为 `True`，通过 `request.override(messages=[*request.messages, HumanMessage(content=_LEARNING_NUDGE_TEXT, additional_kwargs={"lc_source": "learning_nudge"})])` 临时在请求消息尾追加提示。
   - **三重无痕隔离**：不修改 `SystemMessage`（不破前缀缓存）、不写回 LangGraph `messages` state（不进 Checkpointer）、且即使进入某些钩子也会被 `SessionArchiveMiddleware`（`_IGNORED_LC_SOURCES`）和 `/undo`（`_is_user_human_message()` 检查 `not msg.additional_kwargs.get("lc_source")`）过滤忽略！

---

## 5. 跨会话 FTS5 召回：`SessionArchive` 与 `session_search`

对照 Hermes [`hermes_state.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/hermes_state.py)、[`hermes_state_search.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/hermes_state_search.py) 与 [`tools/session_search_tool.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/tools/session_search_tool.py)，[`storage/session_archive.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/session_archive.py) 实现了零 LLM 成本的三态检索工具。

### 5.1 存储 Schema 与 `N:1` 压缩谱系

- `archive.sqlite` 启用 `PRAGMA journal_mode=WAL`、`PRAGMA foreign_keys=ON`、`PRAGMA busy_timeout=5000` 与可重入线程锁 `threading.RLock()`。
- 表结构（见 [`SCHEMA_SQL`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/models.py#L14-L62)）：
  - `sessions`：`session_id`（主键）、`thread_id`（外延线程，支持多段归档关联同一 `thread_id`）、`parent_session_id`（压缩分段链表指针）、`source`（`cli`/`gateway`/`cron`/`subagent`）、`end_reason`（`compression`/`user_reset`）、Token 与 `tool_calls` 累计。
  - `messages`：`UNIQUE(session_id, message_uid)` 幂等防重；[`SessionArchiveMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/session_archive.py#L185-L250) 通过 `archived_message_count` 增量追加并跳过 `lc_source in {"learning_nudge", "pinned_skill"}` 的合成提示。
  - `messages_fts`：SQLite FTS5 虚表（`tokenize='unicode61'`，天然兼容英文与中文等 Unicode 分词）+ `AFTER INSERT/DELETE/UPDATE` 触发器自动同步。

### 5.2 检索排序、防崩溃与“召回盲区”修复

[`search_discover()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/session_archive.py#L262-L364) 落地了 Hermes 的 5 项关键工程细节：

1. **FTS5 语法防崩溃（`sanitize_fts5_query`）**：用户或模型传入 `foo-bar:baz* (OR)` 等特殊符号会直接让原生 `MATCH` 抛 `OperationalError`。[`sanitize_fts5_query()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/models.py#L155-L161) 先做 NFC 规范化，用 `[^\W_]+` 提取最多 32 个词元，再逐词双引号包裹并转义内部引号，彻底杜绝 FTS5 语法注入或报错。
2. **隐藏内部会话**：SQL 直接过滤 `s.source NOT IN ('subagent', 'tool')`。
3. **Cron 会话 BM25 降权（复现 Hermes `#19434`）**：定时任务每天按相同模板跑，高频重复词汇在 BM25 上往往得分极高，会霸占 Top N 导致交互式会话“召回失明（recall blindness）”。因此查询在扫描前 `_FTS_SCAN_LIMIT = 300` 行之前，先按 `CASE WHEN s.source = 'cron' THEN 1 ELSE 0 END ASC, bm25(messages_fts) ASC` 排序，把交互式会话永远排在同匹配的 Cron 会话之前，同时保留 Cron 在无交互命中时的可达性。
4. **压缩谱系去重（`resolve_lineage_root`）**：一次长会话经过 3 次压缩会拆成 4 个 `session_id`；`resolve_lineage_root()` 沿 `parent_session_id` 链表回溯到根会话 ID（带循环引用保护），确保同一条血缘链路在结果中只占 1 个名额。
5. **Bookends 去摘要污染（复现 Hermes `#43175`）**：每个命中会话除返回锚点前后 `±5` 条消息外，还附带首尾各 3 条 `bookend_start` / `bookend_end` 作为上下文骨架；构造 Bookends 时通过 [`is_compaction_message()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/storage/models.py#L164-L166) 剔除 `[CONTEXT COMPACTION` / `[CONTEXT SUMMARY]:` 机器摘要前缀，防止把旧压缩载荷重新灌进新会话。

### 5.3 三态单形接口（[`create_session_search_tool`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/session_search_tool.py#L16-L94)）

| 参数组合 | 推断模式 | 底层调用与输出 |
| --- | --- | --- |
| 传 `query` | **DISCOVERY** | `search_discover(query, exclude_thread_id=...)` -> Top N 命中会话 + 锚点窗口 + Bookends |
| 传 `session_id` + `around_message_id` | **SCROLL** | `scroll_messages(..., window=5)` -> 指定锚点前后切片与 `has_more_before`/`has_more_after` 翻页标记 |
| 不传参数 | **BROWSE** | `browse_sessions(limit=10)` -> 按时间倒序列出近期会话元数据与消息数 |
