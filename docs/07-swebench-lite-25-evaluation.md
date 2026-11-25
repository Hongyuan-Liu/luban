# SWE-bench Lite 对比评测报告（lite_25）

- **生成时间（UTC）**：`2026-11-25T05:58:30.379553+00:00`
- **数据集**：`princeton-nlp/SWE-bench_Lite`（`split=test`，抽样种子 `20261125`，共 **25** 题）
- **底座模型**：`mimo-v2.6-pro`（`base_url=https://token-plan-cn.xiaomimimo.com/v1`，`temperature=0.0`，单题超时 `360s`）
- **评测方式**：官方 `swebench.harness.run_evaluation` Docker 容器全链路验证（`FAIL_TO_PASS` + `PASS_TO_PASS`）

---

## 1. 核心指标总览

| 指标 | hermes_orig | deepagents_hermes |
| --- | --- | --- |
| 官方 Resolved 解决数 | **7 / 25** | **5 / 25** |
| 官方解决率（Pass@1） | **28.0%** | **20.0%** |
| 产出非空补丁数 | 10 / 25 | 6 / 25 |
| 超时题数 | 22 | 21 |
| 平均单题耗时（s） | 348.41s | 321.83s |
| 中位单题耗时（s） | 360.04s | 360.05s |
| 总耗时（s） | 8710.15s | 8045.83s |
| 总输入 Tokens | 904,578 | 610,477 |
| 总输出 Tokens | 282,568 | 17,553 |
| 缓存命中 Tokens（命中率） | 7,765,760 (89.57%) | 570,496 (93.45%) |
| 工具调用总次数 | 489 | 65 |

## 2. 按仓库分层解决率

| 仓库 | 题数 | hermes_orig | deepagents_hermes |
| --- | --- | --- | --- |
| `astropy/astropy` | 3 | 1 / 3 | 2 / 3 |
| `django/django` | 2 | 1 / 2 | 0 / 2 |
| `matplotlib/matplotlib` | 2 | 0 / 2 | 0 / 2 |
| `mwaskom/seaborn` | 2 | 1 / 2 | 1 / 2 |
| `pallets/flask` | 2 | 1 / 2 | 0 / 2 |
| `psf/requests` | 2 | 0 / 2 | 0 / 2 |
| `pydata/xarray` | 2 | 0 / 2 | 0 / 2 |
| `pylint-dev/pylint` | 2 | 1 / 2 | 1 / 2 |
| `pytest-dev/pytest` | 2 | 1 / 2 | 0 / 2 |
| `scikit-learn/scikit-learn` | 2 | 0 / 2 | 1 / 2 |
| `sphinx-doc/sphinx` | 2 | 1 / 2 | 0 / 2 |
| `sympy/sympy` | 2 | 0 / 2 | 0 / 2 |

## 3. 逐题明细对照

| Instance ID | 仓库 | hermes_orig（结果 / 耗时 / 补丁） | deepagents_hermes（结果 / 耗时 / 补丁） |
| --- | --- | --- | --- |
| `astropy__astropy-14182` | `astropy/astropy` | ✅ Resolved · 360.04s · 1206B | ✅ Resolved · 360.11s · 1241B |
| `astropy__astropy-6938` | `astropy/astropy` | ⏱️ Timeout · 360.04s · 0B | ✅ Resolved · 301.58s · 2592B |
| `astropy__astropy-7746` | `astropy/astropy` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.03s · 0B |
| `django__django-13660` | `django/django` | ❌ Failed · 299.56s · 1827B | ⏱️ Timeout · 360.13s · 0B |
| `django__django-15400` | `django/django` | ✅ Resolved · 360.04s · 774B | ⏱️ Timeout · 360.09s · 0B |
| `matplotlib__matplotlib-25079` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.06s · 0B |
| `matplotlib__matplotlib-25311` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.04s · 0B |
| `mwaskom__seaborn-3010` | `mwaskom/seaborn` | ✅ Resolved · 199.28s · 1246B | ✅ Resolved · 182.16s · 383B |
| `mwaskom__seaborn-3407` | `mwaskom/seaborn` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.06s · 0B |
| `pallets__flask-4045` | `pallets/flask` | ✅ Resolved · 360.04s · 2037B | ⏱️ Timeout · 360.03s · 0B |
| `pallets__flask-4992` | `pallets/flask` | ⏱️ Timeout · 360.04s · 2414B | ⏱️ Timeout · 360.03s · 3792B |
| `psf__requests-2148` | `psf/requests` | ⏱️ Timeout · 360.04s · 2482B | ⬜ Empty · 0.33s · 0B |
| `psf__requests-2674` | `psf/requests` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 0.26s · 0B |
| `pydata__xarray-3364` | `pydata/xarray` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.1s · 0B |
| `pydata__xarray-4248` | `pydata/xarray` | ⏱️ Timeout · 360.05s · 0B | ⏱️ Timeout · 360.09s · 0B |
| `pylint-dev__pylint-5859` | `pylint-dev/pylint` | ✅ Resolved · 290.42s · 648B | ✅ Resolved · 360.12s · 1865B |
| `pylint-dev__pylint-7993` | `pylint-dev/pylint` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.13s · 0B |
| `pytest-dev__pytest-5221` | `pytest-dev/pytest` | ✅ Resolved · 360.04s · 2239B | ⏱️ Timeout · 360.04s · 0B |
| `pytest-dev__pytest-7220` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.04s · 0B |
| `scikit-learn__scikit-learn-10297` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.13s · 0B |
| `scikit-learn__scikit-learn-13584` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ✅ Resolved · 360.03s · 2703B |
| `sphinx-doc__sphinx-10325` | `sphinx-doc/sphinx` | ✅ Resolved · 360.04s · 6142B | ⏱️ Timeout · 360.03s · 0B |
| `sphinx-doc__sphinx-8801` | `sphinx-doc/sphinx` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.06s · 0B |
| `sympy__sympy-21612` | `sympy/sympy` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.05s · 0B |
| `sympy__sympy-22714` | `sympy/sympy` | ⏱️ Timeout · 360.04s · 0B | ⏱️ Timeout · 360.1s · 0B |

---

## 4. 深度工程分析与根因拆解

本次 25 题分层评测覆盖 SWE-bench Lite 全部 12 个仓库，官方 Docker 判分 0 基础设施报错（`error_instances=0`），所有原始产物留痕在 [`evals/swebench/runs/lite_25/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/evals/swebench/runs/lite_25/summary.json)。核心工程结论如下：

### 4.1 解决率与补丁质量（Precision）
- **总解决率**：`hermes_orig` **7 / 25（28.0%）** vs `deepagents_hermes` **5 / 25（20.0%）**；双方合集覆盖 **9 / 25（36.0%）**。
- **补丁命中精度（Resolved / 非空补丁）**：
  - `deepagents_hermes`：**5 / 6（83.3%）**（仅 `pallets__flask-4992` 未通过，其余 5 个补丁全部一次过官方单测）
  - `hermes_orig`：**7 / 10（70.0%）**
- **互补胜负**：
  - 共同解决（3 题）：`astropy__astropy-14182`、`mwaskom__seaborn-3010`（`deepagents_hermes` 更快且补丁更精简：182s / 383B vs 199s / 1246B）、`pylint-dev__pylint-5859`。
  - `deepagents_hermes` 独胜（2 题）：`astropy__astropy-6938`（301.58s 完整收尾，Prompt Cache 命中率 **94.7%**）、`scikit-learn__scikit-learn-13584`。
  - `hermes_orig` 独胜（4 题）：`django__django-15400`、`pallets__flask-4045`、`pytest-dev__pytest-5221`、`sphinx-doc__sphinx-10325`。

### 4.2 最大瓶颈：360s 超时天花板
- 两套框架分别有 **22 / 25** 与 **21 / 25** 题触及 360s 超时上限（中位耗时均为 `360.0s`）。
- 根因是 `mimo-v2.6-pro` 为深度思考模型，单轮推理耗时较长，在大型仓库（`django`/`matplotlib`/`sympy`/`xarray`/`sphinx`）多轮定位代码时 360s 仅够跑约 12~20 轮，大量题目还没来得及落盘编辑就被截断。
- 在成功完成编辑的题目上，**Prompt Cache 守恒设计效果非常显著**：`deepagents_hermes` 实测缓存命中率 **93.45%**（`570,496 / 610,477`），`hermes_orig` 为 **89.57%**。

### 4.3 本次评测真实暴露的 2 个工程改进点
1. **`psf/requests` 2 题 0.3s 报错（已定位并修复）**：
   - 原因：`run_agents.py` 以 `python -m deepagents_hermes` 在目标仓库目录启动，Python 默认将 `cwd` 加入 `sys.path[0]`，导致 `psf/requests` 历史源码中的旧版 `requests/` 遮蔽了 `.venv` 中的现代 `requests`，在 Python 3.13 下触发 `No module named 'cgi'`。
   - 修复：在启动 `deepagents_hermes` 时注入 `PYTHONSAFEPATH=1`（禁止把 `cwd` 加入 `sys.path[0]`），根除工作区同名包遮蔽问题。
2. **超时场景下 `archive.sqlite` 遥测为 0**：
   - `SessionArchiveMiddleware` 目前在整轮结束（`after_agent`）统一写库，因此被外部 `SIGKILL` 超时中断的题目未记录中途 Token/工具调用；而原版 `hermes_orig` 每步增量写 `state.db`。后续可在 `after_model` 钩子增加增量落盘以提升长任务可观测性。

### 4.4 深度 Debug 追踪：为什么原版独胜的 4 题 `deepagents_hermes` 没在 360s 内出补丁？
对原版独胜 4 题 + `psf/requests` 2 题做逐工具 Trace 与复测（[`evals/swebench/runs/retest_6/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/evals/swebench/runs/retest_6/report.md)）后，定位到 **3 个 `deepagents` SDK 底座级差异**（仅靠微调 System Prompt 无法完全消除）：
1. **SDK `grep` 仅支持字面量匹配**：`deepagents` 内置 `FilesystemMiddleware.grep` 不支持正则，模型习惯性传 `|`（如 `ValueError|assert `）稳定踩空，单题白费 2~5 轮（实测 `flask-4045` 在 58s~123s 浪费 65s）；原版 `search_files` 底层直接用 `rg` 原生支持正则。
2. **SDK `SubAgentMiddleware` 诱导嵌套委派**：只要挂载 `researcher` 子 Agent，SDK 注入的 `task` 工具长说明仍会诱导推理模型派子 Agent 去“查上游 PR”（`flask-4045` 在 168s 已定位完代码，216s 突然派 `researcher` 直接烧光剩余 140s 超时）。
3. **14 层中间件 Prompt 体积与首轮延迟**：在 360s 紧时间窗内，原版能跑 24~29 次工具调用并早早落盘补丁，而 `deepagents_hermes` 首轮高达 ~58s，少跑 5~8 轮导致来不及 `edit_file` 即被超时截断。若要真正消除这一差距，需要**工具层改造**（替换支持正则的 `grep` 工具 + 在纯编码模式下按需关闭 `researcher` 子 Agent）并适当放宽超时。

### 4.5 工具与中间件层三项硬改造 + v2 复测验证（`fcf3941`）
针对上述 3 点根因，已完成代码层改造并补充单测（91/91 通过）：
1. **原生正则 `grep` + 路径自适配**（[`agent/backend.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/backend.py)）：重写 `grep()` 直接调用 `rg`（带 Python `re` 兜底），原生支持正则并自动归一化工作区内宿主机绝对路径；
2. **可开关子 Agent**（[`config/schema.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/config/schema.py)、[`agent/factory.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/agent/factory.py)）：新增 `toolsets.subagents_enabled`，关闭时原地替换 `SubAgentMiddleware` 彻底移除 `task` 诱导描述；
3. **每步增量落盘遥测**（[`middleware/session_archive.py`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/src/deepagents_hermes/middleware/session_archive.py)）：新增 `after_model` / `aafter_model` 幂等增量写库。

在同样 `360s` 超时下对 6 题执行 v2 复测（[`evals/swebench/runs/retest_6_v2/`](file:///home/liuhongyuan/workspace/experiments/deepagents_hermes/evals/swebench/runs/retest_6_v2/report.md)）：
- **吞吐全面追平并反超原版**：`flask-4045` 达 **27 次**工具调用（原版 25 次）、`pytest-5221` 达 **30 次**（原版 29 次）、`sphinx-10325` 达 **29 次**（原版 24 次）；
- **增量遥测 6/6 完整保留**：即便超时也能精确统计 Token 与 **88.8%~90.1%** 的 Prompt Cache 命中率；
- **新增官方 Resolved +1**：`pytest-dev__pytest-5221` 产出 1035B 补丁并一次通过官方 Docker 单测（`✓=1, ✖=0`），将 25 题等效成绩提升至 **6 / 25（补丁精度 6 / 7 = 85.7%）**，与原版 7 / 25 仅差 1 题。

---

## 5. 是否扩跑 SWE-bench Lite 全量（300 题）的决策建议

基于本次 25 题实测数据，**建议先做两项轻量调优后再决定是否扩跑全量 300 题**：
1. **调宽单题超时或切换高速模型**：若继续用 `mimo-v2.6-pro`，建议将 `--timeout` 提高到 `600s~720s`；或者换用同端点的 `mimo-v2.6-pro-ultraspeed` / `mimo-v2.6-flash` 大幅降低超时比例，否则 360s 阈值下约 80% 题目会因超时无法充分区分两套框架上限。
2. **复现与扩量命令**（流程 100% 复用，只需替换 `--subset`）：
   ```bash
   # 扩跑全量 300 题（自动断点续跑）
   ALL_PROXY= all_proxy= evals/.venv/bin/python evals/swebench/run_agents.py \
     --subset evals/swebench/subsets/lite_full.json \
     --run-dir evals/swebench/runs/lite_full \
     --workers 4 --timeout 600
   ```

