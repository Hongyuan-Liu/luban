# SWE-bench Lite 对比评测报告（retest_6）

- **生成时间（UTC）**：`2026-11-25T08:55:22.608328+00:00`
- **数据集**：`princeton-nlp/SWE-bench_Lite`（`split=test`，抽样种子 `20261125`，共 **6** 题）
- **底座模型**：`mimo-v2.6-pro`（`base_url=https://token-plan-cn.xiaomimimo.com/v1`，`temperature=0.0`，单题超时 `360s`）
- **评测方式**：官方 `swebench.harness.run_evaluation` Docker 容器全链路验证（`FAIL_TO_PASS` + `PASS_TO_PASS`）

---

## 1. 核心指标总览

| 指标 | deepagents_hermes |
| --- | --- |
| 官方 Resolved 解决数 | **1 / 6** |
| 官方解决率（Pass@1） | **16.67%** |
| 产出非空补丁数 | 1 / 6 |
| 超时题数 | 6 |
| 平均单题耗时（s） | 360.03s |
| 中位单题耗时（s） | 360.03s |
| 总耗时（s） | 2160.19s |
| 总输入 Tokens | 1,213,902 |
| 总输出 Tokens | 82,813 |
| 缓存命中 Tokens（命中率） | 1,053,824 (86.81%) |
| 工具调用总次数 | 136 |

## 2. 按仓库分层解决率

| 仓库 | 题数 | deepagents_hermes |
| --- | --- | --- |
| `django/django` | 1 | 0 / 1 |
| `pallets/flask` | 1 | 0 / 1 |
| `psf/requests` | 2 | 0 / 2 |
| `pytest-dev/pytest` | 1 | 1 / 1 |
| `sphinx-doc/sphinx` | 1 | 0 / 1 |

## 3. 逐题明细对照

| Instance ID | 仓库 | deepagents_hermes（结果 / 耗时 / 补丁） |
| --- | --- | --- |
| `django__django-15400` | `django/django` | ⏱️ Timeout · 360.03s · 0B |
| `pallets__flask-4045` | `pallets/flask` | ⏱️ Timeout · 360.03s · 0B |
| `psf__requests-2148` | `psf/requests` | ⏱️ Timeout · 360.05s · 0B |
| `psf__requests-2674` | `psf/requests` | ⏱️ Timeout · 360.03s · 0B |
| `pytest-dev__pytest-5221` | `pytest-dev/pytest` | ✅ Resolved · 360.02s · 1035B |
| `sphinx-doc__sphinx-10325` | `sphinx-doc/sphinx` | ⏱️ Timeout · 360.03s · 0B |
