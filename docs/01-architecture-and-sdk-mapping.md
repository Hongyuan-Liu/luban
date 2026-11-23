# 01 · 分层架构与 DeepAgents `0.7.41` SDK 映射深度解析

本文聚焦 [`src/deepagents_hermes/agent/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/factory.py) 如何组装 [`deepagents==0.7.41`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents/libs/deepagents/deepagents/graph.py) 图实例，重点剖析 `create_deep_agent()` 的 **14 层 Middleware 栈顺序**、**同名槽位原地替换机制**、**`RunnableWithFallbacks` 拆包**，以及 **`CompositeBackend` + `FilesystemPermission` 的核心权限陷阱**。

---

## 1. 严格单向分层与依赖解耦

项目自底向上划分为 6 层，只允许上层导入下层，严禁逆向依赖：

```mermaid
flowchart TB
    L6["6. Surfaces: cli/ | cron/ | gateway/"] --> L5["5. Runtime: runtime/ (AgentSessionRuntime, _state_ops, commands, events)"]
    L5 --> L4["4. Agent Assembly: agent/ (factory.py, backend.py, models.py, subagents.py)"]
    L4 --> L3["3. Extensions: middleware/ | tools/"]
    L3 --> L2["2. Domain Services: memory/ | skills/ | security/ | storage/"]
    L2 --> L1["1. Foundation: config/ (paths, schema, loader, logging)"]
    L3 -. "Protocol 依赖倒置: CronStoreProtocol" .-> L6
```

- **依赖倒置示例**：[`tools/cron_tool.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/tools/cron_tool.py#L12-L43) 定义 `@runtime_checkable class CronStoreProtocol(Protocol)`，由上层 [`cron/store.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/cron/store.py#L67) 中的 `CronStore` 结构化实现，从而使 `tools/` 永远不需要导入 `cron/`。
- **领域层纯净度**：`memory/`、`skills/`、`security/`、`storage/` 均不依赖 LangGraph 图或表面适配器，均可脱离 Agent 运行时独立单元测试。

---

## 2. `create_deep_agent()` 的 14 层 Middleware 栈真相

理解 DeepAgents 的关键在于拆解 [`deepagents/graph.py`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents/libs/deepagents/deepagents/graph.py#L626-L1023) 中 `create_deep_agent()` 的中间件组装顺序。

### 2.1 SDK 内部装配逻辑与 `_apply_custom_middleware()`

`create_deep_agent()` 内部按如下步骤组装 `deepagent_middleware`：

1. **构建核心 Base 栈** 并记录 `_main_core_names = {m.name for m in deepagent_middleware}`（即 `FilesystemMiddleware`、`SubAgentMiddleware`、`_ParentNotifierMiddleware`、`SummarizationMiddleware`、`PatchToolCallsMiddleware`）。
2. **构建 Tail 尾栈**：依次追加 `SkillsMiddleware`（当 `skills` 非空时）、`append_prompt_caching_middleware()`（内置 `_LazyAnthropicPromptCachingMiddleware`，及可选 Bedrock/Fireworks 缓存中间件）、`MemoryMiddleware`（当 `memory` 非空时）、`HumanInTheLoopMiddleware`（当合并后 `interrupt_on` 非空时）、`UnsupportedContentMiddleware`、`ModelRefusalMiddleware`。
3. **调用 `_apply_custom_middleware(deepagent_middleware, middleware, core_names=_main_core_names)`**：
   - 若传入的自定义中间件 `.name` **已存在于栈中**：在原索引位置**原地替换**（`SkillsMiddleware` 或 `FilesystemMiddleware` 都适用；若替换 `FilesystemMiddleware` 且自身未配置权限，还会通过 `_with_permissions(m._permissions)` 继承 Agent 的权限规则！）。
   - 若传入的中间件为**全新名称**：插入到最后一个 `_main_core_names` 成员**之后**、Tail 尾栈**之前**（即位于 `PatchToolCallsMiddleware` 之后、`SkillsMiddleware` 之前）。

### 2.2 `build_hermes_agent()` 产出的实际 14 层栈

通过运行 [`build_hermes_agent`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/factory.py#L100-L256) 对标准配置（`approval_mode="prompt"`、`memory.enabled=True`）进行运行时自检，得到的精确 14 层栈如下：

```mermaid
flowchart TD
    subgraph Base["DeepAgents Base Stack (_main_core_names)"]
        M1["1. FilesystemMiddleware (name='FilesystemMiddleware')\n绑定 CompositeBackend 与 /memories/**, /skills/** 只读规则"]
        M2["2. SubAgentMiddleware (name='SubAgentMiddleware')\n托管 general-purpose + researcher + 可选 worker"]
        M3["3. _ParentNotifierMiddleware"]
        M4["4. SummarizationMiddleware (name='SummarizationMiddleware')\n由 _build_summarization_middleware 原地替换，接入 auto_compact_threshold"]
        M5["5. PatchToolCallsMiddleware\n修补断链/未闭合 tool_call"]
    end

    subgraph Hermes["Hermes Custom Middleware (插在 Base 之后、Tail 之前)"]
        M6["6. HermesContextMiddleware\n首轮冻结 SOUL.md / .hermes.md / AGENTS.md + ThreatScanner"]
        M7["7. HermesMemoryMiddleware\n首轮冻结 MEMORY.md / USER.md 快照"]
        M8["8. LearningNudgeMiddleware\n记录工具轮次并在下一轮瞬态注入反思提醒"]
        M9["9. SessionArchiveMiddleware\n持久化对话/用量到 FTS5 + 监听压缩事件切分谱系"]
    end

    subgraph Tail["DeepAgents Tail Stack"]
        M10["10. HermesSkillsMiddleware (name='SkillsMiddleware')\n原地替换默认槽位；冻结技能索引 + 同会话 pinned_skills 探测"]
        M11["11. _LazyAnthropicPromptCachingMiddleware (name='AnthropicPromptCachingMiddleware')\n自动注入 cache_control 断点"]
        M12["12. HumanInTheLoopMiddleware\n由 ApprovalPolicy.to_interrupt_on() 驱动高危 execute 挂起"]
        M13["13. UnsupportedContentMiddleware"]
        M14["14. ModelRefusalMiddleware"]
    end

    Base --> Hermes --> Tail
```

> [!NOTE]
> **条件变体说明**：
> - 当 `approval_policy.approval_mode == "deny_dangerous"` 时，`factory.py` 会追加 `CommandDenyMiddleware`（位于第 9 与第 10 层之间），同时 `to_interrupt_on()` 返回 `None`，第 12 层 `HumanInTheLoopMiddleware` 被省略。
> - 当配置了 fallback 模型时，`ModelFallbackMiddleware` 插入在 `HermesSkillsMiddleware` 之前，确保第 14 层 `ModelRefusalMiddleware` 与上游异常能先被 Fallback 捕获或透传，且技能工具披露作用于最终被调用的模型。
> - 当 `read_only_backend=True` 且 `"webhook_safe"` 在 `enabled_toolsets` 中时，传入 `_build_read_only_fs_middleware(backend)` 原地替换第 1 层 `FilesystemMiddleware`，仅暴露 `["ls", "read_file", "glob", "grep"]`。
> - 我们**刻意不向 `create_deep_agent()` 传递 `memory=[...]`**，而是由第 7 层 `HermesMemoryMiddleware` 接管策展记忆（原因：原生 `MemoryMiddleware` 会直接加载 `AGENTS.md` 且缺乏 `CuratedMemoryStore` 的 `§` 分隔与冻结契约）；`AGENTS.md` 统一由第 6 层 `HermesContextMiddleware` 附带 `ThreatScanner` 扫描加载。

---

## 3. 两个核心 SDK 适配技巧解析

### 3.1 `HermesSkillsMiddleware` 的“同名槽位替换”机制

在 `deepagents==0.7.41` 中，`create_deep_agent()` 有一个微妙约束：如果用户没传 `skills=[...]`，默认就不会装配 `SkillsMiddleware`；但如果传了 `skills=skill_sources`，就会自动创建一个默认的 `SkillsMiddleware`。为了让自定义实现接管同一个位置（保证排在 `HermesContextMiddleware` / `ModelFallbackMiddleware` 之后、`_LazyAnthropicPromptCachingMiddleware` 之前），[`HermesSkillsMiddleware`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/skills.py#L34-L63) 显式重写了 `name` 属性：

```python
@property
def name(self) -> str:
    """Match stock `SkillsMiddleware` slot name so `create_deep_agent` replaces it in-place."""
    return "SkillsMiddleware"
```

同时，[`build_hermes_agent()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/factory.py#L220-L247) 既把 `HermesSkillsMiddleware` 放入 `middleware=[...]`，又传入 `skills=skill_sources` 给 `create_deep_agent()`。如此一来：
- `create_deep_agent()` 在第 10 层先构造默认 `SkillsMiddleware`；
- `_apply_custom_middleware()` 检测到 `m.name == "SkillsMiddleware"` 命中已有名字，立即用 `HermesSkillsMiddleware` **原地替换**；
- `HermesSkillsMiddleware` 还得以访问全部 `skill_sources` 并支持 `disabled_skills` 过滤与同会话 `pinned_skills` 后端探测。

### 3.2 `RunnableWithFallbacks` 拆包与 `ModelFallbackMiddleware`

[`create_chat_model()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/models.py#L32-L56) 当 `config.fallbacks` 非空时会返回 `primary.with_fallbacks(fallback_models)`（类型为 `RunnableWithFallbacks`）。但 `create_deep_agent()` 内部调用 `resolve_model()` 与 `_harness_profile_for_model()` 时要求主参数 `model` 必须是 `BaseChatModel`（否则缺少模型能力描述与 `.bind_tools()` 接口或触发兼容性问题）。

因此 [`unwrap_chat_model()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/models.py#L59-L72) 负责把 `RunnableWithFallbacks` 拆成 `(primary_model, fallback_models)`，再将 `fallback_models` 包装为 `ModelFallbackMiddleware(fallback_models[0], *fallback_models[1:])`，分别挂载到主 Agent 栈与 [`build_general_purpose_subagent()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py#L69-L70) 上（相关验证见 [`test_agent_models_fallbacks_and_subagents`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_agent_e2e.py#L478-L616)）。

---

## 4. `CompositeBackend` 虚拟路径路由与 `FilesystemPermission` 陷阱

[`agent/backend.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/backend.py) 通过 DeepAgents `CompositeBackend` 把多种存储位置与信任边界统一挂载在同一 `BackendProtocol` 之下：

| 虚拟路径前缀 | 底层 Backend | `FilesystemPermission` 策略 | 设计目的 |
| --- | --- | --- | --- |
| `/`（默认路由） | 可执行模式：`LocalShellBackend(root_dir=workspace, virtual_mode=True, inherit_env=False)`<br>只读模式：`FilesystemBackend(root_dir=workspace, virtual_mode=True)` | 仅当 `read_only=True` 时追加 `"/**"` `deny write` | `virtual_mode=True` 防止文件工具跨出工作区；`inherit_env=False` 避免子进程直接泄露环境变量密钥 |
| `/memories/` | `FilesystemBackend(root_dir=paths.memories_dir, virtual_mode=True)` | `operations=["write"], paths=["/memories/**"], mode="deny"` | 禁止直接 `write_file`/`edit_file` 改记忆，强制经由带漂移检测和威胁扫描的 `memory` 工具写入 |
| `/skills/` | `FilesystemBackend(root_dir=paths.skills_dir, virtual_mode=True)` | `operations=["write"], paths=["/skills/**"], mode="deny"` | 禁止绕过 `SkillManager` 直接落盘未扫描技能 |
| `/builtin-skills/` | `FilesystemBackend(root_dir=BUILTIN_SKILLS_DIR, virtual_mode=True)` | `operations=["write"], paths=["/builtin-skills/**"], mode="deny"` | 随包附带示范技能只读挂载；`/skills/` 在 `sources` 列表靠后，遵循“后加载覆盖先加载” |
| `/extra-skills-{idx}/` | `FilesystemBackend(root_dir=resolved, virtual_mode=True)` | `operations=["write"], paths=["/extra-skills-{idx}/**"], mode="deny"` | 由 [`mount_extra_skill_dirs()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/backend.py#L61-L92) 动态挂载并重建 `backend.sorted_routes` |

### 4.1 关键 SDK 踩坑：`supports_execution()` 与 `_all_paths_scoped_to_routes()`

深入排查 [`deepagents/middleware/filesystem.py`](file:///home/liuhongyuan/workspace/opensource/agents/deepagents/libs/deepagents/deepagents/middleware/filesystem.py) 可以发现两条极其重要的源码机制：

1. **为什么把 `LocalShellBackend` 放在 `CompositeBackend.default` 就能自动获得 `execute` 工具？**
   因为模块函数 `supports_execution(backend)` 对 `CompositeBackend` 的判定逻辑就是：
   ```python
   if isinstance(backend, CompositeBackend):
       return isinstance(backend.default, SandboxBackendProtocol)
   ```
   `LocalShellBackend` 实现了 `SandboxBackendProtocol`，因此只要它位于 `default` 槽位，模型就能原生获得 `execute` 以及 `ls`、`read_file`、`write_file`、`edit_file`、`glob`、`grep`。
2. **为什么带 `execute` 的 `CompositeBackend` 绝对不能在 `permissions` 中写 `"/**"`？**
   在 `FilesystemMiddleware._set_permissions()` 中，SDK 存在如下硬校验：
   ```python
   if permissions and supports_execution(self.backend) and not _all_paths_scoped_to_routes(permissions, self.backend):
       raise ValueError("FilesystemMiddleware does not yet support permissions with backends that provide command execution ...")
   ```
   而 `_all_paths_scoped_to_routes()` 会检查**每一条权限路径是否以 `backend.routes` 的某个显式路由前缀开头**。如果默认后端支持 `execute`，你却试图用 `FilesystemPermission(paths=["/**"], mode="deny")` 拦截工作区写操作，DeepAgents 会直接抛出 `ValueError`——因为 `execute` 命令可以在 Shell 里绕过文件工具权限，不能制造虚假的安全感！

因此 [`build_hermes_backend()`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/backend.py#L46-L58) 的实现策略是：
- **标准读写模式（`read_only=False`）**：`permissions` 仅锁定路由子目录（`/memories/**`、`/skills/**`、`/builtin-skills/**`、`/extra-skills-{idx}/**`）；对 Shell 命令的控制全部交给 `HumanInTheLoopMiddleware` / `CommandDenyMiddleware`。
- **只读模式（`read_only=True`）**：将 `default` 切换为非沙箱的 `FilesystemBackend`，此时 `supports_execution(backend)` 为 `False`，从而**不再暴露 `execute` 工具**并把 `"/**"` 加入 `protected_paths`，通过 `FilesystemPermission` 拒绝写操作（如 [`test_e2e_read_only_backend_omits_execute_and_enforces_permissions`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/tests/integration/test_agent_e2e.py#L388-L476) 所示，主 Agent 此时仍保留 `write_file` 工具 Schema，并在调用时被 `FilesystemPermission` 拦截返回 permission denied）。若需要**在工具 Schema 层直接剥离 `write_file`/`edit_file`/`delete`**，则通过 [`_build_read_only_fs_middleware(backend)`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py#L38-L44) 实现：目前应用于挂载 `webhook_safe` 工具集的主 Agent（[`agent/factory.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/factory.py#L149-L151)）、`read_only_backend=True` 下的 `general-purpose` 子 Agent（[`agent/subagents.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/subagents.py#L65-L66)）以及只读 `researcher` 子 Agent。

---

## 5. `build_hermes_agent()` 完整装配时序

```mermaid
sequenceDiagram
    participant Caller as "Runtime / Caller"
    participant Factory as "build_hermes_agent()"
    participant Backend as "build_hermes_backend()"
    participant Registry as "ToolsetRegistry"
    participant SDK as "create_deep_agent()"

    Caller->>Factory: "config, paths, workspace_dir, checkpointer, ..."
    Factory->>Factory: "paths.ensure_dirs() + 创建 CuratedMemoryStore / SkillManager / SessionArchive / ApprovalPolicy"
    Factory->>Backend: "build_hermes_backend(..., read_only=read_only_backend)"
    Backend-->>Factory: "CompositeBackend + permissions"
    Factory->>Backend: "mount_extra_skill_dirs(backend, permissions, extra_dirs)"
    Backend-->>Factory: "skill_sources = ['/builtin-skills/', ..., '/skills/']"
    Factory->>Factory: "unwrap_chat_model() -> (active_model, fallback_models)"
    Factory->>Registry: "build_default_registry().build_tools(tool_ctx, enabled_toolsets, extra_tools)"
    Factory->>Factory: "build_general_purpose_subagent() + build_default_subagents()"
    Factory->>Factory: "组装 Custom Middlewares (Summarization, Context, Memory, Nudge, Archive, [Deny], [Fallback], HermesSkills)"
    Factory->>SDK: "create_deep_agent(model, tools, middleware, subagents, skills, permissions, backend, interrupt_on, checkpointer)"
    SDK-->>Factory: "CompiledStateGraph"
    Factory-->>Caller: "HermesAgentBundle(graph, backend, memory_store, skill_manager, approval_policy, session_archive)"
```
