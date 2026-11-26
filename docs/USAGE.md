# DeepAgents-Hermes (`dhermes`) 使用指南

像 `claude` 一样**开箱即用**：已安装全局命令 `dhermes`（位于 `~/.local/bin/dhermes`，自动隔离路径与代理，**无需手动激活虚拟环境、无需 `python -m`、无需 `config init`**）。

---

## 1. 最简三命令（日常 99% 场景）

```bash
# 1. 直接启动交互式终端 CLI（默认以当前目录为工作区，首次运行自动初始化配置目录）
dhermes

# 2. 一键启动 Web 工作台（默认监听 0.0.0.0:8765，浏览器打开 http://127.0.0.1:8765/）
dhermes web

# 3. 执行单次任务并输出结果
dhermes run "总结当前仓库目录结构"
```

### 首次配置模型（推荐在网页里点两下）
运行 `dhermes web` 打开 `http://127.0.0.1:8765/`：
1. 点顶部 **`⚙ 模型`** 打开 **Cherry Studio 风格双栏模型管理**；
2. 左侧选服务商（小米 MiMo、OpenAI、Anthropic、DeepSeek、Google Gemini、Ollama，或 **「＋ 添加自定义服务商」**）；
3. 右侧粘贴 **API Key**（自动以 `0600` 权限写入 `~/.deepagents-hermes/.env`，绝不写入 `config.yaml`、绝不回显明文），点 **「🔍 检测并拉取模型」**；
4. 点模型旁的 **「启用」** 立即热切换生效，CLI 与 Web 共享同一套配置。

---

## 2. Web 工作台速查（`dhermes web`）

支持自定义端口或工作区：
```bash
dhermes web --port 9000 --workspace /path/to/your/project
```

> **局域网/公网鉴权（可选）**：在 `~/.deepagents-hermes/.env` 中写入 `DEEPAGENTS_HERMES_GATEWAY_TOKEN=你的口令`，重启后所有 `/v1/*` 接口强制校验 Bearer Token；在网页右上角点 **`🔑 Token`** 填入即可。

| 区域 | 核心功能 |
| --- | --- |
| **顶部栏** | 左右面板折叠、连接状态、**`⚙ 模型`**（Cherry Studio 风格双栏管理）、`🔑 Token`、明暗双主题切换 |
| **左侧会话栏** | 「＋ 新建对话」、切换多个 Web 会话、筛选、点击预览 SQLite 历史归档会话 |
| **中间对话区** | SSE 流式输出、Markdown/表格/代码高亮与一键复制、可折叠工具调用时间线、输入 `/` 呼出命令与技能补全、一键停止 |
| **右侧 5 面板** | **记忆**（`MEMORY.md`/`USER.md` 预算进度条 + 在线增删改）、**技能**（新建/编辑/删除 `SKILL.md` + 一键填入 `/<skill>`）、**检索**（SQLite FTS5 全文检索）、**定时**（创建/启停/删除 Cron）、**系统**（模型快捷切换下拉 + Token/Cache 统计） |

---

## 3. 交互式 CLI（`dhermes`）与斜杠命令

直接运行 `dhermes` 即可进入当前目录的交互式对话（常用参数：`-c`/`--continue` 续接最近会话、`-r`/`--resume <thread_id>` 恢复指定会话、`-w /path` 指定工作区、`-m openai:gpt-4o` 临时指定模型、`--yolo` 自动放行危险命令；退出时也会自动打印一键恢复命令）。

- **高危命令审批（HITL）**：默认对 `rm -rf`、`curl | sh` 等高危命令挂起审批：`y` 本次允许 / `s` 本会话记住 / `a` 永久白名单 / `n` 拒绝 / `e` 修改参数；生成中按 `Ctrl+C` 可随时中断当前轮次。
- **斜杠命令（CLI 与 Web 通用）**：

| 命令 | 作用 |
| --- | --- |
| `/new` | 归档当前段并开启全新上下文线程（让新写入的记忆/技能进入 System Prompt） |
| `/resume [序号\|id\|last]` | 交互式上下键选择并切入历史会话（自动预览最近对话上下文），也支持直接 `/resume last` 或 `/resume <id>` |
| `/compress` | 压缩当前对话历史并切分归档谱系 |
| `/usage` | 查看当前会话与历史累计 Token / Cache 命中 / 工具调用统计 |
| `/undo` / `/retry` | 基于 Checkpointer 时间旅行撤销上一轮 / 重发刚才被撤销的问题 |
| `/skills` / `/<技能名>` | 列出全部技能 / 在当前会话立即可用指定技能（不破坏 Prompt Cache） |
| `/model <spec>` | 仅 CLI 可用：会话内热切换模型 |
| `/personality <名称>` | 仅 CLI 可用：切换助手人格（`/new` 后生效） |
| `/stop` / `/help` | 取消执行中的轮次 / 显示命令帮助 |

---

## 4. 进阶管理命令

```bash
# 查看配置 / 修改配置（自动拦截明文密钥写入 config.yaml）
dhermes config show
dhermes config set toolsets.subagents_enabled false   # 纯编码场景关闭子 Agent 提速

# 工具、技能、FTS5 历史会话检索
dhermes tools list
dhermes skills list
dhermes skills install obra/superpowers        # 从 GitHub 仓库一键导入技能包（支持 owner/repo、Git URL、本地目录）
dhermes skills packs                           # 查看已安装的技能包
dhermes skills remove superpowers              # 按包名一键整包卸载（也支持按单个技能名删除）
dhermes sessions list
dhermes sessions search "pytest"

# 多 Profile 隔离（工作 / 个人 / 实验互不污染）
dhermes profile create work --clone default
dhermes --profile work

# Cron 定时任务
dhermes cron add --name daily --schedule "0 9 * * *" --prompt "总结近 24 小时 git 提交"
dhermes cron list
dhermes cron tick
```

### 接入外部 MCP 工具
在 `~/.deepagents-hermes/config.yaml` 中添加 `mcp_servers`，并在 `toolsets.enabled` 中加入 `"mcp"`：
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

---

## 5. Gateway HTTP / SSE / Webhook API

启动 `dhermes web` 后可直接通过 HTTP 调用（完整 Swagger 文档见 `http://127.0.0.1:8765/docs`）：

```bash
curl http://127.0.0.1:8765/health

curl -X POST http://127.0.0.1:8765/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"chat_id": "demo-1", "text": "你好", "stream": false}'

curl -X POST http://127.0.0.1:8765/v1/webhook/github \
  -H "Content-Type: application/json" \
  -d '{"event": "push", "text": "检查最新变更摘要"}'
```

---

## 6. 开发者自测与常见说明

- **为什么新增记忆后当前对话未立刻写入 System Prompt？**
  为了保证 Prompt Cache 高命中率（~90%），单会话期间 System Prompt 字节级冻结；执行 `/new` 后即刻生效，新技能也可在当前会话直接用 `/<技能名>` 触发。
- **离线运行完整单测与规范检查**（仓库根目录）：
  ```bash
  source .venv/bin/activate
  pytest -q -W error
  ruff check src tests
  ```
