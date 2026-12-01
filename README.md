# Luban · 鲁班

> **小而强、有记忆、会进化的本地编程与研究 AI Agent**。基于 `deepagents==0.7.41` + LangChain / LangGraph 原语构建，提炼并重构了 Hermes Agent 的核心工程机制（冻结前缀缓存、有界长期记忆、渐进披露技能、SQLite FTS5 会话归档、高危命令 HITL 审批），配备 Claude Code 风格终端 TUI 与轻量三栏 Web 模型配置工作台。

---

## 1. 核心特性

- **极速终端体验（`luban`）**：Rich + Prompt Toolkit 交互式 TUI，支持实时 `/` 斜杠命令与技能补全、Markdown 流式渲染、工具调用折叠时间线、交互式上下键 `/resume` 历史会话选择器、`-c` / `--resume <id>` 一键续接会话，以及双 `Ctrl+C` 快速强制退出。
- **零构建轻量三栏 Web 工作台（`luban web`）**：干净克制的单色极简界面（右侧「记忆 / 技能」工作台默认隐藏、按需展开），内置统一 **「⚙ 设置」中心**（自定义协议模型服务、记忆与学习反思开关、运行与安全策略、**MCP 服务可视化管理与连通性测试**、系统与鉴权），支持无闪烁 SSE 流式对话、会话重命名/归档/删除、`+` 工作区文件挂载与本机上传。
- **通用技能生态（`luban skills`）**：渐进披露 `SKILL.md` 机制 + 同会话 `/<skill-name>` 热 Pin（不破坏 Prompt Cache），支持 `luban skills install <owner/repo|git_url|本地目录>` 一键导入整个技能包（如 `superpowers`）并通过 `luban skills remove <pack>` 整包卸载。
- **Hermes 灵魂内核**：
  - **Prompt Cache 守恒**：单会话内冻结上下文、记忆与技能索引，稳定命中高比例缓存；
  - **有界长期记忆与学习反思**：`MEMORY.md` / `USER.md` 字符预算控制、文件锁并发安全、注入扫描，以及零额外调用的 `LearningNudgeMiddleware`（下轮搭便车提醒沉淀用户偏好与项目经验，可配置开关）；
  - **双轨 SQLite 持久化**：LangGraph `AsyncSqliteSaver` 支持 `/undo` / `/retry` / `/compress` 时间旅行，`SessionArchive` 提供 FTS5 零 LLM 调用全文检索与 Token/Cache 遥测；
  - **安全防线与有界循环**：高危 Shell 命令正则识别、交互式 `[y/s/a/n/e]` HITL 审批、有界循环预算与连续工具失败熔断（`LoopGuardMiddleware`，中止后自动修补状态保持会话可续接）、独立只读 `reviewer` 子代理（`/review`）、单轮 `runs` 轨迹遥测、SSRF 防护 `web_fetch`、可选 MCP 工具加载与正则 `grep` 后端。

```mermaid
flowchart TD
    Surfaces["入口层: cli/ (TUI & 子命令) | web/ (轻量三栏工作台 & 模型配置)"] --> Runtime["会话运行时: runtime/ (AgentSessionRuntime, 流式事件, /resume /undo /compress)"]
    Runtime --> Agent["装配层: agent/ (build_luban_agent, CompositeBackend, Models, SubAgents)"]
    Agent --> Ext["扩展层: middleware/ (5 个核心中间件) | tools/ (ToolsetRegistry & MCP)"]
    Ext --> Domain["领域层: memory/ | skills/ | security/ | storage/"]
    Domain --> Config["基础层: config/ (LubanPaths, LubanConfig, 密钥脱敏)"]
    Agent --> SDK["DeepAgents 0.7.41 + LangChain / LangGraph"]
```

---

## 2. 快速开始（Quickstart）

> 📘 **完整使用手册**：请查阅 **[docs/USAGE.md](docs/USAGE.md)**。

### 2.1 安装与启动

```bash
# 1. 启动交互式终端（首次运行建议先用 luban web 配置模型与 API Key）
luban

# 2. 启动轻量三栏 Web 工作台（默认 http://127.0.0.1:8765）
luban web
#    自定义 IP / 端口 / 初始工作区，并开启局域网鉴权（可选）：
LUBAN_WEB_TOKEN=你的强随机密钥 luban web --host 0.0.0.0 --port 9000 -w /path/to/project

# 3. 续接上次会话 / 恢复指定会话（退出时也会自动打印恢复命令）
luban -c
luban --resume <thread_id前缀>

# 4. 单次无交互任务执行（亦用于 SWE-bench 评测）
luban run "总结当前仓库目录结构" --workspace .
```

### 2.2 常用管理命令

```bash
# 配置管理（行为配置存 ~/.luban/config.yaml，密钥仅存 ~/.luban/.env）
luban config show
luban config set toolsets.subagents_enabled false   # 纯编码场景关闭子 Agent 提速

# 通用技能包安装与整包卸载（如 superpowers）
luban skills install obra/superpowers
luban skills packs
luban skills list
luban skills remove superpowers

# 工具与 FTS5 历史会话检索
luban tools list
luban sessions list
luban sessions search "关键词"
```

### 2.3 打包与分发（`.whl`）

```bash
# 构建纯 Python Wheel 包（自动包含 Web 前端静态资源与内置技能，输出至 dist/）
uv build --wheel

# 目标用户安装（需 Python >= 3.11）
pip install dist/luban-0.1.0-py3-none-any.whl
# 如需使用 Google Gemini 原生协议，附加 [google] 可选依赖：
pip install "dist/luban-0.1.0-py3-none-any.whl[google]"
# 或使用 uv 独立环境安装（推荐）
uv tool install dist/luban-0.1.0-py3-none-any.whl
```

### 2.4 离线开发测试（无需 API Key）

```bash
.venv/bin/pytest -q -W error
.venv/bin/ruff check luban tests
.venv/bin/ruff format --check luban tests
```

---

## 3. 目录结构（Flat Layout）

```text
.
├── luban/                           # 核心源码包（扁平布局，支持 python -m luban）
│   ├── config/                      # 路径解析 (~/.luban)、Pydantic 配置、密钥加载与脱敏日志
│   ├── security/                    # 威胁扫描、高危命令检测、HITL 审批策略
│   ├── storage/                     # SQLite Checkpointer + FTS5 会话归档与压缩谱系
│   ├── memory/                      # 有界策展记忆 (MEMORY.md / USER.md)
│   ├── skills/                      # SKILL.md 生命周期管理、通用技能包安装器、内置技能
│   ├── tools/                       # ToolsetRegistry、memory/skill/session_search/web_fetch/MCP
│   ├── middleware/                  # 冻结上下文、冻结记忆、学习反思提醒、循环熔断护栏、渐进技能、增量归档、非交互拦截
│   ├── agent/                       # build_luban_agent、正则 grep 后端、ModelFactory、SubAgents (researcher / reviewer)
│   ├── runtime/                     # 异步流式状态机、有界循环与状态修补、HITL 恢复、/review /resume /undo /retry /compress
│   ├── web/                         # 本地 FastAPI 服务、统一设置中心（模型/配置/MCP）、零构建前端
│   │   └── static/                  # index.html / styles.css / logo.png / markdown.js / app.js / sidebar.js / composer.js / inspector.js / providers.js
│   └── cli/                         # Click CLI、Rich + Prompt Toolkit TUI、交互式会话选择器
├── tests/                           # 纯离线单元与端到端集成测试（96 用例）
├── docs/                            # 使用手册、演进规划、架构研究文档与 SWE-bench 评测报告
├── evals/                           # SWE-bench Lite 双端可复现评测框架
└── pyproject.toml
```

---

## 4. 研究文档与评测报告

| 文档 | 内容 |
| --- | --- |
| [源码实战教程（00–08）](docs/tutorial/00-README.md) | 基于真实 `luban/` 源码的 9 篇工程实战教程（调用链、配置、装配、工具安全、记忆技能、有界运行时、双端交互与从零搭建 Agent 蓝图） |
| [使用手册](docs/USAGE.md) | 零废话日常使用指南（CLI、Web 模型配置、技能包安装、MCP） |
| [演进规划](docs/ROADMAP.md) | 当前项目审查结论与 P0–P3 阶段性迭代路线图 |
| [第 0–5 章架构导读](docs/00-hermes-feature-map.md) | Hermes 工程机制拆解、DeepAgents SDK 映射、Prompt Cache 守恒、自学习闭环与 HITL 踩坑笔记 |
| [第 6 章同题实测](docs/06-feature-comparison-and-benchmark.md) | 与原版 Hermes 的功能对照及真实模型 5 场景对比 |
| [第 7 章 SWE-bench Lite 评测](docs/07-swebench-lite-25-evaluation.md) | 权威 SWE-bench Lite 25 题分层评测与官方 Docker 判分报告（脚本见 [evals/swebench/](evals/swebench/README.md)） |
