# 使用 Gemini Neon 4 构建可靠的 AI Agent

一份涵盖 Agent 架构、循环（Loops）、图（Graphs）、记忆（Memory）、工具（Tools）、护栏（Guardrails）、评审（Reviews）与评估（Evaluations）的实战手册。

> 本文档使用 `Gemini Neon 4` 指代所选的推理模型，请在实际使用时替换为对应 SDK 中的真实模型标识。下述架构与具体模型及框架无关。

---

## 1. 核心理念

一个可靠的 Agent 不是一段超长的 Prompt，而是**围绕模型构建的软件系统**。

将模型用于不确定场景下的理解、推理与决策；将普通代码用于精确计算、强制校验、权限控制、关键顺序编排以及不可逆操作。

```text
Agent 系统 = 模型 + 工具 + 状态 + 控制流 + 护栏 + 评估
```

实战法则：

```text
确定性工作     → 函数或服务
模糊推理       → Gemini Neon 4
强制执行顺序   → 工作流（Workflow）或图（Graph）
迭代改进       → 有界循环（Bounded Loop）
不可逆操作     → 校验 + 人工确认 + 审计
```

凡是能够通过代码保证准确性的地方，都不要指望模型去“尽量准确”。

---

## 2. 架构选型

从能够解决问题的最小设计开始，仅在有可量化依据时再增加复杂度。

| 架构模式 | 最适用场景 | 核心优势 | 主要风险 |
| :--- | :--- | :--- | :--- |
| 单 Agent（Single agent） | 小型任务、少量工具、操作顺序需自适应 | 简单、灵活 | 复杂度上升后容易失控 |
| 顺序工作流（Sequential workflow） | 步骤始终按固定顺序执行 | 可预测性强 | 缺乏灵活性 |
| 并行工作流（Parallel workflow） | 相互独立的子任务 | 延迟更低 | 成本更高、结果合并更复杂 |
| Agent 团队（Agent team） | 职责边界稳定的专业分工 | 指令与上下文隔离 | 委派与交接（Handoff）容易出错 |
| 图工作流（Graph workflow） | 强制步骤、条件分支、审批、暂停恢复 | 可控性强、可审计 | 工程开发开销更大 |
| 动态图（Dynamic graph） | 工作流形态取决于输入内容 | 自适应性强 | 难以测试和约束 |

### 选型决策树

1. 单个模型配合 2～5 个工具能否可靠地完成任务？
   - **能**：从单 Agent 开始。
   - **不能**：继续下一步。
2. 是否存在稳定且相互独立的职责领域？
   - **是**：引入专家 Agent（Specialist Agents）。
3. 是否存在强制步骤、资金/财务操作、审批流程或合规策略要求？
   - **是**：使用图工作流与确定性节点进行强制约束。
4. 是否存在可独立执行的读取或调研任务？
   - **是**：并行执行这些任务，并增加汇聚/综合（Join/Synthesis）节点。
5. 工作是否需要反复迭代直到满足客观标准？
   - **是**：使用带有外部评估器的有界循环。

### 何时不要使用图（Graph）

不要仅仅因为系统被称为“Agentic”就强行引入图架构。几个普通函数加上一个单 Agent，往往更快、更便宜，也更容易维护。

仅当你需要对以下要素进行显式控制时，才使用图工作流：

- 必经步骤；
- 并行执行；
- 数据依赖关系；
- 停止点；
- 人工决策介入；
- 产出结果的完整执行路径。

---

## 3. 推荐的生产级架构

```text
用户 / 事件
    │
    ▼
输入校验 ──► 身份认证 / 权限校验
    │
    ▼
确定性路由器（Deterministic router）
    │
    ├──► 简单回复
    ├──► 单 Agent 循环
    ├──► 顺序工作流
    └──► 图工作流
              │
              ├──► 数据检索节点
              ├──► Gemini Neon 4 推理节点
              ├──► 确定性策略节点
              ├──► 工具 / 执行节点
              ├──► 独立评审器（Independent reviewer）
              └──► 人工审批（Human approval）
    │
    ▼
输出校验 ──► 审计日志 ──► 响应返回
```

### 围绕模型的四层防护

#### 第一层：学习（Learn）

只向 Agent 提供相关且最新的上下文：

- 精简的代码仓库或领域地图；
- 当前计划与任务状态；
- 相关文档；
- 按需加载的技能（Skills）；
- 精确的用户事实与相关语义记忆。

切忌将整本手册直接塞进系统提示词（System Prompt）。

#### 第二层：防护（Guard）

用确定性控制层包裹模型：

- Schema 校验；
- 类型检查与编译验证；
- 单元测试与集成测试；
- 代码检查（Linters）；
- 密钥扫描（Secret scanning）；
- SAST 静态安全分析与依赖漏洞扫描；
- 时间、迭代次数、Token 与费用预算；
- 工具与路径白名单；
- 每个操作均执行服务端鉴权。

#### 第三层：评审（Review）

将“生成”与“评审”分离：

- 在全新、独立的上下文中运行评审器（Reviewer）；
- 对照需求与评分标准（Rubric）检查结果；
- 涉及 UI 开发时，检查截图或录屏；
- 涉及代码变更时，审查 Diff、架构与改动范围；
- 关键操作始终由人类保留最终审批权。

#### 第四层：评分（Score）

评估整个工程体系（Harness），而不仅仅是最终回答：

- 工具选择；
- 工具入参；
- 操作顺序；
- 任务交接质量；
- 真实世界的执行结果；
- 成本与延迟；
- 多次重复运行的一致性；
- 修改模型、Prompt 或工具后的回归表现。

---

## 4. 工具设计

工具是模型与真实世界之间的契约，其对外暴露的接口应比底层服务更窄、更受控。

### 一个好工具应具备的特性

- 单一且清晰的职责；
- 严格的输入 Schema；
- 结构化的返回结果；
- 明确的错误类型；
- 最小权限原则（Least-privilege access）；
- 超时控制；
- 尽可能保证幂等性（Idempotency）；
- 链路追踪 ID（Trace ID）；
- 清晰区分只读操作与有副作用的操作。

示例：

```json
{
  "name": "create_refund",
  "description": "Creates a refund only after eligibility has been verified",
  "input_schema": {
    "type": "object",
    "required": ["order_id", "amount", "eligibility_token"],
    "properties": {
      "order_id": {"type": "string"},
      "amount": {"type": "number", "minimum": 0},
      "eligibility_token": {"type": "string"},
      "idempotency_key": {"type": "string"}
    },
    "additionalProperties": false
  },
  "side_effect": true,
  "requires_confirmation": true
}
```

避免设计宽泛的“万能”工具：

```text
manage_order(order_id, action, options)
```

优先设计职责单一的窄操作接口：

```text
get_order(order_id)
check_refund_eligibility(order_id)
preview_refund(order_id, amount)
create_refund(order_id, amount, eligibility_token, idempotency_key)
```

不要让模型自己计算精确退款金额、验证自身权限，或自行声称某项操作已成功——这些必须由代码完成。

---

## 5. 图工程（Graph Engineering）

图用于描述工作单元之间的流转与依赖关系：

- **节点（Node）**：函数、模型调用、Agent、等待状态或人工操作。
- **边（Edge）**：状态转移条件与数据契约。
- **状态（State）**：强类型的工作流状态对象。

### 最小图结构

```text
START
  │
  ▼
load_facts()          # 纯代码，不调用模型
  │
  ▼
reason_with_gemini()  # 模型推理
  │
  ▼
validate_output()     # 纯代码校验
  │
  ▼
END
```

### 扇出与扇入（Fan-out & Fan-in）

```text
                 ┌──► get_order ─────┐
START ── fanout ─┼──► get_payment ───┼──► join ──► policy_check
                 └──► get_history ───┘
```

相互独立的读取操作并发执行；汇聚节点（Join）等待所有必需分支完成，并将结果合并为一个强类型对象。

### 路由（Routing）

当候选项集合封闭且判断信号已存在于结构化数据中时，使用确定性路由：

```python
def route(case):
    if case.missing_fields:
        return "request_information"
    if case.requires_exception:
        return "human_review"
    if case.eligible:
        return "execute_action"
    return "reject"
```

当输入为开放式自然语言、普通规则无法可靠分类时，再使用 `Gemini Neon 4` 作为路由器，并在之后用白名单校验其选择的路由结果。

### 人机协同（Human in the Loop）

工作流必须支持持久化当前状态，并在人工做出决策后恢复执行：

```text
proposed_action
    │
    ▼
risk_check ── 高风险 ──► WAITING_FOR_APPROVAL
    │                            │
  低风险                          ▼
    │                      resume(event)
    └──────────────► execute_action
```

切勿只靠 Prompt 指令去“模拟等待审批”，必须在应用层真正暂停工作流。

---

## 6. 循环工程（Loop Engineering）

循环适用于有界、重复性且可客观验证的任务。

```text
计划（Plan）→ 执行（Act）→ 观察（Observe）→ 检查（Check）→ 改进（Improve）
                              ▲                               │
                              └───────────────────────────────┘
```

每个循环都必须具备：

- `max_iterations`（最大迭代次数）；
- `max_duration`（最大运行时长）；
- `max_tokens` 或 `max_cost`（最大 Token 或费用上限）；
- 可度量的成功条件；
- 允许执行的操作白名单；
- 连续失败熔断规则；
- 预算耗尽后的人工升级（Escalation）机制。

```python
def run_loop(task, budget, evaluator):
    state = create_state(task)

    for attempt in range(budget.max_iterations):
        proposal = gemini_neon_4.act(state)
        action = validate_action(proposal.action)
        observation = execute(action)
        score = evaluator.evaluate(task, observation)
        state.record(proposal, observation, score)

        if score.passed:
            return success(state)
        if state.cost >= budget.max_cost:
            break
        if state.repeated_failure_count >= 2:
            break

    return escalate_to_human(state)
```

### 四种常见的循环失效模式

1. **失控循环（Runaway loops）**：缺少停止规则，导致 Token 和费用持续燃烧。
2. **未经验证的自主运行（Unverified autonomy）**：Agent 在已被污染的同一上下文里给自己的工作打分。
3. **不可检验的目标（Uncheckable goals）**：类似“做得更好一点”这样没有客观完成标准的指令。
4. **复杂度过载（Excessive complexity）**：试图用单个循环一次性产出庞大且多模块的复杂成果。

**解决思路**：强制施加预算约束、引入独立评估器、定义客观验收标准，并将复杂任务拆解进图工作流中，仅在单个节点内部运行更小的局部循环。

---

## 7. Agent 团队与交接（Handoffs）

只有当一个专家角色具备以下独立属性时，拆分才有合理性：

- 专属指令；
- 专属工具集；
- 专属上下文；
- 明确的完成标准；
- 清晰的职责边界。

```text
协调者（Coordinator）
  ├── 物流专家（Shipping specialist）
  ├── 账单专家（Billing specialist）
  └── 政策专家（Policy specialist）
```

所有专家可以使用同一个底层模型，它们的角色差异来源于各自的指令、工具和上下文。

凡是能够用结构化数据进行交接的场景，都不要使用自由文本摘要：

```json
{
  "task_id": "case-123",
  "from": "shipping_agent",
  "to": "billing_agent",
  "status": "completed",
  "facts": {
    "carrier_status": "lost",
    "tracking_id": "TRK-42"
  },
  "evidence": ["carrier-api:response-991"],
  "uncertainties": [],
  "requested_next_action": "check_refund_eligibility"
}
```

重点评估两件事：

1. 任务是否被委派给了正确的专家？
2. 关键事实是否准确传递，且没有丢失用户在对话中的最新更新？

---

## 8. 上下文与技能（Context and Skills）

冗长的系统提示词很快会过时，并挤占真正有用的上下文空间。应采用**渐进式披露（Progressive Disclosure）**机制。

### 技能加载的三个阶段

1. **发现（Discovery）**：仅读取技能名称与简短描述。
2. **激活（Activation）**：任务匹配时，再加载主文件 `SKILL.md`。
3. **执行（Execution）**：仅在需要时按需加载配套脚本与参考文档。

```text
skills/
  refund-processing/
    SKILL.md
    references/
      policy.md
      error-codes.md
    scripts/
      validate_refund.py
```

技能元数据必须精确说明适用边界；其正文指令应清晰定义流程步骤、约束条件、校验方法以及终止条件。

用精简的仓库地图代替冗长的完整手册：

```markdown
# Repository map

- API: `src/api/`
- Domain rules: `src/domain/`
- Tool adapters: `src/tools/`
- Agent workflows: `src/agents/`
- Evals: `evals/`
- Commands: `docs/development.md`

Before editing, locate the nearest tests and read the relevant domain rule.
```

---

## 9. Agent 记忆架构

不要把所有类型的记忆都塞进同一个向量数据库。

| 记忆类型 | 示例 | 存储介质 | 检索方式 |
| :--- | :--- | :--- | :--- |
| 会话状态（Session state） | 当前目标、工具返回结果 | 运行时 / 会话存储 | 精确读取 |
| 结构化事实（Structured facts） | 订单、日期、订阅信息 | SQL / 事务型数据库 | 基于主键/条件查询 |
| 语义理解（Semantic understanding） | 稳定的用户偏好与行为模式 | 向量库 / 记忆库 | 相似度检索 |
| 原始产物（Raw artifacts） | 音频、视频、文件 | 对象存储 | 显式引用 |

### 写入规范

- 已确认的事实必须立即写入；
- 仅在信号足够强时才生成语义记忆；
- 将语义提取放在非延迟敏感的异步路径上执行；
- 不要将原始媒体文件自动当作记忆处理；
- 记录来源、时间、归属者、置信度及删除策略；
- 允许用户查看、纠正和删除自己的记忆。

### 会话生命周期

```text
会话开始（Session start）
  ├── 从 SQL 加载精确事实
  ├── 检索相关语义记忆
  └── 构建有界上下文

会话进行中（During session）
  ├── 同步写入已确认事实
  └── 异步排队进行语义提取

会话结束（Session end）
  ├── 提取可长期保留的认知
  ├── 去重 / 合并 / 过期清理
  └── 保存溯源信息与置信度
```

语义记忆数据结构示例：

```json
{
  "memory_id": "mem-123",
  "user_id": "user-42",
  "statement": "Prefers concise technical answers",
  "confidence": 0.86,
  "source_session_ids": ["session-7", "session-12"],
  "created_at": "...",
  "last_confirmed_at": "...",
  "expires_at": null,
  "sensitivity": "low"
}
```

---

## 10. 评估策略（Evaluation Strategy）

从两个层面评估 Agent：

1. **结果（Outcome）**：最终产出是否正确？
2. **轨迹（Trajectory）**：Agent 是否走了正确的步骤？

一段看起来很有说服力的文本回复，并不能证明外部操作真的执行成功了。

| 评估对象 | 评估方法 | 最适用场景 |
| :--- | :--- | :--- |
| 参考答案 | 精确匹配或语义比对器 | 存在标准答案的稳定任务 |
| 需求清单 | 规则检查器（Checker） | 存在多种合理方案的任务 |
| 精确事实与规则 | 确定性代码 | 日期、额度限制、Schema、权限 |
| 语义与质量 | LLM Judge（模型裁判） | 清晰度、完整性、评分标准符合度 |

优先使用确定性检查；仅在评判标准确实需要语义理解时，才引入模型裁判。

### 评估集覆盖范围

应包含以下用例类型：

- 正常成功用例；
- 边界值用例；
- 数据缺失或冲突场景；
- 工具不可用或故障场景；
- 重复触发有副作用的请求；
- 多轮对话中的需求变更；
- 提示词注入（Prompt Injection）攻击；
- 错误的任务交接；
- 延迟超标与预算耗尽；
- 用户中途取消或拒绝确认。

### 工具调用评估

重点验证：

- 是否选择了正确的工具；
- 参数是否完全准确；
- 是否遵守必经调用顺序；
- 是否存在多余的无效调用；
- 是否避免了重复副作用；
- 真实工具返回结果与最终回复是否一致。

对于财务操作和外部变更类工具，应使用 Mock 或沙箱环境进行评估。

### 评估“评估器”本身

在信任一个评估器之前，先用已标注样例对评估器进行测试：

- 已知正确的结果必须通过；
- 已知错误的结果必须不通过；
- 多种合理方案均能通过；
- 评估器不会替不完整的答案“脑补”补全；
- 面对不同措辞时，评分标准执行保持一致。

### 稳定性要求

单次跑通不能代表可靠。必须对关键用例进行多次重复运行并统计通过率。

```text
release gate（发布门禁）:
  critical_cases_pass_rate = 100%
  overall_pass_rate >= 95%
  side_effect_errors = 0
  p95_latency <= target
  mean_cost <= budget
```

---

## 11. CI/CD 与确定性门禁

先跑低成本的客观检查，再做语义评审：

```text
格式化（format）
→ 代码检查（lint）
→ 类型检查（typecheck）
→ 单元测试（unit tests）
→ 集成测试（integration tests）
→ 密钥扫描（secret scan）
→ 依赖扫描（dependency scan）
→ 策略检查（policy checks）
→ Agent 评估（agent evals）
→ 独立语义评审（independent semantic review）
→ 人工审批（human approval）
→ 部署上线（deploy）
```

### 防止 Agent 钻测试空子（Prevent Gaming the Tests）

- 新增测试必须先在旧实现上验证失败；
- 修改已有测试需要单独审批；
- 拦截意外的 `skip` 标记、被削弱的断言以及被禁用的 Linter 规则；
- 拦截测试覆盖率或测试用例数量下降；
- 强制要求锁文件（Lock files）并扫描新增依赖；
- 将门禁配置置于 Agent 的写权限范围之外；
- 通过重复运行测试排查不稳定性（Flakiness）。

当门禁失败时，直接向 Agent 返回原始诊断信号（规则 ID、文件路径、行号和断言错误）。达到重试上限后立即停止并升级给人工处理。

---

## 12. 可观测性（Observability）

每次运行都应产生足以支持排障与评估的完整链路追踪（Trace）。

最小事件集合：

```text
run_started
context_loaded
model_called
tool_requested
tool_validated
tool_completed
route_selected
approval_requested
approval_received
memory_written
evaluation_completed
run_completed / run_failed / run_escalated
```

必记字段：

- `run_id`、`trace_id` 与 `user_id`；
- 时间戳与耗时（Latency）；
- 模型版本、Prompt 版本与工具版本；
- 工具名称及脱敏后的参数；
- Token 用量与费用；
- 校验结果；
- 图状态流转记录；
- 停止原因。

严禁在日志中写入密钥或未脱敏的敏感数据。

---

## 13. 推荐项目目录结构

```text
agent-system/
  app/
    api/
    models/
    agents/
      coordinator.py
      specialists/
    workflows/
      main_graph.py
      state.py
      routes.py
    tools/
      read/
      write/
      schemas/
    memory/
      session.py
      structured.py
      semantic.py
    policies/
    reviewers/
    observability/
  skills/
  prompts/
    system.md
    reviewer.md
  evals/
    cases/
    rubrics/
    metrics/
    regression/
  tests/
  docs/
    architecture.md
    repository-map.md
    operations.md
```

---

## 14. Gemini Neon 4 系统提示词模板

提示词用于定义行为规范，而不是替代应用层的确定性控制。

```markdown
# Role（角色）

你是 Agent 系统中的推理组件。你只能通过提供的工具并在当前工作流约束下行动。

# Objective（目标）

基于已确认的事实，以最少且必要的操作步数达成用户目标。

# Rules（规则）

1. 严禁编造工具返回结果、外部事实或尚未完成的操作。
2. 发起工具调用前，先校验所有必填参数。
3. 在工具返回明确确认前，不得宣称操作已成功。
4. 若数据存在冲突，直接暴露冲突并请求决策。
5. 未获必需确认前，不得执行不可逆操作。
6. 一旦满足成功标准，立即停止。
7. 不得无限重复同一操作，应返回结构化的阻塞说明（blocker）。
8. 清晰区分事实、推断与假设。

# Output contract（输出契约）

返回 JSON：

{
  "status": "continue | done | needs_input | blocked",
  "reasoning_summary": "简要说明",
  "facts_used": [],
  "next_action": {
    "type": "tool | response | handoff",
    "name": "...",
    "arguments": {}
  },
  "uncertainties": [],
  "success_evidence": []
}
```

必须在应用层校验该 JSON，并拒绝任何未登记的未知操作。

---

## 15. 独立评审器（Independent Reviewer）提示词模板

```markdown
# Role（角色）

你是一名独立评审器。该结果并非由你产出，你不得为主 Agent 的决策辩护。

# Inputs（输入）

- 原始任务；
- 验收标准；
- 事实与证据；
- 工具调用轨迹；
- 最终产出结果。

# Review procedure（评审流程）

1. 逐项独立评估每一条验收标准。
2. 验证每一项结论是否均有证据支撑。
3. 识别遗漏的需求以及非预期的副作用。
4. 区分阻塞性缺陷（blocking defects）与优化建议。
5. 不要静默替主 Agent 修复结果。

# Output（输出）

{
  "verdict": "pass | fail | uncertain",
  "score": 0.0,
  "blocking_issues": [],
  "non_blocking_issues": [],
  "evidence_checked": [],
  "recommended_next_step": "accept | revise | human_review"
}
```

---

## 16. 实施路线图

### 阶段 1：基线搭建（Baseline）

- 单个 Agent；
- 2～5 个只读工具；
- 严格 Schema 校验；
- 全链路追踪；
- 步数与费用上限；
- 20～30 条评估用例。

### 阶段 2：安全写操作（Safe actions）

- 读写工具分离；
- 幂等键（Idempotency keys）；
- 策略检查；
- 副作用操作确认机制；
- 审计日志；
- 用于评估的 Mock 工具。

### 阶段 3：工作流编排（Workflow）

- 强类型状态管理；
- 确定性策略节点；
- 路由控制；
- 状态持久化与断点恢复；
- 人工审批接入；
- 独立读取任务并行化。

### 阶段 4：专业化分工（Specialization）

- 仅沿稳定的职责边界拆分 Agent；
- 结构化交接协议；
- 为专家 Agent 与协调者分别建立评估；
- 多 Agent 成本控制。

### 阶段 5：记忆体系（Memory）

- 会话状态；
- 结构化事实存储；
- 带溯源信息的语义记忆；
- 异步记忆提取；
- 面向用户的记忆查看与删除控制。

### 阶段 6：生产级加固（Production hardening）

- 确定性门禁；
- 独立评审器；
- CI 自动化评估；
- 金丝雀发布（Canary rollout）与回滚机制；
- 质量、成本与延迟监控；
- 将每一次线上事故沉淀为回归测试用例。

---

## 17. 反模式（Anti-patterns）

- 用一段巨型 Prompt 替代软件架构。
- 赋予模型执行任意操作的权限。
- 不校验工具的输入或输出。
- 让 Agent 在同一上下文里自己评审自己。
- 没有迭代次数、时长和费用预算的循环。
- 将目标定义为“把它做得更好”这类不可度量表述。
- 把所有记忆塞进同一个向量数据库。
- 有副作用的操作不带幂等键。
- 仅靠 Prompt 文本实现人工审批。
- 把一次成功的 Demo 当成可靠性的证明。
- 允许 Agent 修改测试代码与门禁配置。
- 默认通过“多加几个 Agent”来解决问题。
- 把有前后依赖的步骤强行并行化。
- 直接转发整段聊天记录，而不是结构化交接。
- 在没有外部生效证据的情况下宣称操作成功。

---

## 18. 生产上线检查清单

### 架构

- [ ] 每一次模型调用都有清晰的存在理由。
- [ ] 精确规则已由代码实现。
- [ ] 必经顺序已由工作流强制约束。
- [ ] 并行执行的操作确实相互独立。
- [ ] 每个 Agent 都有清晰的职责边界。

### 工具与安全

- [ ] 工具输入与输出均有严格 Schema。
- [ ] 读操作与写操作已分离。
- [ ] 副作用操作需要确认且具备幂等性。
- [ ] 权限校验在服务端强制执行。
- [ ] 密钥对模型不可见且不出现在日志中。
- [ ] Agent 无法修改自身所受的门禁规则。

### 循环

- [ ] 已配置迭代次数、时长、Token 与费用预算。
- [ ] 成功标准可被客观校验。
- [ ] 连续失败会触发熔断停止。
- [ ] 具备人工升级介入通道。

### 记忆

- [ ] 会话状态、精确事实、语义记忆与原始产物已分离存储。
- [ ] 记忆包含来源溯源与置信度。
- [ ] 语义提取不阻塞在线主链路。
- [ ] 支持过期时间（TTL）、纠错与删除。

### 评估

- [ ] 同时测试最终结果（Outcome）与执行轨迹（Trajectory）。
- [ ] 覆盖工具选择、入参与调用顺序。
- [ ] 包含多轮对话与任务交接用例。
- [ ] 评估器本身已用标注样例验证。
- [ ] 关键用例经过多次重复运行验证。
- [ ] 回归失败会阻断发布。

### 可观测性

- [ ] 每次运行均有完整 Trace。
- [ ] 记录模型、Prompt 与工具的版本号。
- [ ] 监控通过率、p95 延迟与费用。
- [ ] 每次线上事故均转化为回归用例。

---

## 19. 精炼行动口诀

```text
从单 Agent 起步。
为其配备窄接口工具。
把精确规则写进代码。
把必经步骤放进图工作流。
让独立步骤并行执行。
给每个循环设好预算与可度量目标。
把生成与评审彻底分离。
精确存储事实，语义存储理解。
同时评估最终结果与执行路径。
没有确定性门禁与回归评估，绝不上线。
```

---

## 20. 综合参考来源

本手册综合整理自以下 8 个视频的清洗字幕与本地转录文本，内容按主题进行了重组与改写，而非逐字转录：

1. [Graph Engineering with ADK](https://youtu.be/Mzr7byMFy_4)
2. [Why everyone is talking about graphs in AI (and when to skip them)](https://youtu.be/2sS9XS-Fw90)
3. [4 ways loop engineering fails (and how to fix them)](https://youtu.be/ruNekO9De8E)
4. [Building a custom evaluation for your agent](https://youtu.be/GatM9XV0gOw)
5. [3 ways to design your agentic system](https://youtu.be/czosBPhFnDI)
6. [AI Agent Memory Architecture](https://youtu.be/8C4bh59FtsI)
7. [How Google engineers build AI agents in production](https://youtu.be/BKVDdL1InsA)
8. [AI agent design patterns](https://youtu.be/GDm_uH6VxPY)
