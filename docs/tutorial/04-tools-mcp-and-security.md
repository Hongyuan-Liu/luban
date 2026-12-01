# 04 · 窄腰工具体系、MCP 热加载与安全防线

> 对应源码：[registry.py](../../luban/tools/registry.py)、[mcp_loader.py](../../luban/tools/mcp_loader.py)、[web_tools.py](../../luban/tools/web_tools.py)、[command_detector.py](../../luban/security/command_detector.py)、[approval.py](../../luban/security/approval.py)、[threat_scanner.py](../../luban/security/threat_scanner.py)、[command_deny.py](../../luban/middleware/command_deny.py)、[web_ui.py](../../luban/web/web_ui.py)

Agent 一旦拥有联网抓取、外部 MCP 调用和本地 Shell 执行能力，工程挑战就从「能不能调通」变成「如何控制工具面膨胀、如何安全接入外部扩展、以及如何阻止危险操作」。本章拆解 Luban 的工具注册表、MCP 热加载与纵深安全防线。

---

## 1. 为什么这样设计（原理与权衡）

### 1.1 窄腰工具哲学（Narrow-Waist）与 `ToolsetRegistry`

给模型塞入几十个细粒度工具会同时带来三个代价：工具 Schema 挤占大量上下文 Token、模型选错工具的概率上升、工具列表频繁变动破坏 Prompt Cache。

Luban 采用**窄腰（Narrow-Waist）设计**：
- 文件读写与 Shell 执行交给 DeepAgents 内置工具，不重复造轮子；
- 领域工具收口在 `ToolsetRegistry` 的 3 个具体工具集（`learning`、`web`、`mcp`，外加展开别名 `full`），默认只暴露 `memory`、`skill_manage`、`session_search`、`web_fetch` 4 个高内聚工具；
- 每个 `ToolSpec` 支持声明 `check_fn(config) -> bool` 门控（例如 `memory` 工具绑定 `lambda cfg: cfg.memory.enabled`），配置关闭时直接不注册，避免模型看到一个「调了必报错」的僵尸工具。

### 1.2 MCP 统一适配与 Web 运行时热加载

外部能力通过 MCP（Model Context Protocol）接入，而非硬编码进核心仓库：
- `build_mcp_connections()` 统一把 `MCPServerConfig` 校验并转换为 `MultiServerMCPClient` 连接字典，支持 `stdio`（强制 `command`）以及 `streamable_http` / `sse`（强制 `url`）；
- **为什么支持 Web 热加载？** 传统 CLI 修改 `config.yaml` 后需重启进程；在 Web 工作台中，[web_ui.py](../../luban/web/web_ui.py#L516-L584) 提供 `GET/PUT/DELETE /v1/mcp/{name}` 与 `POST /v1/mcp/{name}/test`。保存配置时先落盘 `config.yaml`（若存在启用服务则自动补入 `"mcp"` 工具集），再以 15 秒超时连接拉取工具并调用 `runtime.update_config(new_cfg, extra_tools=loaded_tools)` 重建图；即便目标 MCP 暂时离线，也保留配置并返回 `warning`，不丢失用户编辑。

### 1.3 `web_fetch` 的逐跳 SSRF 防护

只校验 `url.startswith(("http://", "https://"))` 远远不够：攻击者或恶意网页可通过 `localhost`、`127.0.0.1`、IPv6 映射地址（`::ffff:127.0.0.1`）、CGNAT（`100.64.0.0/10`）、指向内网的 DNS A 记录，甚至**公网 URL 返回 302 重定向到 `169.254.169.254`** 来打穿内网。

因此 `create_web_fetch_tool()` 显式关闭 `httpx` 自动重定向（`follow_redirects=False`），在**每一跳重定向前**都调用 `validate_public_http_url()` 做协议、主机名、字面量 IP 及 `socket.getaddrinfo()` 全结果集校验，并限制最多 5 跳与返回字符数（`1..100000`）。

### 1.4 双通道 Shell 安全防线 + `ThreatScanner`

Shell 执行面临的核心矛盾是：**CLI 有真人盯屏可做交互审批，而 Web/后台任务不能无限期挂起等待确认**。Luban 用同一套检测内核分流出两条执行通道：

1. **命令规范化 + 7 大类危险检测**：`DangerousCommandDetector` 先经 `normalize_command()` 做 Unicode NFKC 规范化、剔除零宽/双向控制字符与反斜杠续行符，再匹配递归删除、远程管道执行、磁盘破坏、危险权限、破坏性 Git、凭证读取、系统控制等规则；
2. **三层策略与防通配符注入**：`ApprovalPolicy` 依次检查 `yolo_mode`/`auto_allow`、永久白名单、会话白名单与危险检测。注意 `_ENV_YOLO_FROZEN` 在模块导入期即冻结环境变量，防止运行时改 `os.environ` 提权；`_matches_patterns()` 则比对命令与通配符中的 Shell 控制符（`&&`、`||`、`;`、`|`、`$()` 等），防止 `git status*` 白名单被 `git status && rm -rf /` 绕过；
3. **双通道分流**：
   - `approval_mode="prompt"`（CLI 默认）：`to_interrupt_on()` 返回 `execute` 的 `InterruptOnConfig`，由 LangChain `HumanInTheLoopMiddleware` 暂停图执行，等待人工 `approve` / `edit` / `reject`；
   - `approval_mode="deny_dangerous"`（Web 默认）：不触发中断，改由 `CommandDenyMiddleware` 在 `wrap_tool_call` 中直接返回 `status="error"` 的拒绝 `ToolMessage`；
4. **内容侧 `ThreatScanner`**：区分 `context`（5 条 Prompt Injection 规则，其中 `hidden_unicode` 直接扫原始文本）与 `strict`（追加 5 条 API Key/私钥、SSH/Cron 持久化、远程管道与数据外泄规则），分别护航上下文加载与记忆/技能写入。

---

## 2. 工具装配与安全拦截流程图

```mermaid
flowchart TD
    CFG["HermesConfig (toolsets + mcp_servers + security)"] --> REG["ToolsetRegistry.build_tools (check_fn 门控)"]
    CFG --> MCP["MCPLoader / Web /v1/mcp 热重载 (15s 超时)"]
    REG --> TOOLS["Active BaseTool 列表"]
    MCP --> TOOLS

    TOOLS --> WF["web_fetch 工具"]
    WF --> SSRF{"逐跳 validate_public_http_url (DNS + IP + <=5 跳)"}
    SSRF -->|内网/保留段/非法协议| WF_BLK["返回 JSON error 拒绝请求"]
    SSRF -->|公网 IP| WF_OK["httpx.get (follow_redirects=False) + 截断返回"]

    TOOLS --> EXEC["execute 工具调用"]
    EXEC --> DET["DangerousCommandDetector (NFKC + 去零宽 + 7 大类规则)"]
    DET --> POL{"ApprovalPolicy.is_allowed (白名单 + Shell 控制符校验)"}
    POL -->|放行| RUN["LocalShellBackend 执行命令"]
    POL -->|危险命令| MODE{"approval_mode 分流"}
    MODE -->|prompt - CLI 交互| HITL["InterruptOnConfig 暂停图执行 (approve / edit / reject)"]
    MODE -->|deny_dangerous - Web 非交互| DENY["CommandDenyMiddleware 返回 ToolMessage (status=error)"]
```

---

## 3. 核心源码精读

### 3.1 `ToolsetRegistry.build_tools`：工具集展开与 `check_fn` 门控

见 [registry.py](../../luban/tools/registry.py#L79-L111)：

```python
    def build_tools(
        self,
        ctx: ToolContext,
        *,
        enabled_toolsets: Sequence[str] | None = None,
        extra_tools: Sequence[BaseTool] = (),
    ) -> list[BaseTool]:
        requested = (
            list(enabled_toolsets)
            if enabled_toolsets is not None
            else list(ctx.config.toolsets.enabled)
        )
        active_toolsets = self.resolve_toolset_names(requested)

        tools: list[BaseTool] = []
        seen_names: set[str] = set()
        for spec in self._specs.values():
            if spec.toolset not in active_toolsets:
                continue
            if spec.check_fn is not None and not spec.check_fn(ctx.config):
                continue
            built = spec.factory(ctx)
            if built.name not in seen_names:
                tools.append(built)
                seen_names.add(built.name)

        for extra in extra_tools:
            if extra.name not in seen_names:
                tools.append(extra)
                seen_names.add(extra.name)
        return tools
```

**解读要点**：
- 内置工具先于 `extra_tools`（MCP 工具）注册并按 `seen_names` 去重，确保外部 MCP 服务器无法通过同名工具劫持内置的 `memory`、`skill_manage` 或 `web_fetch`。

### 3.2 `MCPLoader` 与 Web `/v1/mcp` 运行时热重载

在 [mcp_loader.py](../../luban/tools/mcp_loader.py#L73-L83) 中加载工具后，Web 侧在 [web_ui.py](../../luban/web/web_ui.py#L516-L542) 完成落盘与零重启热更新：

```python
    async def _apply_mcp_servers(
        new_servers: dict[str, MCPServerConfig],
    ) -> str | None:
        cfg = runtime.config
        enabled_toolsets = list(cfg.toolsets.enabled)
        has_enabled = any(s.enabled for s in new_servers.values())
        if has_enabled and "mcp" not in enabled_toolsets and "full" not in enabled_toolsets:
            enabled_toolsets.append("mcp")
        new_toolsets = cfg.toolsets.model_copy(update={"enabled": enabled_toolsets})
        new_cfg = cfg.model_copy(update={"mcp_servers": new_servers, "toolsets": new_toolsets})

        persisted = load_config(runtime.paths).model_copy(
            update={"mcp_servers": new_servers, "toolsets": new_toolsets}
        )
        save_config(runtime.paths, persisted)

        warning: str | None = None
        loaded_tools: list[Any] = []
        if has_enabled:
            try:
                async with MCPLoader(new_servers) as loader:
                    loaded_tools = list(await asyncio.wait_for(loader.load_tools(), timeout=15.0))
            except Exception as exc:
                warning = f"配置已保存，但热加载 MCP 工具失败：{exc}"
        runtime.update_config(new_cfg, extra_tools=loaded_tools)
        return warning
```

**解读要点**：
- 即使保存了禁用状态的 MCP 配置，`_build_mcp_server_config()`（[web_ui.py](../../luban/web/web_ui.py#L316-L330)）也会先临时以 `enabled=True` 调一次 `build_mcp_connections()` 做结构校验，避免无效配置混入 `config.yaml`。

### 3.3 `web_fetch`：禁用自动重定向后的逐跳 SSRF 校验

见 [web_tools.py](../../luban/tools/web_tools.py#L107-L130)：

```python
        for _ in range(_MAX_REDIRECTS + 1):
            if (err := validate_public_http_url(current_url)) is not None:
                return json.dumps(
                    {"success": False, "url": current_url, "error": err},
                    ensure_ascii=False,
                )
            try:
                response = httpx.get(
                    current_url,
                    timeout=_DEFAULT_TIMEOUT,
                    follow_redirects=False,
                    headers={"User-Agent": "DeepAgents-Hermes/0.1"},
                )
            except httpx.HTTPError as exc:
                return json.dumps(
                    {"success": False, "url": current_url, "error": f"HTTP fetch failed: {exc}"},
                    ensure_ascii=False,
                )
            if 300 <= response.status_code < 400 and (location := response.headers.get("location")):
                current_url = urljoin(current_url, location)
                continue
```

**解读要点**：
- [validate_public_http_url](../../luban/tools/web_tools.py#L38-L90) 对每个 DNS 解析出的地址都调用 `_is_blocked_ip()`，涵盖私有段、回环、链路本地、多播、保留段、未指定地址、IPv4 映射的 IPv6 以及 CGNAT（`100.64.0.0/10`）。

### 3.4 `ApprovalPolicy` 防通配符注入与双通道分流

见 [approval.py](../../luban/security/approval.py#L76-L88) 与 [command_deny.py](../../luban/middleware/command_deny.py#L23-L50)：

```python
def _matches_patterns(command: str, normalized: str, patterns: Sequence[str]) -> bool:
    stripped = command.strip()
    stripped_ops = _SHELL_CONTROL_RE.findall(stripped)
    normalized_ops = _SHELL_CONTROL_RE.findall(normalized)
    for pattern in patterns:
        if stripped == pattern or normalized == pattern:
            return True
        if fnmatch.fnmatchcase(stripped, pattern) or fnmatch.fnmatchcase(normalized, pattern):
            # Prevent wildcards like `*` from swallowing extra shell chaining/subshell ops.
            pattern_ops = _SHELL_CONTROL_RE.findall(pattern)
            if stripped_ops == pattern_ops and normalized_ops == pattern_ops:
                return True
    return False
```

```python
    def _maybe_refuse(self, request: ToolCallRequest) -> ToolMessage | None:
        if self._policy.approval_mode != "deny_dangerous":
            return None
        if request.tool_call.get("name") != "execute":
            return None
        command = _extract_command(request.tool_call)
        session_id = _extract_session_id(request.runtime)
        if self._policy.is_allowed(command, session_id=session_id):
            return None
        matches = self._policy.is_dangerous(command)
        reasons = "; ".join(f"[{m.category}:{m.pattern_key}] {m.reason}" for m in matches)
        return ToolMessage(
            content=f"Command execution denied by policy (deny_dangerous): {payload}",
            name="execute",
            tool_call_id=str(request.tool_call.get("id") or ""),
            status="error",
        )
```

**解读要点**：
- 在 `deny_dangerous` 模式下返回带 `tool_call_id` 的 `ToolMessage(status="error")` 而非直接抛异常，模型能收到明确的拒绝原因并改走安全替代方案，同时保证消息历史中的 `tool_calls` 成对闭合。

---

## 4. 动手小实验 & 迁移到新 Agent 要点

### 5 分钟动手实验

1. **运行工具与安全完整单测**，覆盖 `ToolsetRegistry`、`MCPLoader`、SSRF、危险命令检测、HITL 与 `ThreatScanner`：
   ```bash
   pytest tests/unit/test_tools.py tests/unit/test_security.py -v
   ```
2. **亲自验证零宽字符混淆检测与通配符防注入**：
   ```bash
   uv run python -c "from luban.config import SecurityConfig; from luban.security import ApprovalPolicy, DangerousCommandDetector; d = DangerousCommandDetector(); print('obfuscated:', d.detect('r\u200bm -rf /tmp/x')); p = ApprovalPolicy(SecurityConfig(allowed_command_patterns=['git status*'])); print('chain allowed:', p.is_allowed('git status && rm -rf /'))"
   ```
   预期结果：`r\u200bm -rf /tmp/x` 仍被识别为 `recursive_delete:rm_rf`，而 `git status && rm -rf /` 即使匹配 `git status*` 也会因多出 `&&` 控制符而被拦截（`False`）。

### 迁移到新 Agent 的复用准则

1. **工具少而精，动态门控**：用 `ToolsetRegistry + check_fn` 管理领域工具，内置工具永远优先于外部 MCP 去重注册。
2. **外部扩展必须可热重载、可降级**：MCP 故障不应拖垮主进程，超时控制 + 配置先落盘 + 告警提示是最小生产标准。
3. **联网工具必做逐跳 SSRF 校验**：只要 Agent 能请求任意 URL，就必须禁用自动重定向并对每一跳的 DNS 解析结果逐一过滤内网段。
4. **交互式与非交互式安全策略分流**：同一套危险检测内核，在终端对接 HITL 暂停审批，在 Web/无人值守场景改为 `ToolMessage(status="error")` 软拒绝。

---

> 上一章：**[03 · Agent 装配、CompositeBackend 与中间件插槽](./03-agent-assembly-and-middleware.md)**  
> 下一章：**[05 · 记忆系统、渐进式技能、学习反思与 FTS5 归档](./05-memory-skills-and-archive.md)**，解析 Prompt Cache 守恒如何统领记忆与技能系统。
