# DeepAgents-Hermes 使用指南

本指南面向日常使用者与开发者，覆盖 **Web 工作台**、**命令行 REPL / 单次任务**、**模型与密钥配置**、**记忆 / 技能 / 检索 / Cron / MCP** 以及 **常见排查**，所有命令均可直接复制运行。

> **环境激活（推荐先执行一次）**：本仓库自带 `.venv`（Python 3.13），在仓库根目录直接激活即可：
> ```bash
> source .venv/bin/activate
>
> # 若终端默认导出了 ALL_PROXY=socks5://...（而 .venv 未装 socksio），取消即可
> unset ALL_PROXY all_proxy
>
> # 可选：设置简写别名（附带 PYTHONSAFEPATH=1 避免工作区同名包冲突）
> alias dhermes='PYTHONSAFEPATH=1 python -m deepagents_hermes'
> ```
> 激活后，下文所有 `.venv/bin/python -m deepagents_hermes` 命令均可直接简写为 `python -m deepagents_hermes` 或 `dhermes`。

---

## 1. 三分钟快速上手

### 方式 A：直接启动 Web 工作台，在网页里配模型（最推荐）

```bash
# 1. 初始化默认配置目录 ~/.deepagents-hermes/
.venv/bin/python -m deepagents_hermes config init

# 2. 启动网关与 Web 工作台（0.0.0.0 支持局域网访问；仅本机访问可改为 127.0.0.1）
ALL_PROXY= all_proxy= .venv/bin/python -m deepagents_hermes gateway start --host 0.0.0.0 --port 8765 --workspace .
```

打开浏览器访问 `http://127.0.0.1:8765/`（局域网用 `http://<本机IP>:8765/`）：
1. 点击顶部栏的 **`⚙ 模型`**（或模型徽章）打开 **Cherry Studio 风格模型配置弹窗**；
2. 左侧选择服务商（小米 MiMo、OpenAI、Anthropic、DeepSeek、Google Gemini、本地 Ollama，或点击 **「＋ 添加自定义服务商」**）；
3. 右侧粘贴 **API 密钥**（自动以 `0600` 权限写入 `~/.deepagents-hermes/.env`，绝不写入 `config.yaml`、绝不回显明文），点击 **「🔍 检测并拉取模型」** 自动拉取可用模型；
4. 点击模型旁的 **「启用」** 即可热切换生效，立即开始对话。

### 方式 B：纯命令行初始化与配置

```bash
# 1. 初始化默认目录与 config.yaml
.venv/bin/python -m deepagents_hermes config init

# 2. 将密钥写入 ~/.deepagents-hermes/.env（权限设为 600）
cat >> ~/.deepagents-hermes/.env <<'EOF'
OPENAI_API_KEY=sk-your-key-here
EOF
chmod 600 ~/.deepagents-hermes/.env

# 3. 设置主模型（支持 openai: / anthropic: / google_genai: 及自定义 OpenAI 兼容端点）
.venv/bin/python -m deepagents_hermes config set model.primary "openai:gpt-4o"
# 如使用自定义 OpenAI 兼容端点（示例：小米 MiMo / DeepSeek / Ollama）：
# .venv/bin/python -m deepagents_hermes config set model.base_url "https://token-plan-cn.xiaomimimo.com/v1"
# .venv/bin/python -m deepagents_hermes config set model.api_key_env "MIMO_API_KEY"

# 4. 查看当前生效配置（密钥不会出现在输出中）
.venv/bin/python -m deepagents_hermes config show
```

---

## 2. Web 工作台使用说明

启动命令：
```bash
ALL_PROXY= all_proxy= .venv/bin/python -m deepagents_hermes gateway start \
  --host 0.0.0.0 --port 8765 --workspace /path/to/your/project
```

> **开启访问鉴权（推荐局域网/公网场景）**：在 `~/.deepagents-hermes/.env` 中设置 `DEEPAGENTS_HERMES_GATEWAY_TOKEN=你的随机口令`，重启后所有 `/v1/*` 接口将强制校验 Bearer Token；在网页右上角点击 **`🔑 Token`** 填入即可。

### 界面三栏功能速查

| 区域 | 核心功能 |
| --- | --- |
| **顶部状态栏** | 左侧/右侧面板折叠、连接状态、**`⚙ 模型`**（Cherry Studio 风格双栏服务商与模型管理）、`🔑 Token` 配置、明暗双主题切换、全量刷新 |
| **左侧会话栏** | 「＋ 新建对话」、切换多个独立 Web 会话、按关键词筛选、点击直接回看 SQLite 中的历史归档会话（含 CLI/Cron 来源） |
| **中间对话区** | SSE 流式输出、Markdown/表格/代码语法高亮与一键复制、可折叠工具调用时间线（实时展示参数与输出）、输入 `/` 自动弹出斜杠命令与技能补全、一键 **停止**（`/stop`） |
| **右侧工作台（5 个标签页）** | **记忆**：`MEMORY.md` / `USER.md` 字符预算进度条 + 条目在线新增/编辑/删除<br>**技能**：筛选内置/用户技能、一键填入 `/<skill>`、弹窗新建/编辑 `SKILL.md`、删除用户技能<br>**检索**：SQLite FTS5 跨会话全文检索 + 弹窗渲染完整历史对话<br>**定时**：可视化新建 Cron 任务（带常用周期预设）、一键暂停/启用、删除<br>**系统**：按服务商分组的**模型快捷切换下拉框**、累计 Token/缓存命中/工具调用统计卡片、Toolsets 与安全策略总览 |

---

## 3. 命令行交互（REPL）与单次执行

### 3.1 交互式终端对话（`chat`）

```bash
ALL_PROXY= all_proxy= PYTHONSAFEPATH=1 \
  .venv/bin/python -m deepagents_hermes chat --workspace /path/to/your/project
```

- 默认启用 `approval_mode: prompt`：当 Agent 尝试执行高危 Shell 命令（如 `rm -rf`、`curl | sh`、提权等）时，会通过 LangGraph 原生 HITL 挂起并提示审批：
  - `y`：仅允许本次执行
  - `s`：本次会话内记住该模式
  - `a`：永久加入白名单
  - `n`：拒绝本次执行
  - `e`：修改命令参数后执行
- 生成过程中按 `Ctrl+C` 可立即中断当前轮次而不退出 REPL。

### 3.2 单次无交互执行（`run`，适合脚本与自动化）

```bash
ALL_PROXY= all_proxy= PYTHONSAFEPATH=1 \
  .venv/bin/python -m deepagents_hermes run "总结当前仓库架构并检查是否有未处理 TODO" --workspace .
```

### 3.3 斜杠命令速查（REPL 与 Web 工作台通用）

| 命令 | 作用 |
| --- | --- |
| `/new` | 归档当前上下文段并开启全新会话线程（使新写入的记忆、技能或人格进入冻结 System Prompt） |
| `/compress` | 强制压缩当前对话历史并切分归档谱系，释放上下文窗口 |
| `/usage` | 查看当前会话与历史归档累计的 Input / Output / Cache Read Tokens 与工具调用次数 |
| `/undo` | 基于 LangGraph Checkpointer 时间旅行撤销上一轮对话 |
| `/retry` | 重新发送刚才被 `/undo` 撤销的问题 |
| `/skills` | 列出所有可用的内置技能与用户技能 |
| `/<技能名> [附带说明]` | 在当前会话直接激活指定技能（即使该技能是本会话刚创建的，也能在不破坏 Prompt Cache 的前提下立即生效） |
| `/model <provider:model>` | 仅 CLI REPL 可用：在当前会话热切换模型（共享 Gateway 会话已禁用以防串扰） |
| `/personality <名称>` | 仅 CLI REPL 可用：切换助手人格（`/new` 后生效） |
| `/stop` | 取消当前正在执行的轮次 |
| `/help` | 显示全部可用命令的中文说明 |

---

## 4. 核心功能专项用法

### 4.1 长期策展记忆（`MEMORY.md` / `USER.md`）
- **对话自动沉淀**：直接在对话中告诉 Agent「记住我偏好用 pytest 和 ruff」或让它总结项目约定，它会调用 `memory` 工具写入 `~/.deepagents-hermes/memories/USER.md` 或 `MEMORY.md`（条目标记为 `§`，受字符预算、文件锁、外部漂移 `.bak` 备份与防注入扫描保护）。
- **网页端直接编辑**：在 Web 工作台右侧 **「记忆」** 标签页可直接新增、修改、删除条目。
- **缓存守恒说明**：为了保持 Prompt Cache 稳定命中，当前会话中新增的记忆会在下一新会话（执行 `/new` 后）注入 System Prompt。

### 4.2 自演化技能（Skills）
```bash
# 查看已装配的内置技能与用户技能
.venv/bin/python -m deepagents_hermes skills list
```
- 对话中可以让 Agent 把一套可复用流程沉淀为技能（调用 `skill_manage` 写入 `~/.deepagents-hermes/skills/<name>/SKILL.md`），也可在 Web 工作台 **「技能」** 页直接弹窗新建/编辑。
- 创建后无需重启，直接输入 `/<name> 你的任务` 即可在当前会话调用。

### 4.3 跨会话 FTS5 全文检索（零 LLM 成本）
```bash
# 浏览最近归档会话
.venv/bin/python -m deepagents_hermes sessions list

# 使用 SQLite FTS5 全文检索历史对话
.venv/bin/python -m deepagents_hermes sessions search "pytest"
```
在对话中直接问「我之前在哪次对话里提到过某某方案」，Agent 也会自动调用 `session_search` 零成本召回历史上下文。

### 4.4 多 Profile 隔离（工作 / 个人 / 实验互不污染）
```bash
# 创建独立 Profile（可选 --clone 复制默认配置与技能）
.venv/bin/python -m deepagents_hermes profile create work --clone default

# 查看所有 Profile
.venv/bin/python -m deepagents_hermes profile list

# 使用指定 Profile 运行 CLI 或启动网关
.venv/bin/python -m deepagents_hermes --profile work chat --workspace ~/work/project
```

### 4.5 Cron 定时任务
```bash
# 添加定时任务
.venv/bin/python -m deepagents_hermes cron add \
  --name daily-digest --schedule "0 9 * * *" --prompt "总结工作区近 24 小时的 git 提交"

# 查看任务列表
.venv/bin/python -m deepagents_hermes cron list

# 手动触发一次到期检查（或在 gateway start 时自动常驻调度）
ALL_PROXY= all_proxy= .venv/bin/python -m deepagents_hermes cron tick --workspace .
```
也可直接在 Web 工作台右侧 **「定时」** 标签页可视化创建、暂停/启用或删除任务。

### 4.6 接入外部 MCP 工具
在 `~/.deepagents-hermes/config.yaml` 中声明 `mcp_servers`，并在 `toolsets.enabled` 中加入 `"mcp"`：
```yaml
toolsets:
  enabled: ["core", "learning", "automation", "mcp"]
mcp_servers:
  docs:
    transport: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/docs"]
    enabled: true
```
查看当前所有已启用工具与 Toolsets：
```bash
.venv/bin/python -m deepagents_hermes tools list
```

### 4.7 纯编码场景提速与安全模式配置
- **安全模式**（`security.approval_mode`）：
  - `prompt`：终端交互式审批（CLI 默认）
  - `deny_dangerous`：无人值守硬拦截高危命令（Gateway / Cron 强制默认）
  - `auto_allow`：全部自动放行（仅限受控沙箱）
- **关闭子 Agent 提速**（专注单仓库编码时推荐，可减少 ~400 Token System Prompt 并避免不必要的子 Agent 嵌套）：
  ```bash
  .venv/bin/python -m deepagents_hermes config set toolsets.subagents_enabled false
  ```

---

## 5. Gateway HTTP / SSE / Webhook API 速查

启动网关后，除了 Web 工作台 `GET /`，也可直接通过 HTTP 集成到其他系统（如配置了 Token 请附加 `-H "Authorization: Bearer <TOKEN>"`）：

```bash
# 健康检查
curl http://127.0.0.1:8765/health

# 非流式对话
curl -X POST http://127.0.0.1:8765/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"chat_id": "demo-1", "text": "你好，介绍一下你自己", "stream": false}'

# 流式 SSE 对话
curl -N -X POST http://127.0.0.1:8765/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"chat_id": "demo-1", "text": "用三点说明当前项目目录", "stream": true}'

# 外部只读安全 Webhook（强制使用 webhook_safe 只读工具集）
curl -X POST http://127.0.0.1:8765/v1/webhook/github \
  -H "Content-Type: application/json" \
  -d '{"event": "push", "text": "检查最新变更摘要"}'
```

更多接口文档可在网关运行时访问 `http://127.0.0.1:8765/docs`（FastAPI Swagger UI）。

---

## 6. 常见问题排查（FAQ）

1. **报错 `Using SOCKS proxy, but the 'socksio' package is not installed`**
   - 原因：宿主 Shell 导出了 `ALL_PROXY=socks5://...`，而 `.venv` 未安装 `socksio`。
   - 解决：在命令前加 `ALL_PROXY= all_proxy=`（或改用 HTTP 代理 `HTTP_PROXY`/`HTTPS_PROXY`）。
2. **在某些 Python 仓库下运行 `python -m deepagents_hermes` 报依赖导入冲突**
   - 原因：目标仓库里存在与 `.venv` 同名的旧包（如历史版本的 `requests/`），`python -m` 默认把当前目录加入 `sys.path[0]`。
   - 解决：命令前加 `PYTHONSAFEPATH=1`，或执行可编辑安装后直接使用 `dhermes`。
3. **新增记忆/技能后，为什么当前对话没立刻出现在 System Prompt？**
   - 这是刻意的 **Prompt Cache 守恒设计**：单会话期间 System Prompt 字节级冻结以保持 ~90% 缓存命中率。输入 `/new` 开启新会话即可加载最新记忆与技能索引；刚创建的技能也可在当前会话直接用 `/<技能名>` 调用。
4. **如何离线运行项目测试套件验证改动？**
   ```bash
   .venv/bin/pytest -q -W error
   .venv/bin/ruff check src tests
   ```
