# 02 · 上下文工程与 Prompt Cache 守恒

> **核心公理**：*Per-conversation prompt caching is sacred.* —— 来自 [Hermes Agent `AGENTS.md`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/AGENTS.md#L19-L23)。

在一个多轮编码或研究型会话中，Agent 往往要连续执行 10～50 次工具调用。如果不保护 System Prompt 前缀稳定性，每次调用工具写入一条新记忆或修改一个技能就重建 System Prompt，会导致 Anthropic / OpenAI 等 Provider 的前缀缓存每轮失效，Token 费用和首字延迟同时飙升。

本文解析 [`HermesContextMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/context.py#L113-L276) 如何在会话首轮发现、安全扫描并**冻结**上下文，如何与 [`HermesMemoryMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/memory.py#L35-L114) / [`HermesSkillsMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/skills.py#L34-L192) 协同保缓存，以及 DeepAgents 原地压缩与 Hermes 会话轮换之间的架构演进。

---

## 1. 会话期冻结机制与 `PrivateStateAttr`

### 1.1 为什么用 `PrivateStateAttr` 存放在 LangGraph State 中？

在传统单进程实现（如 Hermes [`AIAgent`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/run_agent.py)）中，冻结后的 System Prompt 直接保存在 Python 对象内存属性 `self._cached_system_prompt` 里。但在 LangGraph 中，**服务进程可能重启、请求可能跨进程恢复、子 Agent 会通过 `SubAgentMiddleware` 复制父状态**，因此“冻结快照”必须满足三个条件：

1. **可随对话持久化**：写入 `checkpoints.sqlite`（`AsyncSqliteSaver`），重启进程后恢复同一 `thread_id` 依然用首轮冻结文本，不能重新扫盘破坏缓存。
2. **不污染对外输出与子 Agent**：调用方读 `result` 时不需要看到内部冻结字段；隔离型子 Agent（如 `researcher`）也不能把主 Agent 的 `frozen_context` 合并覆盖回来引发 `InvalidUpdateError`。
3. **跨轮字节级恒等**：首轮写入后，后续轮次跳过磁盘发现直接复用。

DeepAgents 提供了 [`PrivateStateAttr`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents/libs/deepagents/deepagents/middleware/_state.py) 注解精确满足这三点：

```python
class HermesContextState(AgentState):
    """State schema for `HermesContextMiddleware`."""

    frozen_context: NotRequired[Annotated[str, PrivateStateAttr]]
```

- `create_deep_agent()` 通过 [`private_state_field_names(*state_schemas)`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents/libs/deepagents/deepagents/graph.py#L1005-L1011) 收集所有标有 `PrivateStateAttr` 的字段名并注入 `SubAgentMiddleware.private_state_keys`，在派发和合并子 Agent 状态时自动剔除它们。
- **SDK 实战细节**：`private_state_field_names()` 在运行时调用 `typing.get_type_hints(state_schema, include_extras=True)`；若字段类型注解引用了仅在 `if TYPE_CHECKING:` 导入的符号，会触发 `NameError` 并导致整个 schema 的私有字段保护静默失效！因此 `HermesContextState`、`HermesMemoryState`、`LearningNudgeState`、`SessionArchiveState` 中所有类型（`str`, `int`, `bool` 等）均保证运行时可解析（见 [`tests/unit/test_middleware.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/unit/test_middleware.py#L547-L628) 验证）。

### 1.2 生命周期钩子协同

```mermaid
sequenceDiagram
    participant User as "用户输入"
    participant CtxMW as "HermesContextMiddleware"
    participant MemMW as "HermesMemoryMiddleware"
    participant SkillMW as "HermesSkillsMiddleware"
    participant CacheMW as "PromptCachingMiddleware"
    participant LLM as "ChatModel"

    Note over CtxMW,SkillMW: Turn 1: thread_id 首轮初始化
    User->>CtxMW: "before_agent()"
    CtxMW->>CtxMW: "frozen_context is None -> 扫盘+扫描+写入 state['frozen_context']"
    CtxMW->>MemMW: "before_agent()"
    MemMW->>MemMW: "frozen_memory_block is None -> load_from_disk()+写入 state['frozen_memory_block']"
    MemMW->>SkillMW: "before_agent()"
    SkillMW->>SkillMW: "skills_metadata 未加载 -> 扫描后端+过滤 disabled 写入 state['skills_metadata']"
    CtxMW->>MemMW: "wrap_model_call(): append_to_system_message(frozen_context)"
    MemMW->>SkillMW: "wrap_model_call(): append_to_system_message(frozen_memory_block)"
    SkillMW->>CacheMW: "wrap_model_call(): 拼接冻结技能列表"
    CacheMW->>LLM: "发送 SystemMessage (加 cache_control)"

    Note over CtxMW,SkillMW: Turn 2..N: 即使磁盘 SOUL.md / MEMORY.md / SKILL.md 已被修改
    User->>CtxMW: "before_agent()"
    CtxMW-->>MemMW: "frozen_context is not None -> no-op"
    MemMW-->>SkillMW: "reset_turn_failures(); frozen_memory_block is not None -> no-op"
    SkillMW-->>CacheMW: "skills_metadata 已存在 -> no-op"
    CacheMW->>LLM: "SystemMessage 字节级完全相同 -> 稳定命中 Prompt Cache"
```

---

## 2. 上下文文件发现、`.git` 边界与扫描流程

[`HermesContextMiddleware._build_frozen_context()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/context.py#L210-L235) 按确定性顺序拼接 4 个区块（对照 Hermes [`agent/prompt_builder.py`](file:///home/liuhongyuan/workspace/opensource/agents/hermes-agent/agent/prompt_builder.py)）：

1. **Profile 灵魂指令（`SOUL.md`）**：读取 `paths.soul_file`，保留原始内容不做 frontmatter 剥离。
2. **人格指令（`Personality`）**：若配置或 `/personality <name>` 指定了非中性人格（忽略 `""`、`none`、`default`、`neutral`）：
   - 先查内置字典 [`BUILTIN_PERSONALITIES`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/context.py#L33-L41)（`concise`、`pirate`、`teacher`、`reviewer`、`researcher`、`kawaii`、`shakespeare`）；
   - 未命中且名称不含 `/`/`\`/`..` 时，再尝试读取 `$HERMES_HOME/personalities/<name>.md`（带 `.is_relative_to()` 路径逃逸校验）；
   - 否则退化为通用描述并经安全扫描后注入。
3. **项目级 Hermes 指令（`.hermes.md` / `HERMES.md`）**：从 `workspace_dir` 向上遍历至 `.git` 根目录（若没有 `.git`，则**仅在 `workspace_dir` 当前层查找**，防止向上穿越泄漏宿主机上层目录的敏感配置文件）；命中最近的一份即停止，剥离可选 UTF-8 BOM 与 YAML frontmatter。
4. **项目级通用 Agent 指令（`AGENTS.md` / `agents.md`）**：同样在 `.git` 边界内找最近一份并剥离 BOM 与 YAML frontmatter。

### 2.1 先扫描、后截断（关键安全顺序）

在 [`_load_file_section()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/context.py#L134-L155) 中，处理顺序严格为：

```text
读取 UTF-8 文本 -> _strip_bom_and_frontmatter() -> _scan_context_text(scope="context") -> _truncate_text(max_file_chars=20000)
```

- **为什么扫描必须在截断之前？** 若先截断再扫描，攻击者可将诱导指令藏在截断边界之外或被截断工具破坏关键字边界，导致部分恶意片段残留或漏报；先全量执行 [`ThreatScanner.scan(cleaned, scope="context")`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/security/threat_scanner.py#L151-L167)，一旦命中 `prompt_injection_override`、`exfiltration_directive`、`role_hijack`、`hidden_unicode`、`c2_instruction_tag` 任一规则，整份上下文块立刻被替换为 `[BLOCKED: <label> contained potential prompt injection (...). Content not loaded.]`。
- **75%/25% 头尾保留截断**：当单文件超过 `max_file_chars`（默认 `20000`）时，[`_truncate_text()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/context.py#L85-L96) 保留前 75% 与后 25%，中间插入 `[...truncated <label>: read <read_path> for full text]` 指引模型按需读取全文，而非直接丢弃文件尾部的关键收尾规范。

---

## 3. 上下文压缩：Hermes 会话轮换 vs DeepAgents 原地摘要

长对话触及上下文窗口上限时，Hermes 原实现与 DeepAgents 采用两种截然不同的状态模型：

| 对比维度 | Hermes 原实现（`agent/context_compressor.py`） | DeepAgents `0.7.41` + 本项目落地 |
| --- | --- | --- |
| **会话标识策略** | 触发压缩后在数据库中结束当前 `session_id`（`end_reason="compression"`），创建一个全新 `session_id` 并通过 `parent_session_id` 串联，消息数组被就地替换为 `[summary, recent...]` | **在同一 `thread_id` 原地维护 `_summarization_event`**（[`SummarizationEvent`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents/libs/deepagents/deepagents/middleware/summarization.py)），完整原始 `messages` 依然保存在 `AsyncSqliteSaver` 检查点中 |
| **System Prompt 缓存影响** | 压缩是 Hermes 唯一允许破坏前缀缓存的例外，因为消息历史本身已重整 | 同理，压缩后有效消息列表重组为 `[summary_message, *messages[cutoff_index:]]`，而 `frozen_context` / `frozen_memory_block` / `skills_metadata` 依然保持稳定 |
| **与 `/undo` 的兼容性** | 轮换后很难直接回退到压缩前的历史数组 | 因为原始消息未被物理删除，`/undo` 可以**跨越压缩边界**回到压缩之前的任意检查点，直接撤销错误摘要（见 [`test_runtime_manual_compress_updates_summarization_event_and_splits_archive`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_runtime.py#L136-L203)） |
| **历史检索谱系** | 直接在 `sessions` 表按 `parent_session_id` 链表去重 | 由 [`SessionArchiveMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/session_archive.py) 监听 `cutoff_index` 变化，将 `N` 个归档 `session_id` 映射回同一 `thread_id`，既保 `/undo` 又保谱系去重！ |

### 3.1 为什么手动 `/compress` 不挂载 SDK 的 `SummarizationToolMiddleware`？

DeepAgents 提供了一个面向模型的 `SummarizationToolMiddleware`，允许模型自己调用压缩工具，但它受制于约 50% 上下文占用的硬阈值门控，且每轮都要向模型多暴露一个工具 Schema（违背 Hermes“窄腰原则”）。

因此本项目的架构决断是：
1. **自动压缩**：在 `factory.py` 中通过 [`_build_summarization_middleware()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/factory.py#L71-L97) 构造 `SummarizationMiddleware` 原地替换 `create_deep_agent()` 第 4 层槽位，将 `config.context.auto_compact_threshold` 绑定到压缩触发阈值（支持模型 `profile["max_input_tokens"]` 按比例触发或无 Profile 回退计数），并保留大工具结果 offload 到后端文件的能力。
2. **手动 `/compress`（或 `/compact`）**：由 [`compress_thread_on_graph()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/runtime/_state_ops.py#L345-L429) 在运行时层执行（若当前存在未决 `state.interrupts` 工具审批挂起，则安全拒绝并提示先处理审批或 `/undo`）：
   - 通过 `_effective_messages_for_summary()` 读取尚未被上次 `_summarization_event` 摘要过的有效消息切片（若已在末尾无新消息则提示无需压缩，防止重复无效摘要）；
   - 在 `try/except Exception` 保护下直接调用当前模型（失败或空响应时自动回退 `_fallback_summary()` 兜底）生成摘要，构造 `HumanMessage(content=f"[CONTEXT SUMMARY]: {summary_text}", additional_kwargs={"lc_source": "summarization"})` 和 `SummarizationEvent(cutoff_index=len(messages), ...)`；
   - 同步调用 `session_archive.split_session_on_compression(thread_id, new_session_id)` 关闭旧归档段、开启新归档段；
   - **关键防二次切分（Double-Split Guard）**：调用 `graph.aupdate_state()` 时，**同时写入** 4 个字段：
     ```python
     {
         "_summarization_event": event,
         "last_summarization_cutoff": cutoff_index,
         "active_archive_session_id": created.session_id,
         "archived_message_count": cutoff_index,
     }
     ```
     正因为 `last_summarization_cutoff` 与 `active_archive_session_id` 在图状态中被同步推进，下一轮结束时 `SessionArchiveMiddleware.after_agent()` 看到 `new_cutoff == last_cutoff`，就不会误判成“又发生了一次新压缩”而重复切分归档段！

---

## 4. 验证与调试入口

- **中间件单测**：`test_context_middleware_freezes_scans_and_respects_git_boundary`、`test_context_middleware_no_git_stops_at_cwd_personality_and_truncates`（[`tests/unit/test_middleware.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/unit/test_middleware.py#L69-L152)）
- **缓存不变性端到端测试**：`test_e2e_frozen_prompt_cache_and_next_session_memory_refresh`（[`tests/integration/test_agent_e2e.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_agent_e2e.py#L44-L106)）
- **压缩与跨压缩 `/undo` 测试**：`test_runtime_manual_compress_updates_summarization_event_and_splits_archive`（[`tests/integration/test_runtime.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_runtime.py#L136-L203)）
