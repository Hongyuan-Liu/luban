# SWE-bench Lite 对比评测报告（smoke_2）

- **生成时间（UTC）**：`2026-11-25T02:13:46.442125+00:00`
- **数据集**：`princeton-nlp/SWE-bench_Lite`（`split=test`，抽样种子 `20261125`，共 **2** 题）
- **底座模型**：`mimo-v2.6-pro`（`base_url=https://token-plan-cn.xiaomimimo.com/v1`，`temperature=0.0`，单题超时 `360s`）
- **评测方式**：官方 `swebench.harness.run_evaluation` Docker 容器全链路验证（`FAIL_TO_PASS` + `PASS_TO_PASS`）

---

## 1. 核心指标总览

| 指标 | hermes_orig | deepagents_hermes |
| --- | --- | --- |
| 官方 Resolved 解决数 | **0 / 2** | **0 / 2** |
| 官方解决率（Pass@1） | **0.0%** | **0.0%** |
| 产出非空补丁数 | 1 / 2 | 1 / 2 |
| 超时题数 | 1 | 1 |
| 平均单题耗时（s） | 268.3s | 233.96s |
| 中位单题耗时（s） | 268.3s | 233.96s |
| 总耗时（s） | 536.6s | 467.92s |
| 总输入 Tokens | 71,997 | 0 |
| 总输出 Tokens | 13,732 | 0 |
| 缓存命中 Tokens（命中率） | 363,776 (505.27%) | 0 (0.0%) |
| 工具调用总次数 | 26 | 0 |

## 2. 按仓库分层解决率

| 仓库 | 题数 | hermes_orig | deepagents_hermes |
| --- | --- | --- | --- |
| `mwaskom/seaborn` | 2 | 0 / 2 | 0 / 2 |

## 3. 逐题明细对照

| Instance ID | 仓库 | hermes_orig（结果 / 耗时 / 补丁） | deepagents_hermes（结果 / 耗时 / 补丁） |
| --- | --- | --- | --- |
| `mwaskom__seaborn-3010` | `mwaskom/seaborn` | ❌ Failed · 176.56s · 385B | ❌ Failed · 107.83s · 385B |
| `mwaskom__seaborn-3407` | `mwaskom/seaborn` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.09s · 0B |
