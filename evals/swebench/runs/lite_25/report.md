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
