# 08 · 从零搭建你自己的 Agent 应用：可复用架构蓝图

> 综合复盘：[01 请求链路](./01-request-lifecycle.md)、[02 配置与架构](./02-config-and-architecture.md)、[03 装配与中间件](./03-agent-assembly-and-middleware.md)、[04 工具与安全](./04-tools-mcp-and-security.md)、[05 记忆与归档](./05-memory-skills-and-archive.md)、[06 可靠运行时](./06-reliable-runtime-and-reviewer.md)、[07 双端交互](./07-cli-and-web-workbench.md)

读完前 7 章，你会发现 Luban 真正有价值的并不是某一行面向编程的提示词，而是一套**与具体业务领域解耦的 Agent 工程骨架**。本章将这套骨架提炼为「从 0 到 1 的 6 步构建蓝图」，并通过一个**非编码垂直场景——「本地文档研究与报告助手（DocScout）」**，演示如何原样复用 Luban 的核心模式快速落地。

---

## 1. 可复用的 6 步 Agent 工程蓝图

无论你要做客服工单代理、法务合同审查、数据分析助手还是运维排障 Agent，都可以按以下 6 个阶段依次搭建，避免一上来就陷入「堆工具、拼 Prompt、改不动」的泥潭：

| 步骤 | 核心问题 | 复用 Luban 模式与对应章节 | 关键验收指标 |
| :--- | :--- | :--- | :--- |
| **Step 1：领域边界与窄腰工具** | 模型能做什么、绝对不能做什么？ | [04 工具与安全](./04-tools-mcp-and-security.md)：`ToolsetRegistry` + `check_fn` + 5–8 个正交原语 | 工具数量 ≤ 10，每个工具入参扁平且有明确错误处理与截断上限 |
| **Step 2：配置与密钥底座** | 行为配置和凭据如何安全管理？ | [02 配置与架构](./02-config-and-architecture.md)：Pydantic Schema + `config.yaml`/`0600` `.env` 分离 + `redact_secrets` | 日志、异常、API 返回中零明文密钥；单向分层无循环导入 |
| **Step 3：最小装配与中间件槽** | 如何组装模型、沙箱与横切逻辑？ | [03 装配与中间件](./03-agent-assembly-and-middleware.md)：工厂函数产出 Bundle + 虚拟路径后端 + 槽位原地替换 | 切换模型或增删中间件只需改动工厂层，不碰业务入口 |
| **Step 4：有界循环与安全护栏** | 失控、超时或高风险动作如何收口？ | [06 可靠运行时](./06-reliable-runtime-and-reviewer.md)：`ContextVar` 熔断 + `_repair_interrupted_turn` + 独立只读评审 | 强制中断后会话仍可续聊（无 HTTP 400）；危险操作有策略拦截或审批 |
| **Step 5：分层记忆、归档与评测** | 如何越用越懂用户且不破 Cache？ | [05 记忆与归档](./05-memory-skills-and-archive.md)：冻结前缀记忆 + 按需技能 Pin + SQLite FTS5 归档 + `runs` 遥测 | 同会话前缀稳定命中 Cache；离线单测覆盖核心状态机 |
| **Step 6：统一运行时与双端表面** | 如何同时支撑 CLI 批处理与 Web 交互？ | [01 请求链路](./01-request-lifecycle.md)、[07 双端交互](./07-cli-and-web-workbench.md)：`RuntimeEvent` 流 + 零构建 SPA + `rAF` 渲染 | CLI 与 Web 复用同一 `run_turn()`，新增事件无需改两套业务状态 |

> **工程铁律**：先把 Step 1–4 跑成「最小可信闭环」，再叠加 Step 5 的长期记忆与自学习，最后打磨 Step 6 的交互体验。不要在没有熔断和状态修补之前就急着接十几个外部工具。

### 1.1 生产级 Agent 的 6 大常见反模式与避坑对照

| 常见反模式 | 真实线上后果 | Luban 的解法与参考章节 |
| :--- | :--- | :--- |
| 堆砌 30+ 重叠业务工具 | System Prompt 膨胀、模型选错工具、安全审计失控 | 窄腰原语 + `ToolsetRegistry`（[第 04 章](./04-tools-mcp-and-security.md)） |
| 每轮动态重写 System Prompt | Prompt Cache 命中率归零，延迟与账单飙升 | 会话首轮冻结上下文/记忆，反思提醒下轮搭便车（[第 05 章](./05-memory-skills-and-archive.md)） |
| 在中间件单例上存 `self._failures` | Web 多会话并发时互相串台、误触发熔断 | `ContextVar` 轮次作用域隔离（[第 06 章](./06-reliable-runtime-and-reviewer.md)） |
| 超时或取消后直接返回错误 | Checkpointer 残留悬空 `tool_calls`，下轮报 HTTP 400 | `_repair_interrupted_turn()` 主动闭合（[第 06 章](./06-reliable-runtime-and-reviewer.md)） |
| 让主 Agent 自我审查最终产出 | 确认偏误严重，难以发现遗漏或幻觉引用 | `mode="isolated"` 只读评审子代理（[第 06 章](./06-reliable-runtime-and-reviewer.md)） |
| SSE 每帧清空重绘整个消息区 | 画面闪烁、折叠卡片反复合上、滚动条强制跳底 | `rAF` 合帧 + 增量 DOM + 签名去重（[第 07 章](./07-cli-and-web-workbench.md)） |

---

## 2. 实战案例：本地文档研究与报告助手（DocScout）

假设我们要开发一个面向研究员与产品经理的桌面端应用 **DocScout**：用户把几十篇 PDF/Markdown/网页笔记放进本地资料库目录，让 Agent 检索证据、交叉比对并输出带引用的结构化调研报告。

### 2.1 架构映射图（直接复用 Luban 6 层骨架）

```mermaid
flowchart TD
    L6["L6 交互层: docscout CLI (批量生成报告) | 零构建 Web 工作台 (上传文档 + SSE 预览)"]
    L5["L5 运行时层: SessionRuntime (run_turn, RuntimeEvent, input_expander, _repair_interrupted_turn)"]
    L4["L4 装配层: build_docscout_agent() + 只读资料库 Backend + 隔离 fact_checker 子代理"]
    L3["L3 扩展层: 窄腰工具 (search_docs/read_section/fetch_ref/write_report) + 中间件管线"]
    L2["L2 领域层: 冻结 MEMORY/USER + SQLite FTS5 历史归档 + runs 遥测 + SSRF 校验"]
    L1["L1 基础层: DocScoutConfig (Pydantic) + ~/.docscout/config.yaml + 0600 .env"]

    L6 --> L5
    L5 --> L4
    L4 --> L3
    L3 --> L2
    L2 --> L1
```

### 2.2 逐层复用 Luban 工程模式

1. **窄腰工具裁剪（复用第 04 章）**  
   DocScout **彻底移除 Shell `execute` 工具**，从根源消除任意命令执行风险，只保留 5 个高正交原语：
   - `search_docs(query, top_k)`：基于本地 SQLite FTS5 检索资料库片段；
   - `read_section(doc_id, start_line, end_line)`：按行范围读取原文，带 `max_file_chars` 截断；
   - `fetch_reference(url)`：直接复用 [web_tools.py](../../luban/tools/web_tools.py) 的 SSRF 校验逻辑（封禁内网 IP、DNS 重绑定与危险协议）；
   - `write_report(filename, content)`：仅允许写入 `reports/` 虚拟路径（复用 [backend.py](../../luban/agent/backend.py) 的 `CompositeBackend` 路由隔离，资料库 `corpus/` 挂载为只读）；
   - `memory`：复用 [store.py](../../luban/memory/store.py) 的有界 `MEMORY.md`（领域术语/信源可信度）与 `USER.md`（报告格式偏好）。

2. **配置与密钥物理隔离（复用第 02 章）**  
   照搬 [schema.py](../../luban/config/schema.py) 与 [loader.py](../../luban/config/loader.py)：`~/.docscout/config.yaml` 仅存模型名称、字符预算、循环上限与资料库路径；API Key 单独写入权限 `0600` 的 `~/.docscout/.env`，全局日志接入 `redact_secrets()`。

3. **中间件插槽与 Prompt Cache 守恒（复用第 03、05 章）**  
   在 `build_docscout_agent()` 中按固定顺序装配 4 个中间件：
   - `FrozenContextMiddleware`：首轮冻结资料库目录索引与引用规范；
   - `FrozenMemoryMiddleware`：首轮冻结 `MEMORY.md`/`USER.md`，会话中途更新记忆不破坏前缀缓存；
   - `LoopGuardMiddleware`：复用 [loop_guard.py](../../luban/middleware/loop_guard.py) 的 `ContextVar` 隔离计数器，防止模型对无结果关键词反复调用 `search_docs`；
   - `SessionArchiveMiddleware`：增量写入 FTS5 归档，后续可通过 `session_search` 零 LLM 成本找回半个月前做过的竞品调研。

4. **独立只读事实核查员 `fact_checker`（复用第 06 章）**  
   照搬 [subagents.py](../../luban/agent/subagents.py#L147-L160) 的 `reviewer` 模式：在报告定稿前，通过 `/verify` 触发 `mode="isolated"` 的 `fact_checker` 子代理——它只有 `search_docs` 与 `read_section` 两个只读工具，逐条核对报告中的数字与出处，输出 `VERIFIED` / `UNSUPPORTED` / `CONTRADICTED` 结论及原文行号，避免主 Agent「自己编引用、自己打满分」。

5. **统一运行时与双端体验（复用第 01、07 章）**  
   核心交互统一抽象为 `RuntimeEvent`：
   - **CLI 端**：支持 `docscout run "对比 Q3 三份财报风险点" --out reports/q3.md` 用于定时批处理，交互模式支持 `@corpus/report.md` 挂载原文；
   - **Web 端**：直接复用 [server.py](../../luban/web/server.py) 的 `asyncio.Queue` SSE 桥接与 [app.js](../../luban/web/static/app.js) 的 `rAF` 增量渲染，左侧管理研究主题，右侧折叠面板展示引用的原文片段与记忆条目，顶部统一设置中心管理模型与 `PUT /v1/config`。

---

## 3. 从零启动你的新 Agent：最小代码骨架

下面是一份不依赖任何业务框架的 30 行目录与启动骨架，可直接作为你新项目的 Day 1 蓝图：

```text
my_agent/
├── config/          # Pydantic Schema + YAML/0600 .env 原子读写 + 密钥脱敏
├── storage/         # SQLite Checkpointer + FTS5 Archive + runs 遥测表
├── memory/          # 有界 MEMORY.md / USER.md + 文件锁 + 注入扫描
├── tools/           # 5-8 个窄腰领域原语 + ToolsetRegistry + 安全校验
├── middleware/      # 冻结上下文/记忆 + ContextVar LoopGuard + 增量归档
├── agent/           # build_agent() 工厂 + CompositeBackend + 只读 reviewer/verifier
├── runtime/         # SessionRuntime.run_turn() + RuntimeEvent + 状态修补 + input_expander
├── cli/             # Click 入口 + 非 TTY 自动降级 REPL
└── web/             # FastAPI SSE + /v1/config + 零构建模块化静态前端
```

对应的最小装配伪代码与 Luban [factory.py](../../luban/agent/factory.py) 保持同构：

```python
def build_docscout_agent(config: DocScoutConfig, paths: DocScoutPaths, checkpointer):
    model = create_chat_model(config.model)                 # 支持 fallbacks 拆包
    backend = build_composite_backend(                      # corpus/ 只读, reports/ 可写
        readonly_routes={"/corpus/": paths.corpus_dir},
        writable_routes={"/reports/": paths.reports_dir},
    )
    tools = ToolsetRegistry().resolve(config.toolsets)      # 窄腰工具 + check_fn 守门
    middlewares = [
        FrozenContextMiddleware(paths.corpus_dir),
        FrozenMemoryMiddleware(memory_store),
        LoopGuardMiddleware(config.loop, raise_on_trip=True),
        SessionArchiveMiddleware(archive),
    ]
    return compile_agent(model=model, backend=backend, tools=tools,
                         middleware=middlewares, subagents=[build_fact_checker(...)],
                         checkpointer=checkpointer)
```

---

## 4. 离线测试策略与上线前检查清单

### 4.1 零 API Key 离线测试闭环（从 Day 1 开始写）

很多 Agent 项目不敢重构，是因为所有测试都依赖真实大模型 API——既慢、又贵、还随机。构建 DocScout 时，可以直接复用 Luban 在 [test_runtime.py](../../tests/integration/test_runtime.py) 与 [test_web_ui.py](../../tests/integration/test_web_ui.py) 中验证过的三层离线测试法：
1. **领域原语单测**：用临时目录 `tmp_path` 测试 `search_docs`、SSRF 拦截、`CompositeBackend` 只读边界与 `MEMORY.md` 字符预算截断；
2. **Fake Model 运行时集成测试**：注入返回确定性 `AIMessage(tool_calls=[...])` 的假模型，专门测试「连续失败熔断 → 悬空 `tool_calls` 修补 → 下一轮续聊成功」与「`fact_checker` 隔离评审」等异常路径；
3. **API 与 SSE 契约测试**：用 FastAPI `TestClient` 验证 `POST /v1/chat` SSE 帧顺序、`PUT /v1/config` 热生效落盘以及密钥脱敏（响应体中绝不出现明文 Key）。

### 4.2 上线前工程检查清单（Production Checklist）

在把你的自研 Agent 交给团队或真实用户之前，对照这份清单逐项打勾：

- [ ] **单向依赖检查**：入口层（`cli/`、`web/`）是否零互相导入？共享逻辑是否全部下沉至 `runtime/`？
- [ ] **密钥与安全边界**：`.env` 权限是否为 `0600`？网络抓取是否有 SSRF 防护？高危写入/执行是否有审批或策略拦截？
- [ ] **有界循环与状态修补**：是否同时配置了最大迭代数、连续失败熔断与剔除审批耗时的单轮超时？强制中止后是否闭合了悬空 `tool_calls`？
- [ ] **Prompt Cache 与上下文预算**：系统提示词、记忆与工具定义是否在单会话内冻结？文件读取与工具输出是否有明确字符截断上限？
- [ ] **独立评审与防幻觉**：关键产出（代码变更、研究报告、外发回复）是否有隔离上下文的只读评审/核查子代理？
- [ ] **可观测性与离线测试**：是否每轮都在 `finally` 落盘 `stop_reason`/`latency_ms`/Token？是否用 Fake Model 写好了不依赖 API Key 的离线单元与集成测试？

### 4.3 动手自检：用 Luban 验证你的工程直觉

运行 Luban 全量离线测试与静态检查，观察这套 6 层架构在零外部 API 调用下如何完成端到端回归验证：

```bash
.venv/bin/pytest -q -W error
.venv/bin/ruff check luban tests
```

如果全部绿色通过，你已经具备了**直接复制 Luban 骨架、替换 `tools/` 与提示词、在一天内跑起全新垂直领域 Agent** 的全部工程储备。

---

> 上一章：**[07 · 双端交互层：CLI REPL 与零构建模块化 Web 工作台](./07-cli-and-web-workbench.md)**  
> 返回总览：**[00 · Luban 源码学习与 Agent 实战教程总览](./00-README.md)**
