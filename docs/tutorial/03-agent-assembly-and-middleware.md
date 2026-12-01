# 03 · Agent 装配、CompositeBackend 与中间件插槽

> 对应源码：[factory.py](../../luban/agent/factory.py)、[backend.py](../../luban/agent/backend.py)、[models.py](../../luban/agent/models.py)、[context.py](../../luban/middleware/context.py)

拿到 `HermesConfig` 与 `HermesPaths` 后，Luban 并不是把所有 Prompt 和工具揉进一个巨型类里，而是通过 `build_hermes_agent()` 声明式地拼装出 **服务实例 + 虚拟文件系统 + 模型链 + 中间件栈**，再交给 `deepagents.create_deep_agent()` 编译为 LangGraph `CompiledStateGraph`。本章拆解这一装配层的核心机制。

---

## 1. 为什么这样设计（原理与权衡）

### 1.1 中间件装配顺序与「同名槽位原地替换」

`create_deep_agent()` 内部自带一组默认中间件槽位（摘要压缩、文件系统工具、子 Agent 调度、技能加载等）。如果开发者只是盲目往列表末尾追加自定义中间件，往往会导致**工具重复注册**或**钩子执行顺序错乱**。

Luban 利用 DeepAgents 的「按 `middleware.name` 原地替换默认槽位」机制，把装配行为做成显式可控的流水线：

- **替换压缩槽位**：`_build_summarization_middleware()` 占据 `SummarizationMiddleware` 槽位，把 `config.context.auto_compact_threshold` 绑定到按模型上下文比例（或无 `profile` 时的 200k 兜底 Token 阈值）触发的自动摘要；
- **替换文件槽位**：读写模式传入带自定义 `grep` 描述的 `FilesystemMiddleware`，只读模式（如评测或受限沙箱）切换为 `_build_read_only_fs_middleware()`；
- **按需关闭子 Agent**：当 `config.toolsets.subagents_enabled` 为 `False` 时，注入空实现 `_DisabledSubAgentMiddleware`（`name == "SubAgentMiddleware"`），零侵入屏蔽默认子 Agent 能力；
- **替换技能槽位**：`HermesSkillsMiddleware` 保留 `name="SkillsMiddleware"`，原地替换默认技能中间件，从而在不改变底层图结构的前提下实现「同会话技能 Pin 住、保护 Prompt Cache」；
- **其余中间件严格排序**：上下文冻结 → 记忆注入 → 学习提醒 → 会话归档 → 循环熔断 → 非交互危险命令拦截 → 模型降级回退。

### 1.2 `CompositeBackend` 虚拟路径与权限边界

让模型直接拿宿主机绝对路径调 `write_file` 是生产环境的常见事故源：模型可能误改 `~/.luban/memories/MEMORY.md` 或技能目录，从而绕过 `memory` / `skill_manage` 工具内置的字数预算、Drift Guard 与威胁扫描。

Luban 用 `CompositeBackend` 将不同目录映射为统一虚拟路径，并叠加 `FilesystemPermission` 写保护：

- `/`（默认路由）：指向当前 `workspace_dir`，读写模式用 `_RegexLocalShellBackend`（开启 `virtual_mode=True` 与 `inherit_env=False`，防止泄漏宿主机敏感环境变量），只读模式用 `_RegexFilesystemBackend`；
- `/memories/`、`/skills/`、`/builtin-skills/` 及配置中的 `/extra-skills-{idx}/`：挂载为独立 `FilesystemBackend`，但统一施加 `FilesystemPermission(operations=["write"], mode="deny")`；
- **正则 `grep` 升级**：通过 `_RegexGrepMixin` 覆写 DeepAgents 默认仅支持字面量的 `grep`，优先调用 `rg`（语法非法时自动回退 `--fixed-strings`），无 `rg` 时回退纯 Python 正则搜索，并强制校验路径不逃逸工作区、单文件上限 2MB、结果上限 200 条。

### 1.3 `create_chat_model` 与 `unwrap_chat_model` 的拆包权衡

模型层需要同时满足两个调用方：
1. **独立调用方**（脚本、测试、单次工具调用）：希望 `create_chat_model()` 直接返回一个自带 `.with_fallbacks()` 容错链的 Runnable；
2. **`create_deep_agent()` 图编译器**：要求入参 `model` 必须是具体的 `BaseChatModel`（用于读取 `model.profile` 计算摘要阈值、绑定工具 Schema），回退逻辑则应交由 `ModelFallbackMiddleware` 在图内接管。

`unwrap_chat_model()` 在装配期把 `RunnableWithFallbacks` 拆回 `(active_model, fallback_models)`，既不重复造两套模型工厂，又避免图编译阶段类型不兼容。

### 1.4 `HermesContextMiddleware` 的 Git 边界发现与首轮冻结

项目上下文文件（`SOUL.md`、`.hermes.md`/`HERMES.md`、`AGENTS.md`/`agents.md`）若每轮都重新读盘并拼接到 System Prompt，不仅浪费 I/O，一旦磁盘文件在中途被修改，还会让整条会话的 **Prompt Cache 瞬间失效**。因此 Luban 选择：
- 沿 `workspace_dir` 向上扫描至最近的 `.git` 根目录即止，避免误读父级无关仓库的规则；
- 经 `ThreatScanner(scope="context")` 扫描拦截 Prompt Injection，并用「75% 头部 + 25% 尾部」截断超长文本；
- 在 `before_agent` 阶段将结果写入私有状态 `frozen_context`，同会话后续轮次直接复用。

---

## 2. 装配与中间件调用链图

```mermaid
flowchart TD
    CFG["HermesConfig + HermesPaths + workspace_dir"] --> SVC["初始化领域服务 (Memory / Skill / Archive / ApprovalPolicy)"]
    CFG --> BKD["build_hermes_backend + mount_extra_skill_dirs"]
    CFG --> MDL["create_chat_model -> unwrap_chat_model"]

    BKD --> CB["CompositeBackend: / (workspace) + /memories/ + /skills/ + /builtin-skills/"]
    BKD --> PERM["FilesystemPermission (deny write on protected paths)"]

    MDL --> ACT["active_model (BaseChatModel)"]
    MDL --> FB["fallback_models (list)"]

    subgraph MW["middlewares 装配顺序 (含同名槽位替换)"]
        M1["1. SummarizationMiddleware (槽位替换)"]
        M2["2. FilesystemMiddleware / ReadOnlyFS (槽位替换)"]
        M3["3. _DisabledSubAgentMiddleware (可选槽位替换)"]
        M4["4. HermesContextMiddleware (首轮冻结 SOUL/HERMES/AGENTS)"]
        M5["5. HermesMemoryMiddleware + LearningNudgeMiddleware"]
        M6["6. SessionArchiveMiddleware + LoopGuardMiddleware"]
        M7["7. CommandDenyMiddleware (仅 deny_dangerous)"]
        M8["8. ModelFallbackMiddleware (若存在 fallbacks)"]
        M9["9. HermesSkillsMiddleware (name=SkillsMiddleware 槽位替换)"]
        M1 --> M2 --> M3 --> M4 --> M5 --> M6 --> M7 --> M8 --> M9
    end

    SVC --> CDA["deepagents.create_deep_agent(...)"]
    CB --> CDA
    PERM --> CDA
    ACT --> CDA
    FB --> M8
    M9 --> CDA
    CDA --> BUNDLE["HermesAgentBundle (graph + services + backend)"]
```

---

## 3. 核心源码精读

### 3.1 `build_hermes_agent`：槽位替换与中间件栈

在 [factory.py](../../luban/agent/factory.py#L199-L285) 中，所有内置与自定义中间件按固定顺序装入 `middlewares` 列表，并一次性传给 `create_deep_agent()`：

```python
    middlewares: list[AgentMiddleware[Any, Any, Any]] = [
        _build_summarization_middleware(
            active_model, backend, config.context.auto_compact_threshold
        )
    ]
    if read_only_backend:
        middlewares.append(_build_read_only_fs_middleware(backend))
    else:
        middlewares.append(
            FilesystemMiddleware(backend=backend, permissions=permissions, custom_tool_descriptions={...})
        )
    if not config.toolsets.subagents_enabled:
        middlewares.append(_DisabledSubAgentMiddleware())
    middlewares.append(HermesContextMiddleware(paths=paths, workspace_dir=workspace_dir, ...))
    if config.memory.enabled:
        middlewares.append(HermesMemoryMiddleware(memory_store, ...))
        if config.memory.learning_nudge_enabled:
            middlewares.append(LearningNudgeMiddleware(...))
    middlewares.append(SessionArchiveMiddleware(archive, source=source, model_name=model_label))
    middlewares.append(LoopGuardMiddleware(max_consecutive_failures=..., raise_on_trip=True, max_iterations=...))
    if approval_policy.approval_mode == "deny_dangerous":
        middlewares.append(CommandDenyMiddleware(approval_policy))
    if fallback_models:
        middlewares.append(ModelFallbackMiddleware(fallback_models[0], *fallback_models[1:]))
    # Keep `name="SkillsMiddleware"` so create_deep_agent replaces the stock slot in-place.
    middlewares.append(HermesSkillsMiddleware(backend=backend, sources=skill_sources, ...))
```

**解读要点**：
- 返回值打包为 [HermesAgentBundle](../../luban/agent/factory.py#L65-L75)，把编译后的 `graph` 与 `memory_store`、`skill_manager`、`approval_policy`、`session_archive` 绑定在一起，供上层 `AgentSessionRuntime` 和 Web Inspector 直接操作同一份实例。
- `interrupt_on=approval_policy.to_interrupt_on()` 仅在 `prompt` 模式下返回 `execute` 中断配置；在 `deny_dangerous` 模式下为 `None`，改由 `CommandDenyMiddleware` 拦截（详见第 04 章）。

### 3.2 `CompositeBackend` 虚拟路径与只读保护

见 [backend.py](../../luban/agent/backend.py#L177-L216)：

```python
def build_hermes_backend(
    workspace_dir: Path,
    paths: HermesPaths,
    *,
    shell_timeout: int = 120,
    read_only: bool = False,
) -> tuple[CompositeBackend, list[FilesystemPermission]]:
    workspace = Path(workspace_dir).resolve()
    default_backend: BackendProtocol = (
        _RegexFilesystemBackend(root_dir=workspace, virtual_mode=True)
        if read_only
        else _RegexLocalShellBackend(
            root_dir=workspace, virtual_mode=True, timeout=shell_timeout, inherit_env=False
        )
    )
    routes: dict[str, BackendProtocol] = {
        "/memories/": FilesystemBackend(root_dir=paths.memories_dir, virtual_mode=True),
        "/skills/": FilesystemBackend(root_dir=paths.skills_dir, virtual_mode=True),
        "/builtin-skills/": FilesystemBackend(root_dir=BUILTIN_SKILLS_DIR, virtual_mode=True),
    }
    protected_paths = ["/memories/**", "/skills/**", "/builtin-skills/**"]
    if read_only:
        protected_paths.append("/**")
    permissions = [FilesystemPermission(operations=["write"], paths=protected_paths, mode="deny")]
    return CompositeBackend(default=default_backend, routes=routes), permissions
```

**解读要点**：
- `mount_extra_skill_dirs()`（[backend.py](../../luban/agent/backend.py#L218-L249)）动态挂载额外技能目录后，会重新按路由前缀长度降序排序 `backend.sorted_routes`，并追加对应的 `write` 拒绝规则，同时保证最终技能优先级顺序为 `builtin-skills < extra-skills-* < user /skills/`。

### 3.3 `unwrap_chat_model`：从回退链还原主备模型

见 [models.py](../../luban/agent/models.py#L71-L84)：

```python
def unwrap_chat_model(
    model: BaseChatModel | RunnableWithFallbacks[Any, Any],
) -> tuple[BaseChatModel, list[BaseChatModel]]:
    if isinstance(model, RunnableWithFallbacks):
        primary = cast(BaseChatModel, model.runnable)
        fallbacks = [cast(BaseChatModel, fb) for fb in model.fallbacks]
        return primary, fallbacks
    return model, []
```

**解读要点**：
- [create_chat_model](../../luban/agent/models.py#L44-L69) 会对 `config.fallbacks` 去重并过滤与 `primary` 重复的模型名；当未配置备选模型时直接返回 `BaseChatModel`，有备选时返回 `primary.with_fallbacks(fallback_models)`。
- `unwrap_chat_model()` 使得调用方无论是传自定义 mock 模型还是配置构造出的回退链，都能平滑接入 `create_deep_agent()`。

### 3.4 `HermesContextMiddleware`：一次发现、全会话冻结

见 [context.py](../../luban/middleware/context.py#L185-L218)：

```python
    def before_agent(
        self,
        state: HermesContextState,
        runtime: Runtime[ContextT] | None = None,
    ) -> dict[str, Any] | None:
        del runtime
        if state.get("frozen_context") is not None:
            return None
        return {"frozen_context": self._build_frozen_context()}

    def _inject_context(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        frozen = request.state.get("frozen_context")
        if not frozen:
            return request
        new_system_message = append_to_system_message(request.system_message, frozen)
        return request.override(system_message=new_system_message)
```

**解读要点**：
- `frozen_context` 标注了 `PrivateStateAttr`（[context.py](../../luban/middleware/context.py#L33-L37)），不会污染对外暴露的对话消息历史，且被 Checkpointer 持久化在 thread 状态中，跨多轮对话甚至重启恢复后仍保持完全一致的系统提示前缀。

---

## 4. 动手小实验 & 迁移到新 Agent 要点

### 5 分钟动手实验

1. **跑通中间件与正则 `grep` 单元测试**，验证上下文冻结、截断与路径越界保护：
   ```bash
   pytest tests/unit/test_middleware.py tests/unit/test_sdk_tool_upgrades.py -v
   ```
2. **一行命令检查虚拟路由与写保护规则**：
   ```bash
   uv run python -c "from pathlib import Path; from luban.config import resolve_paths; from luban.agent.backend import build_hermes_backend; b, p = build_hermes_backend(Path('.'), resolve_paths()); print('routes:', list(b.routes)); print('perms:', p)"
   ```
   尝试将 `read_only=True` 传入上式，观察 `protected_paths` 自动增加 `"/**"` 且默认后端切换为 `_RegexFilesystemBackend`。

### 迁移到新 Agent 的复用准则

1. **用 Bundle 统一装配出口**：不要让 CLI、Web、定时任务各自拼图，所有入口必须共享同一个 `build_*_agent()` 工厂与返回值对象。
2. **用虚拟路径 + 写拒绝守住领域不变量**：凡是有专门管理工具（记忆、技能、知识库）的目录，一律只读挂载给文件工具，杜绝模型绕过校验直接改写。
3. **中间件显式排序 + 槽位替换**：明确区分「改写系统提示词的中间件」「记录状态的中间件」和「拦截工具调用的中间件」，避免隐式顺序依赖。
4. **静态上下文必须首轮冻结**：项目说明、角色设定等文件只在会话首轮读取、扫描并写入私有状态，既防 Prompt Injection 又保 Prompt Cache 命中率。

---

> 上一章：**[02 · 扁平分层架构、配置模型与密钥隔离](./02-config-and-architecture.md)**  
> 下一章：**[04 · 窄腰工具体系、MCP 热加载与安全防线](./04-tools-mcp-and-security.md)**，深入拆解 `ToolsetRegistry`、MCP 运行时热重载与双通道安全拦截。
