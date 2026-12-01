# 05 · 记忆系统、渐进式技能、学习反思与 FTS5 归档

> 对应源码：[store.py](../../luban/memory/store.py)、[formatter.py](../../luban/memory/formatter.py)、[memory.py](../../luban/middleware/memory.py)、[learning_nudge.py](../../luban/middleware/learning_nudge.py)、[manager.py](../../luban/skills/manager.py)、[skills.py](../../luban/middleware/skills.py)、[session_archive.py](../../luban/middleware/session_archive.py)、[session_archive.py (storage)](../../luban/storage/session_archive.py)、[models.py](../../luban/storage/models.py)

长期记忆、可复用技能与历史会话检索，是 Agent 从「单次问答脚本」走向「跨会话持续进化的工作伙伴」的关键三件套。但在生产环境中，这三个模块最容易犯的共同错误是：**每轮动态拼接系统提示词，导致 Prompt Cache 彻底失效，延迟与成本瞬间翻倍**。本章拆解 Luban 如何以「会话内 Prompt Cache 守恒」为主线，统筹记忆、学习反思、技能与 FTS5 归档四套子系统。

---

## 1. 为什么这样设计（原理与权衡）

### 1.1 会话内 Prompt Cache 守恒：冻结前缀，而非实时刷新

主流模型（Anthropic / OpenAI / DeepSeek 等）都对稳定的 System Prompt 与历史消息前缀提供高折扣缓存。如果 Agent 在第 3 轮写入一条新记忆或创建了一个新技能，立刻把 System Prompt 改掉，前面所有轮次的缓存前缀就会瞬间作废。

Luban 的统一解法是**「磁盘立即生效，系统提示词按会话冻结」**：
- **记忆冻结**：[HermesMemoryMiddleware](../../luban/middleware/memory.py#L35-L83) 只在会话第 1 轮从磁盘加载 `MEMORY.md`（项目事实，默认上限 2200 字符）与 `USER.md`（用户偏好，默认上限 1375 字符），渲染后冻结到私有状态 `frozen_memory_block`。会话中途调用 `memory` 工具会立即安全落盘，但不会改写当前会话的 System Prompt，待 `/new` 开启新会话时自动生效。
- **学习反思「下轮搭便车」**：[LearningNudgeMiddleware](../../luban/middleware/learning_nudge.py#L45-L74) 不在轮次末尾额外发起一次 LLM 反思调用（避免增加尾延迟），也不改动 System Prompt，而是在满足阈值（默认 `interval_turns=3` 且 `min_tool_calls=5`）后设置 `pending_learning_nudge=True`，在**下一轮用户输入发送给模型前**，于消息列表末尾临时追加一条带 `lc_source="learning_nudge"` 的瞬态 `HumanMessage`，绝不写回持久化状态，也不进入归档。
- **技能渐进式披露与同会话 Pin**：[HermesSkillsMiddleware](../../luban/middleware/skills.py#L34-L174) 启动时只将所有启用技能的 `name` 与 `description`（YAML Frontmatter）索引冻结在 `skills_metadata` 中；用户或模型需要某个技能完整正文时，再按需读取或通过 `/<skill>` 触发 `pinned_skills`。即使技能是在**当前会话中途刚创建的**（不在冻结索引中），中间件也会直接探测后端 `sources` 目录下载并 Pin 注入，依然不破坏 System Prompt 前缀。

### 1.2 `CuratedMemoryStore` 的四道写入防线

让 LLM 自主维护本地 Markdown 记忆文件，如果不加约束很快会出现并发写坏、覆盖用户手工编辑、写入密钥或反复撞字数上限死循环。`CuratedMemoryStore` 通过四道防线兜底：
1. **跨进程文件锁 + 原子写**：所有写操作先获取 `.memory.lock` 排他锁（`fcntl.flock`），再写入同目录临时文件、`os.fsync` 落盘后 `os.replace` 原子替换。
2. **Drift Guard（外部漂移保护）**：每次修改前比对磁盘内容 SHA-256 与上次记录的哈希，并检查条目解析再序列化是否可无损往返（`round_trip != raw`）；一旦检测到外部手工改动或非标准格式，立即拒绝覆盖并生成 `.bak.<timestamp>` 备份。
3. **安全扫描与保留分隔符校验**：写入前调用 `ThreatScanner.first_threat_message(..., scope="strict")` 拦截提示词注入或敏感凭据，并禁止正文包含条目分隔符 `§`。
4. **单轮失败封顶**：`_MAX_FAILURES_PER_TURN = 3`，在每轮 `before_agent` 重置；防止模型因超字数限制在同一轮里无限重试 `memory` 工具。

### 1.3 SQLite FTS5 归档与压缩谱系去重

上下文压缩（`/compact` 或自动摘要）会把一条长会话切分成多个段落。如果直接按段落全文检索，同一场讨论会被重复召回 3～4 次挤占 Top-K。

[SessionArchive](../../luban/storage/session_archive.py#L49-L470) 在 SQLite 中维护 `sessions`、`messages` 与外部内容表 `messages_fts`（`USING fts5(..., tokenize='unicode61')` + 触发器自动同步），并在压缩发生时通过 `parent_session_id` 串联父子段。检索 `search_discover()` 时：
- 先用 `sanitize_fts5_query()` 把用户输入清洗为加双引号的安全 token 序列，防止特殊标点或 FTS5 语法报错；
- 过滤掉 `subagent` / `tool` 内部会话，并将 `cron` 定时任务降权排在人工对话之后；
- 沿 `parent_session_id` 追溯到谱系根节点（`resolve_lineage_root()`），每个压缩谱系只保留 BM25 得分最高的一条命中，同时返回锚点前后 `±window` 条消息与去除了压缩摘要的头尾书签（`bookend_start` / `bookend_end`）。

---

## 2. 架构与调用链图

```mermaid
flowchart TD
    U["用户输入 / 工具调用"] --> M1["HermesMemoryMiddleware"]
    M1 -->|"首轮加载并冻结"| S1["frozen_memory_block (System Prompt 前缀稳定)"]
    M1 --> M2["HermesSkillsMiddleware"]
    M2 -->|"首轮冻结索引 / 中途 /skill 探测后端"| S2["skills_metadata + pinned_skills"]
    M2 --> M3["LearningNudgeMiddleware"]
    M3 -->|"达阈值时下轮末尾追加瞬态 HumanMessage"| LLM["LLM 推理与工具执行"]
    LLM -->|"memory 工具"| MS["CuratedMemoryStore (flock + 原子写 + Drift Guard)"]
    LLM -->|"skill_manage 工具"| SM["SkillManager (Frontmatter 校验 + 路径禁闭 + 回滚)"]
    LLM -->|"每步 after_model / after_agent"| SA["SessionArchiveMiddleware"]
    SA -->|"过滤 learning_nudge / pinned_skill"| DB["SQLite WAL + FTS5 (sessions / messages / messages_fts)"]
    SA -->|"检测 _summarization_event"| SPLIT["split_session_on_compression (串联 parent_session_id)"]
    SPLIT --> DB
```

---

## 3. 核心源码精读

### 3.1 首轮冻结记忆与单轮失败计数重置

见 [luban/middleware/memory.py](../../luban/middleware/memory.py#L66-L83)：

```python
    def before_agent(
        self,
        state: HermesMemoryState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        """Reset turn failure cap and freeze curated memory on turn 1 of a thread."""
        del runtime
        self._store.reset_turn_failures()
        if state.get("frozen_memory_block") is not None:
            return None
        self._store.load_from_disk()
        snapshot = self._current_snapshot_from_store()
        block = render_memory_system_block(
            snapshot,
            memory_char_limit=self._memory_char_limit,
            user_char_limit=self._user_char_limit,
        )
        return {"frozen_memory_block": block}
```

**解读要点**：
- `frozen_memory_block` 声明为 `PrivateStateAttr`（[memory.py](../../luban/middleware/memory.py#L32)），存储在 LangGraph Checkpointer 中但不会暴露给外部输出。
- 第 2 轮起命中 `if state.get("frozen_memory_block") is not None: return None`，确保整场会话的 System Prompt 字节级一致；同时每轮开头仍会调用 `reset_turn_failures()` 恢复单轮 3 次失败额度。

### 3.2 外部漂移检测（Drift Guard）与无损往返保护

见 [luban/memory/store.py](../../luban/memory/store.py#L163-L195)：

```python
            disk_hash = _sha256(raw)
            parsed = _parse_entries(raw)
            round_trip = _serialize_entries(parsed)

            if self._initialized[target]:
                expected_hash = self._last_hashes[target]
                if expected_hash is None or disk_hash != expected_hash:
                    backup = self._create_drift_backup(path, raw)
                    return self._error_result(
                        target,
                        (
                            f"External edit detected in {path.name}; refused overwrite. "
                            f"Backup saved to {backup}. Review and reconcile {path.name} "
                            "or reload the store before retrying."
                        ),
                        entries=self._entries[target],
                        char_limit=limit,
                        drift_backup=str(backup),
                    )
            if round_trip != raw:
                backup = self._create_drift_backup(path, raw)
                return self._error_result(
                    target,
                    (
                        f"{path.name} contains non-round-trippable formatting or manual notes; "
                        f"refused overwrite. Backup saved to {backup}. Clean up {path.name} "
                        "before mutating."
                    ),
                    entries=parsed,
                    char_limit=limit,
                    drift_backup=str(backup),
                )
```

**解读要点**：
- 双重保护确保「绝不静默覆盖人类手写笔记」：既校验文件哈希防并发漂移，也校验 `_serialize_entries(_parse_entries(raw)) == raw` 防非标准排版被吞掉。
- 所有写操作都在 `with self._file_lock():` 保护下执行，备份文件同样走 `_write_atomic()`。

### 3.3 零额外调用的学习反思提醒

见 [luban/middleware/learning_nudge.py](../../luban/middleware/learning_nudge.py#L66-L74) 与 [L110-L134](../../luban/middleware/learning_nudge.py#L110-L134)：

```python
    def _with_transient_nudge(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        if not request.state.get("pending_learning_nudge"):
            return request
        nudge_msg = HumanMessage(
            content=_LEARNING_NUDGE_TEXT,
            additional_kwargs={"lc_source": "learning_nudge"},
        )
        return request.override(messages=[*request.messages, nudge_msg])
```

```python
        if tool_calls:
            called_names = {
                tc.get("name", "") if isinstance(tc, dict) else getattr(tc, "name", "")
                for tc in tool_calls
            }
            if called_names & _LEARNING_TOOLS:
                return {
                    "turns_since_learning": 0,
                    "tool_calls_in_window": 0,
                    "pending_learning_nudge": False,
                }
            return {
                "tool_calls_in_window": tool_calls_count + len(tool_calls),
                "pending_learning_nudge": False,
            }

        # End of an assistant turn (text-only response)
        next_turns = turns + 1
        if next_turns >= self._interval_turns and tool_calls_count >= self._min_tool_calls:
            return {
                "turns_since_learning": 0,
                "tool_calls_in_window": 0,
                "pending_learning_nudge": True,
            }
```

**解读要点**：
- 如果模型已经主动调用了 `memory` 或 `skill_manage`，计数器立即清零，不打扰模型。
- 仅在真正完成多步工具工作后才在下轮末尾临时注入提示；`request.override(messages=...)` 只影响本次发往模型的请求体，不污染 Checkpointer 历史。

### 3.4 同会话新建技能的后端探测与 Pin 注入

见 [luban/middleware/skills.py](../../luban/middleware/skills.py#L114-L128)：

```python
        for name in ordered_names:
            if name in by_name:
                skill = by_name[name]
                known[name] = skill
                download_paths.append(skill["path"])
            else:
                candidates: list[tuple[str, str]] = []
                for source_path in reversed(self.sources):
                    skill_dir = str(PurePosixPath(to_posix_path(source_path)) / name)
                    skill_md = str(PurePosixPath(skill_dir) / "SKILL.md")
                    candidates.append((skill_dir, skill_md))
                    download_paths.append(skill_md)
                missing_candidates[name] = candidates

        return ordered_names, known, missing_candidates, download_paths
```

**解读要点**：
- `self.sources` 按低优先级到高优先级排列（`builtin -> extra -> user`），因此探测新技能时用 `reversed(self.sources)`，保证用户目录优先覆盖内置目录，与 [discover_all_skills()](../../luban/skills/manager.py#L446-L468) 优先级一致。
- 同时 `SkillManager`（[manager.py](../../luban/skills/manager.py#L138-L207)）在创建或修改技能时强制校验 YAML Frontmatter、限制附属文件仅允许落在 `references/templates/scripts/assets` 四个子目录内并禁止符号链接逃逸；开启 `guard_agent_created=True` 时若命中威胁扫描会自动回滚删除。

### 3.5 FTS5 检索的压缩谱系去重

见 [luban/storage/session_archive.py](../../luban/storage/session_archive.py#L432-L452)：

```python
            seen_roots: set[str] = set()
            hits: list[DiscoveryHit] = []
            for row in ranked:
                if row["source"] in _HIDDEN_SOURCES:
                    continue
                session_id = row["session_id"]
                root_id = resolve_lineage_root(session_id, parent_map)
                if root_id in seen_roots:
                    continue
                seen_roots.add(root_id)

                matched_id = int(row["message_id"])
                session_msgs = self._get_session_messages_locked(session_id)
                anchor_msgs, _, _ = slice_around_message(session_msgs, matched_id, window)

                clean_msgs = [m for m in session_msgs if not is_compaction_message(m.content)]
                bookend_start = clean_msgs[:_BOOKEND_SIZE]
                start_ids = {m.id for m in bookend_start}
                bookend_end = [m for m in clean_msgs[-_BOOKEND_SIZE:] if m.id not in start_ids]
```

**解读要点**：
- [SessionArchiveMiddleware](../../luban/middleware/session_archive.py#L214-L259) 在 `after_model` 阶段就增量落盘（而非仅在 `after_agent`），保证轮次中途超时或熔断时已产生的消息与 Token 统计不会丢失；同时跳过 `lc_source` 为 `learning_nudge` 和 `pinned_skill` 的内部消息，保持检索语料干净。
- `resolve_lineage_root()`（[models.py](../../luban/storage/models.py#L279-L289)）带环路保护 `visited` 集合，沿 `parent_session_id` 向上回溯根会话，实现压缩谱系去重。

---

## 4. 动手小实验 & 迁移到新 Agent 要点

### 5 分钟动手实验

1. **运行记忆、技能与归档存储完整单测**：
   ```bash
   .venv/bin/pytest tests/unit/test_memory.py tests/unit/test_skills.py tests/unit/test_storage.py -v
   ```
2. **用一段 Python 亲自验证 Drift Guard 与压缩谱系 FTS5 去重**：
   ```bash
   uv run python -c "from pathlib import Path; import tempfile; from luban.memory import CuratedMemoryStore; from luban.storage import SessionArchive; d = Path(tempfile.mkdtemp()); s = CuratedMemoryStore(d); s.load_from_disk(); print('add:', s.add('memory', 'use uv for deps').success); (d / 'MEMORY.md').write_text('manual edit\n'); r = s.add('memory', 'second'); print('drift blocked:', not r.success, 'backup:', bool(r.drift_backup)); a = SessionArchive(d / 'a.db'); a.create_session('s1', 't1'); a.append_message('s1', 'user', 'deploy redis cluster'); a.split_session_on_compression('t1', 's2'); a.append_message('s2', 'assistant', 'redis cluster ready'); hits = a.search_discover('redis'); print('dedup hits:', len(hits), [h.session_id for h in hits])"
   ```
   预期结果：`add: True`，外部手工修改 `MEMORY.md` 后 `drift blocked: True` 且自动生成备份；两次命中 `redis` 的父子压缩段在检索时被合并为 `dedup hits: 1`。

### 迁移到新 Agent 的复用准则

1. **Prompt Cache 守恒是一等架构约束**：记忆快照与技能目录在会话首轮冻结，运行时变更落盘并延后到下一会话（或走不改前缀的尾部 Pin/瞬态消息）。
2. **文件型记忆必须具备锁、原子写与漂移保护**：只要允许人类与 Agent 共享同一份 Markdown 配置或记忆，Drift Guard + 自动备份就是底线。
3. **反思学习不要加在轮次末尾阻塞用户**：用状态机计数 + 下轮瞬态 `HumanMessage` 搭便车，零尾延迟且不污染对话历史。
4. **全文检索必须与上下文压缩联动**：用 `parent_session_id` 显式建模压缩谱系，查询时按根节点去重，并过滤自动摘要前缀。

---

> 上一章：**[04 · 窄腰工具体系、MCP 热加载与安全防线](./04-tools-mcp-and-security.md)**  
> 下一章：**[06 · 生产级运行时：有界循环熔断、状态修补、独立评审与可观测性](./06-reliable-runtime-and-reviewer.md)**，深入有界循环熔断、超时状态修补与独立只读评审器。
