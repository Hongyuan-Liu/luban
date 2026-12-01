# Luban（鲁班） (`luban`) 使用指南

像 `claude` 一样**开箱即用**：安装后直接获得全局命令 `luban`（首次运行自动初始化 `~/.luban` 配置目录，**无需手动 `config init`**）。

---

## 1. 最简三命令（日常 99% 场景）

```bash
# 1. 直接启动交互式终端 CLI（等价于 luban chat，默认以当前目录为工作区）
luban

# 2. 一键启动 Web 工作台（默认监听 127.0.0.1:8765，浏览器打开 http://127.0.0.1:8765/）
luban web

# 3. 执行单次无交互任务并输出结果（支持 -w / -m / -t / --yolo）
luban run "总结当前仓库目录结构" -w .
```

### 首次配置模型（推荐在网页里完成）
运行 `luban web` 打开 `http://127.0.0.1:8765/`：
1. 点顶部 **`⚙ 设置`** 打开统一双栏**设置中心**；
2. 左侧 **「模型服务」** 分组旁点 **`+`**，填写服务名称、选择接口协议（**OpenAI 兼容** / **Anthropic** / **Google Gemini**）、Base URL 与 API Key（自动以 `0600` 权限写入 `~/.luban/.env`，绝不写入 `config.yaml`、绝不回显明文）并点 **「创建」**；
3. 在服务详情页点 **「拉取模型」**（或手动输入模型 ID 添加）；
4. 点模型旁的 **「启用」** 立即热切换生效，CLI 与 Web 共享同一套配置。

---

## 2. Web 工作台速查（`luban web`）

### 2.1 自定义 IP、端口与初始工作区

默认仅监听本机回环地址 `127.0.0.1:8765`。可通过 `--host`、`--port`、`-w / --workspace` 覆盖：

```bash
# 指定监听 IP、端口和默认项目目录
luban web --host 0.0.0.0 --port 9000 -w /path/to/your/project
```

也可在 `~/.luban/config.yaml` 的 `gateway` 段修改默认 `host` 与 `port`（命令行参数优先级高于配置文件）。

### 2.2 局域网 / 公网访问鉴权（`LUBAN_WEB_TOKEN`）

当 `--host` 设为 `0.0.0.0` 对局域网或公网开放时，**强烈建议开启 Bearer Token 鉴权**，防止未授权设备通过 Web 控制本机文件与终端：

- **方式一：启动时临时指定**
  ```bash
  LUBAN_WEB_TOKEN=你的强随机密钥 luban web --host 0.0.0.0 --port 9000
  ```
- **方式二：写入 `~/.luban/.env` 长期生效**
  ```env
  LUBAN_WEB_TOKEN=你的强随机密钥
  ```
  之后直接运行 `luban web --host 0.0.0.0 --port 9000` 即可自动加载。

**开启鉴权后的访问流程**：
1. 浏览器打开 `http://<你的IP>:9000/` 可以加载前端界面壳子，但所有 `/v1/*` 数据与操作接口（项目目录、历史对话、文件浏览、聊天、配置修改等）都会被后端拦截并返回 `401 Unauthorized`，左下角连接状态显示红点 **`未鉴权 (401)`**。
2. 点击右上角 **「⚙ 设置 → 系统与鉴权」**，填入相同的 `LUBAN_WEB_TOKEN` 保存，界面会立即自动刷新并恢复正常（密钥仅保存在当前浏览器 `localStorage` 中，下次打开免重复输入）。

### 2.3 界面功能分区

| 区域 | 核心功能 |
| --- | --- |
| **顶部栏** | 左侧栏折叠、当前项目名（点击可快速打开/切换项目）`/` 当前对话标题、**`⚙ 设置`**（统一设置中心）、明暗双主题切换、刷新面板、右侧工作台开关 |
| **左侧项目与会话栏** | 「＋ 新建对话」、搜索项目或对话、**AGY 风格可折叠项目目录树**（支持「＋ 打开项目」本地目录选择器、项目行悬停 `+` 新建对话与 `⋮` 设为当前/复制路径/移除、点击跨项目会话自动热切换工作目录）、可折叠「其他对话」与「已归档」分组、会话 `⋮` 菜单（重命名 / 归档 / 删除）、底部连接状态与累计 Token |
| **中间对话区** | 无闪烁 SSE 流式输出、Markdown/表格/代码高亮与一键复制、可折叠工具调用时间线、回复底部轻量展示单轮耗时与异常停止状态；输入栏支持 **`+`** 挂载工作区文件或上传本机文件、快捷切换已就绪模型、实时切换 Shell 安全策略（高危拦截 / 全部放行）、输入 `/` 呼出命令（含 `/review`）与技能补全、一键停止 |
| **右侧工作台** | **默认隐藏**（点右上角图标按需展开），仅保留高频面板：**记忆**（`MEMORY.md`/`USER.md` 预算进度条 + 在线增删改）与 **技能**（新建/编辑/删除 `SKILL.md` + 一键填入 `/<skill>`） |
| **「⚙ 设置」中心** | 统一管理并持久化写入 `config.yaml`：**模型服务**、**记忆与学习**（含 `Learning Nudge` 开关与阈值）、**运行与安全**（安全策略、子代理开关、单轮最大步数/超时/连续失败熔断、Shell 超时、压缩阈值、技能扫描）、**MCP 服务**（增删改、启停、热重载与连通性测试）、**系统与鉴权**（Token、用量统计、工作区与配置路径） |

---

## 3. 交互式 CLI（`luban` / `luban chat`）与斜杠命令

- 快捷入口：`luban` 支持 `-c`/`--continue`（续接最近会话）与 `-r`/`--resume <thread_id前缀>`（恢复指定会话）。
- 完整参数：`luban chat` 额外支持 `-w/--workspace <dir>`、`-m/--model <spec>`、`-t/--thread-id <id>`、`--yolo`（自动放行高危命令）。退出时也会自动打印一键恢复命令。
- 单次执行：`luban run "<prompt>"` 支持 `-w/--workspace`、`-m/--model`、`-t/--thread-id`、`--yolo`。

- **高危命令审批（HITL）**：默认对 `rm -rf`、`curl | sh` 等高危命令挂起审批：`y` 本次允许 / `s` 本会话记住 / `a` 永久白名单 / `n` 拒绝 / `e` 修改参数；生成中按 `Ctrl+C` 可随时中断当前轮次。
- **快捷输入与热键（终端 REPL）**：
  - `Shift+Tab`：在输入框随时循环切换 Shell 安全策略（**高危审批 ↔ 高危拦截 ↔ 全部放行**），即时生效并持久化，底部状态栏实时刷新。
  - `@<文件或目录>`：输入 `@` 自动补全工作区内的文件/目录，发送时自动把文件内容或目录列表作为上下文附加给 Agent（如 `帮我重构 @luban/cli/app.py`）。
  - `!<Shell命令>`：直接在当前工作区执行本地命令（如 `!git status`、`!pytest -q`），不消耗 LLM 轮次，并将输出自动带入下一轮对话上下文。
- **斜杠命令（CLI 与 Web 通用）**：

| 命令 | 作用 |
| --- | --- |
| `/init [额外要求]` | 分析当前工作区并自动生成或更新根目录 `AGENTS.md` |
| `/review [关注点]` | 调用隔离只读的 `reviewer` 子代理审查当前工作区 `git diff`，输出阻塞项与优化建议（不修改任何文件） |
| `/clear` | 清空当前上下文、开启全新会话线程并清屏 |
| `/new`、`/reset` | 归档当前段并开启全新上下文线程（让新写入的记忆/技能进入 System Prompt） |
| `/resume`、`/sessions` | 交互式上下键选择并切入历史会话（自动预览最近上下文），也支持 `/resume last` 或 `/resume <id>` |
| `/model`、`/models` | TUI 弹出交互式模型选择器（联动 `providers.json` 热切换并持久化），或直接 `/model <provider:id>` |
| `/mode [prompt\|deny_dangerous\|auto_allow]` | TUI 弹出方向键安全策略选择器（也可按 `Shift+Tab` 快切），或直接传入策略名热切换并持久化 |
| `/compact [聚焦说明]`、`/compress` | 压缩当前对话历史并切分归档谱系，可选指定需要重点保留的内容 |
| `/context` | 查看当前会话上下文拆解（有效消息数、估算 Token、缓存命中率、记忆配额、技能索引） |
| `/usage`、`/cost` | 查看当前会话与历史累计 Token、Prompt Cache 命中率与工具调用统计 |
| `/status` | 查看 Luban 版本、工作区路径、当前模型与端点、API Key 状态、审批策略、MCP 与技能数 |
| `/memory [add\|user <内容>]` | 查看 `MEMORY.md` / `USER.md` 条目与字符配额，或直接追加项目记忆 / 用户偏好 |
| `/undo` / `/retry` | 基于 Checkpointer 时间旅行撤销上一轮 / 重发刚才被撤销的问题 |
| `/skills` / `/<技能名> [prompt]` | 列出全部技能 / 在当前会话立即可用指定技能（不破坏 Prompt Cache） |
| `/stop` / `/help` / `/exit`（`/quit`） | 取消执行中的轮次 / 显示命令帮助 / 退出终端 |

---

## 4. 进阶管理命令

```bash
# 配置管理（行为配置存 ~/.luban/config.yaml，密钥仅存 ~/.luban/.env）
luban config init                                  # 初始化 ~/.luban 目录与默认 config.yaml
luban config show                                  # 查看当前配置（自动脱敏密钥）
luban config get model.primary                     # 读取指定点分配置项
luban config set toolsets.subagents_enabled false  # 修改配置项（自动拦截明文密钥写入）

# 工具检查
luban tools list

# 技能管理与通用技能包安装
luban skills list                                  # 列出所有可用技能
luban skills show skill-creator                    # 查看指定技能的 SKILL.md 内容
luban skills install obra/superpowers              # 从 GitHub owner/repo、Git URL 或本地目录导入技能包
# 支持参数：--name <自定义包名>  --ref <分支/标签>  --force（覆盖已有）  --no-guard（跳过安全扫描）
luban skills packs                                 # 查看已安装的技能包
luban skills remove superpowers                    # 按包名整包卸载（也支持按单个用户技能名删除）

# FTS5 历史会话检索与查看
luban sessions list --limit 20                     # 列出最近归档会话
luban sessions search "pytest" --limit 10          # 全文检索历史会话
luban sessions show <session_id>                   # 查看指定会话的元信息与完整对话记录
```

### 接入外部 MCP 工具
推荐直接在 Web 工作台 **「⚙ 设置 → MCP 服务」** 点击「添加」，支持 `stdio` / `streamable_http` / `sse` 协议，可一键**测试连通性**、查看暴露的工具列表，保存后自动启用 `mcp` Toolset 并热加载生效。

也可以手动在 `~/.luban/config.yaml` 中添加 `mcp_servers`，并在 `toolsets.enabled` 中加入 `"mcp"`：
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

## 5. 本地 HTTP / SSE API

启动 `luban web` 后可直接通过 HTTP 调用（完整 Swagger 文档见 `http://127.0.0.1:8765/docs`）：

```bash
# 健康检查
curl http://127.0.0.1:8765/health

# 非流式对话（stream 设为 true 时返回 SSE 流）
curl -X POST http://127.0.0.1:8765/v1/chat \
  -H "Content-Type: application/json" \
  -d '{"chat_id": "demo-1", "text": "你好", "stream": false}'
```

---

## 6. 打包与分发（`.whl`）

如需将应用分发给他人使用（无需提供源码仓库），可直接构建 Python Wheel 包：

```bash
# 1. 在仓库根目录构建 .whl（输出至 dist/luban-<version>-py3-none-any.whl）
uv build --wheel
```

打出的 `.whl` 会自动包含全部 `luban` 代码、Web 前端静态资源（`luban/web/static/*`）以及内置技能（`luban/skills/defaults/**/*.md`），不包含 `tests/`、`evals/`、`logs/` 等开发文件。

### 目标用户安装与升级（需 Python >= 3.11）

```bash
# 方式 A：pip 安装（建议在虚拟环境中）
pip install luban-0.1.0-py3-none-any.whl
# 如需 Google Gemini 原生协议支持，附加 [google] 可选依赖：
pip install "luban-0.1.0-py3-none-any.whl[google]"

# 方式 B：uv 全局安装（推荐，自动隔离依赖环境）
uv tool install luban-0.1.0-py3-none-any.whl

# 安装完成后直接启动
luban web   # 或 luban
```

### 后续更新发版

1. 在 `pyproject.toml` 中递增 `version`（例如 `0.1.0` → `0.1.1`）；
2. 重新执行 `uv build --wheel` 生成新版 `.whl`；
3. 用户侧执行 `pip install --upgrade luban-0.1.1-py3-none-any.whl` 或 `uv tool install --force luban-0.1.1-py3-none-any.whl` 即可升级。

---

## 7. 开发者自测与常见说明

- **为什么新增记忆后当前对话未立刻写入 System Prompt？**
  为了保证 Prompt Cache 高命中率（~90%），单会话期间 System Prompt 字节级冻结；执行 `/new` 后即刻生效，新技能也可在当前会话直接用 `/<技能名>` 触发。
- **离线运行完整单测与规范检查**（仓库根目录）：
  ```bash
  source .venv/bin/activate
  pytest -q -W error
  ruff check luban tests
  ```
