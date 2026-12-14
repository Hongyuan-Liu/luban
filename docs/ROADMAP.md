# Luban (鲁班) 项目现状审查与演进规划

> 更新日期：2026-12-02  
> 基线版本：`v0.1.0`（已持续合入 Learning Nudge、统一设置中心、MCP 管理、有界循环熔断、独立只读 `/review`、单轮 `runs` 遥测、Windows 跨平台锁、零配置启动与 TUI 常驻输入队列）

---

## 一、当前项目现状评估

### 1. 已稳固落地的核心能力（`v0.1.0`）

- **Agent 内核与闭环学习**（`luban/agent/`、`luban/middleware/`、`luban/memory/`、`luban/skills/`）：
  - 基于 DeepAgents + LangGraph SQLite Checkpointer，支持多轮上下文持久化与恢复。
  - 具备长期记忆（`MEMORY.md` / `USER.md` 前缀缓存注入）、自动上下文压缩、技能发现与 CRUD、MCP 工具加载、子代理委派、Shell 命令安全拦截、SQLite FTS5 会话归档与全文检索。
- **CLI 交互终端**（`luban/cli/`）：
  - 支持斜杠命令（`/init`、`/clear`、`/compact`、`/context`、`/model` 交互选择、`/memory`、`/usage`、`/resume`、`/undo`、`/retry`、`/skills`、`/stop`）、`@文件/目录` 上下文展开、`!命令` 本地执行。
- **Web 工作台**（`luban/web/`）：
  - 零构建 SPA，采用干净克制的 AGY 单色极简风格与黑白炭墨 Logo。
  - 前端已模块化拆分为 6 个独立文件：`app.js`、`sidebar.js`、`composer.js`、`inspector.js`、`providers.js`、`markdown.js`。
  - 支持无闪烁 SSE 流式输出、会话重命名/归档/删除、`+` 工作区文件挂载与本机文件上传、模型快切、服务商自定义协议配置（OpenAI 兼容 / Anthropic / Google Gemini）以及安全策略热切换。
- **工程质量基线**：
  - `pytest` 101 项单元与集成测试全部通过。
  - `ruff check` 与 `ruff format --check` 零告警。
  - 前端全部静态 JS 通过 `node --check` 语法检查。

### 2. 待改进缺口与技术债

1. ~~**Gemini 协议可选依赖**~~（✅ 已补齐 `pyproject.toml` `[google]` 可选依赖）。
2. **Web 端测试覆盖偏后端**：`tests/integration/test_web_ui.py` 已覆盖全部 REST/SSE 端点，但尚无浏览器侧 E2E 冒烟测试。
3. ~~**历史内部命名残留 & P0/P1 架构债**~~（✅ 已完成核心符号全面重命名为 `Luban*`、`ProviderStore` 下沉至 `luban/config/`、统一 `luban/utils/` 原子写与文本提取、拆分 `luban/web/routes/` 路由与 P0 安全/并发加固）。

---

## 二、分阶段演进路线图

### P0｜收尾与发布 `v0.1.0`

- [x] 保存项目现状与演进规划文档（`docs/ROADMAP.md`）。
- [x] 在 `pyproject.toml` 中补充 `[project.optional-dependencies]`（`google = ["langchain-google-genai>=2.1.0"]`）。
- [x] 运行全量校验：`node --check`、`ruff check`、`ruff format --check`、`pytest -q`。
- [x] 重新构建包含最新 Web UI 与后端改动的 `dist/luban-0.1.0-py3-none-any.whl` 并校验包内静态资源完整性。
- [x] 整理提交 `v0.1.0` 基线版本（保留 `docs/assets/` 下的历史 Logo 方案归档）。

### P1｜Web 工作台核心体验补齐（`v0.2.0`）

1. **代码变更 Diff 卡片**：在对话流中对 `edit_file` / `write_file` 工具调用渲染清晰的红绿 Diff 视图（替代原始 JSON 折叠块），直观呈现代码修改。
2. **Web 端人工审批（HITL）**：补齐 Web 端 `prompt` 安全策略——触发高危 Shell 命令时通过 SSE 推送审批卡片，支持用户点击「允许本次 / 拒绝」，对齐 CLI 体验。
3. **输入框 `@` 内联文件补全 & 图片多模态**：
   - 在 Web 输入框输入 `@` 时直接弹出工作区文件补全菜单。
   - 支持粘贴/上传截图并透传多模态消息，便于前端调试与报错截图分析。
4. ~~**单轮耗时与 Token 明细**~~（✅ 已完成：SQLite 新增 `runs` 轨迹表、新增 `GET /v1/threads/{id}/runs`，Web 回复底部已展示单轮耗时与停止状态）。
5. ~~**内核可靠性加固（对标 `GEMINI_zh.md`）**~~（✅ 已完成：新增 `LoopConfig` + `LoopGuardMiddleware` 步数/时长/连续失败熔断与状态修补、独立只读 `reviewer` 子代理与 `/review` 命令）。

### P2｜Agent 能力与生态增强（`v0.3.0`）

1. **内置高频工程技能包**：在 `luban/skills/defaults/` 下补充 4~5 个开箱即用技能（如 `code-review`、`bug-triage`、`test-writer`、`git-commit`、`refactor-plan`）。
2. ~~**MCP 服务可视化管理**~~（✅ 已提前完成：Web「⚙ 设置 → MCP 服务」支持 `stdio`/`streamable_http`/`sse` 增删改、行内启停、连通性测试与运行时热重载）。
3. **动态工作区切换**：✅ Web 端已完成 AGY 风格可折叠项目目录树、本地目录选择器（`/v1/workspaces`、`/v1/fs/browse`）与 `AgentSessionRuntime.set_workspace()` 免重启热切换；后续可补齐 CLI 侧动态切换命令。
4. **Deep Research 深度调研子代理升级（`researcher` v2，对标 Anthropic / Gemini / Open Deep Research）**：
   - **Phase 1（P0 — 补齐联网检索）**：在 `SearchConfig` + `luban/tools/web_tools.py` 新增可插拔 `web_search` 工具（支持 Tavily / Exa / Brave / Serper / Bocha），与现有 `web_fetch` 形成「搜索 → 精读原文」闭环，接入 `_RESEARCHER_DOMAIN_TOOLS` 并在 Web 设置页提供零崩溃配置入口。
   - **Phase 2（P1 — 全面性与权威性协议）**：升级 `researcher` 系统协议（一级信源优先、跨来源交叉印证、显式列举冲突与缺口、强制声明级 URL / `file:line` 引用）；新增内置 `deep-research` 技能与 `/research [课题]` 命令，由主 Agent 按投入梯度（Effort Scaling）拆解 3~4 个正交维度并发派发多路 `researcher` 并在汇总阶段执行核验。
   - **Phase 3（P2 — 降本提速与私域信源）**：支持为 `researcher` 单独配置高速轻量模型（主控强推理 + 子代理快模型）；支持将白名单只读 MCP 工具（如企业 Wiki / Confluence / arXiv）透传给 `researcher`。

### P3｜工程化与质量护城河（持续建设）

1. **自动化 CI 流水线**：新增 GitHub Actions 工作流，自动执行 `ruff check/format`、`pytest`、`node --check` 与 `uv build --wheel`。
2. **前端 E2E 冒烟测试**：引入 Playwright 覆盖核心交互路径（流式对话、会话增删改查、模型服务商配置、记忆读写）。
3. **评测基线追踪**：定期复跑 `docs/07-swebench-lite-25-evaluation.md` 中的评测集，量化提示词、压缩策略与工具升级对任务解决率的真实收益。
