# 02 · 扁平分层架构、配置模型与密钥隔离

> 对应源码：[schema.py](../../luban/config/schema.py)、[paths.py](../../luban/config/paths.py)、[loader.py](../../luban/config/loader.py)、[logging.py](../../luban/config/logging.py)、[input_expander.py](../../luban/runtime/input_expander.py)、[cli/input_expander.py](../../luban/cli/input_expander.py)

写一个能跑的 Agent 原型只需要一个 `main.py`；但当项目长出 CLI、Web、MCP、记忆、技能和评测脚本后，最先崩塌的往往不是算法，而是**模块循环导入、配置字段失控、以及 API Key 意外泄露进配置文件或日志**。本章剖析 Luban 的底座设计。

---

## 1. 为什么这样设计（原理与权衡）

### 1.1 严格 6 层单向依赖 + 扁平包布局

Luban 放弃了传统的 `src/<pkg>/` 双层嵌套，采用根目录下直接放 `luban/` 的扁平布局（支持直接 `python -m luban` 与零配置开发调试），并在包内强制执行 **6 层单向依赖**：

- **为什么禁止同层互相导入？**  
  最典型的反面教材是 `web/` 去导入 `cli/` 的辅助函数（例如 `@file` 引用展开），而 `cli/app.py` 本身又需要导入 `web/server.py` 来启动 `luban web` 子命令。一旦 `web/` 反向依赖 `cli/`，就会形成 `cli → web → cli` 循环导入风险，且只要改终端模块就会意外牵连 Web 服务。
- **权衡**：把两个入口共同需要的能力（如 `input_expander.py`）下沉到 `runtime/`，并在原路径保留轻量兼容重导出，既守住单向依赖，又不破坏旧测试和外部导入。

### 1.2 行为配置与密钥的物理隔离

很多 Agent 工具把 `api_key` 直接塞进 `config.yaml`，带来两个致命隐患：用户分享配置或提交 dotfiles 时极易泄露密钥；Web 设置页或命令行 `config show` 稍不留神就会把明文打印出来。

Luban 将持久化数据严格拆分为两份文件（统一位于 `~/.luban/`，可通过 `LUBAN_HOME` 覆盖）：

- **`config.yaml`（行为配置）**：存模型名、温度、记忆预算、循环阈值、MCP 服务清单等非敏感字段；涉及密钥的地方**只存环境变量名**（如 `model.api_key_env`、`gateway.bearer_token_env`），拒绝直接写入原始密钥；
- **`.env`（密钥保险箱）**：仅存 `KEY=VALUE`，每次写入都采用**临时文件 + `0600` 权限 + `fsync` + `os.replace` 原子替换**，避免并发读写产生半截文件或暴露给同机其他用户。

### 1.3 日志与异常的全链路脱敏

即便 `.env` 做了权限隔离，HTTP 客户端报错、Traceback 栈帧或模型返回异常中仍可能夹带 `sk-...`、`Bearer ...` 或自定义密钥值。因此脱敏不能靠业务代码到处手动打补丁，必须下沉到 `config/logging.py` 的统一 Formatter 与 `redact_secrets()` 工具函数中。

---

## 2. 架构依赖与配置加载流图

下面的 `flowchart` 展示了 Luban 的 6 层单向依赖、`input_expander.py` 下沉消除 `cli` ↔ `web` 循环依赖的治理结果，以及配置与密钥两条独立加载通道：

```mermaid
flowchart TD
    subgraph Entries["L6 入口层 (互不反向依赖)"]
        CLI["luban/cli/ (app.py, repl.py)"]
        WEB["luban/web/ (server.py, web_ui.py)"]
    end

    subgraph Runtime["L5 运行时层 (共享编排与输入展开)"]
        EXP["luban/runtime/input_expander.py"]
        SESS["luban/runtime/session.py"]
    end

    subgraph ConfigLayer["L1 基础层 (luban/config/)"]
        PATHS["paths.py (HermesPaths / LUBAN_HOME)"]
        SCHEMA["schema.py (HermesConfig Pydantic v2)"]
        YAML["~/.luban/config.yaml (行为配置)"]
        ENV["~/.luban/.env (0600 密钥文件)"]
        LOG["logging.py (SecretRedactingFormatter)"]
    end

    CLI --> SESS
    WEB --> SESS
    CLI --> EXP
    WEB --> EXP
    SESS --> SCHEMA
    PATHS --> YAML
    PATHS --> ENV
    YAML --> SCHEMA
    ENV --> LOG
```

---

## 3. 核心源码精读

### 3.1 `HermesConfig`：组合式 Pydantic v2 配置模型

[luban/config/schema.py](../../luban/config/schema.py#L83-L103) 将整个 Agent 的行为参数拆成 9 个高内聚子模型（`ModelConfig`、`ContextConfig`、`MemoryConfig`、`SkillsConfig`、`SecurityConfig`、`ToolsetsConfig`、`GatewayConfig`、`MCPServerConfig`、`LoopConfig`），再由顶层 `HermesConfig` 聚合：

```python
# luban/config/schema.py (L83-L103)
class LoopConfig(BaseModel):
    """Execution bounds and tool failure circuit-breaker thresholds."""

    max_iterations: int = 30
    max_turn_seconds: int = 300
    max_consecutive_tool_failures: int = 3


class HermesConfig(BaseModel):
    """Top-level behavioral configuration persisted in `config.yaml`."""

    model: ModelConfig = Field(default_factory=ModelConfig)
    context: ContextConfig = Field(default_factory=ContextConfig)
    memory: MemoryConfig = Field(default_factory=MemoryConfig)
    skills: SkillsConfig = Field(default_factory=SkillsConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    toolsets: ToolsetsConfig = Field(default_factory=ToolsetsConfig)
    gateway: GatewayConfig = Field(default_factory=GatewayConfig)
    mcp_servers: dict[str, MCPServerConfig] = Field(default_factory=dict)
    loop: LoopConfig = Field(default_factory=LoopConfig)
    shell_timeout: int = 120
```

所有字段都有安全默认值：即使 `~/.luban/config.yaml` 不存在，`load_config(paths)` 也能零报错返回一套开箱即用的 `HermesConfig()`；同时借助 Pydantic 字段约束（如 `MemoryConfig.learning_nudge_interval_turns: int = Field(default=3, ge=1)`），非法配置会在加载期立刻暴露，而不会拖到运行时炸掉。

### 3.2 `HermesPaths`：单一路径真相源

[luban/config/paths.py](../../luban/config/paths.py#L14-L51) 用冻结的 `@dataclass(frozen=True, slots=True)` 集中声明所有目录与文件路径（`config_file`、`env_file`、`memory_file`、`user_file`、`skills_dir`、`checkpoints_db`、`archive_db`、`logs_dir` 等），并通过 `resolve_paths(base_dir)` 按 `显式参数 > LUBAN_HOME > ~/.luban` 的优先级解析根目录。这使得离线测试只需传入 pytest 的 `tmp_path` 就能 100% 隔离真实用户目录。

### 3.3 密钥拦截、`0600` 原子写与 `redact_secrets`

[luban/config/loader.py](../../luban/config/loader.py#L31-L42) 在 `set_config_value()` 写入点径直拦截任何包含 `api_key`、`secret`、`token`、`password` 且不以 `_env` 结尾的配置键：

```python
# luban/config/loader.py (L31-L42)
def _validate_non_secret_key(dotted_key: str) -> list[str]:
    parts = dotted_key.split(".")
    if not dotted_key or any(not part for part in parts):
        raise ValueError(f"Invalid config key: {dotted_key!r}")
    for part in parts:
        lower = part.lower()
        if not lower.endswith("_env") and any(tok in lower for tok in _SECRET_KEY_TOKENS):
            raise ValueError(
                f"Refusing to store secret in config.yaml for key {dotted_key!r}; "
                "use .env for secrets instead."
            )
    return parts
```

而当确实需要保存密钥时，`set_env_secret()`（[luban/config/loader.py](../../luban/config/loader.py#L98-L149)）会先校验环境变量名正则与无换行符，再在同目录创建临时文件、`os.chmod(tmp_path, 0o600)`、`fsync` 后执行 `os.replace(tmp_path, paths.env_file)`，并同步更新当前进程 `os.environ`。

与此同时，`redact_secrets()`（[L207-L214](../../luban/config/loader.py#L207-L214)）结合“显式 `.env` 密钥字面量（按长度降序优先匹配，防止短串破坏长串）”与“常见供应商前缀正则（`sk-ant-`、`sk-`、`ghp_`、`xox*`、`AIza`、`Bearer`）”双重脱敏。

### 3.4 `SecretRedactingFormatter`：日志与异常栈全覆盖

[luban/config/logging.py](../../luban/config/logging.py#L31-L55) 不仅脱敏普通日志消息，还重写了 `formatException()`、`formatStack()` 和 `format()`，确保哪怕异常堆栈里打印了带 API Key 的请求头，落盘到 `agent.log` / `errors.log` 时也只剩 `[REDACTED]`：

```python
# luban/config/logging.py (L44-L55)
def formatException(self, ei: Any) -> str:
    """Redact secrets from formatted exception tracebacks before caching on the record."""
    return redact_secrets(super().formatException(ei), self.extra_secrets)

def formatStack(self, stack_info: str) -> str:
    """Redact secrets from stack traces."""
    return redact_secrets(super().formatStack(stack_info), self.extra_secrets)

def format(self, record: logging.LogRecord) -> str:
    """Redact secrets from the full rendered log record."""
    return redact_secrets(super().format(record), self.extra_secrets)
```

### 3.5 真实架构治理案例：`input_expander.py` 下沉

早期 `@file/@dir` 引用展开函数写在 `luban/cli/input_expander.py`。当 Web 工作台也需要在 `_build_chat_prompt()` 中展开工作区文件引用时，如果让 `luban/web/server.py` 直接导入 `luban.cli.input_expander`，就会破坏分层方向。

Luban 的治理方式非常干净：
1. 将完整实现整体下沉到 [luban/runtime/input_expander.py](../../luban/runtime/input_expander.py)（含路径穿越防护 `candidate.relative_to(root)` 与字节预算裁剪）；
2. [luban/web/server.py](../../luban/web/server.py#L31) 直接从 `luban.runtime.input_expander` 导入；
3. [luban/cli/input_expander.py](../../luban/cli/input_expander.py#L1-L15) 保留 15 行兼容重导出，避免破坏已有调用方。

---

## 4. 动手小实验 & 迁移到新 Agent 要点

### 动手小实验（3 分钟）

1. **运行配置与脱敏单元测试**：验证 Pydantic 校验、原子写入、`0600` 权限与日志异常栈脱敏全部通过：

```bash
.venv/bin/pytest -q tests/unit/test_config.py
```

2. **亲手触发密钥写入拦截**：在临时 `LUBAN_HOME` 下尝试把密钥写进 `config.yaml`，观察 `_validate_non_secret_key` 如何拒绝：

```bash
LUBAN_HOME=/tmp/luban-exp .venv/bin/python -c \
  "from luban.config import resolve_paths, set_config_value; set_config_value(resolve_paths(), 'model.api_key', 'sk-demo-123456789012')"
```

预期会直接抛出 `ValueError: Refusing to store secret in config.yaml ...`，而改用 `model.api_key_env`（以 `_env` 结尾）则允许写入。

### 迁移到新 Agent 时的 4 条复用准则

1. **用 `Paths` 对象收口全部磁盘路径**：严禁在业务代码里硬编码 `~/.myagent/...`，让测试和容器部署可以仅靠一个环境变量切换完整沙箱目录。
2. **所有行为参数进 Pydantic 模型，所有密钥进 `0600` `.env`**：配置模型里只保存 `*_env` 指针名，从源头杜绝密钥进入 YAML 或前端状态树。
3. **写配置文件必须 `tmp + fsync + os.replace`**：Agent 常常在运行时被 `Ctrl+C` 中断，原子替换能保证配置文件永远不会损坏成空文件。
4. **共享代码只向下沉，绝不同层互引**：一旦发现两个入口（CLI / Web / Bot）需要同一段逻辑，立刻下沉到 `runtime/` 或 `domain/` 层。

> 下一章：**[03 · Agent 装配、CompositeBackend 与中间件插槽](./03-agent-assembly-and-middleware.md)**，拆解 `build_hermes_agent` 如何组装 DeepAgents 状态图。
