# SWE-bench Lite 对比评测报告（lite_full）

- **生成时间（UTC）**：`2026-11-25T22:26:22.196557+00:00`
- **数据集**：`princeton-nlp/SWE-bench_Lite`（`split=test`，抽样种子 `20261125`，共 **300** 题）
- **底座模型**：`mimo-v2.6-flash`（`base_url=https://token-plan-cn.xiaomimimo.com/v1`，`temperature=0.0`，单题超时 `360s`）
- **评测方式**：官方 `swebench.harness.run_evaluation` Docker 容器全链路验证（`FAIL_TO_PASS` + `PASS_TO_PASS`）

---

## 1. 核心指标总览

| 指标 | hermes_orig | deepagents_hermes |
| --- | --- | --- |
| 官方 Resolved 解决数 | **74 / 300** | **0 / 300** |
| 官方解决率（Pass@1） | **24.67%** | **0.0%** |
| 产出非空补丁数 | 80 / 300 | 0 / 300 |
| 超时题数 | 206 | 0 |
| 平均单题耗时（s） | 259.85s | 10.01s |
| 中位单题耗时（s） | 360.03s | 9.6s |
| 总耗时（s） | 77956.4s | 3001.72s |
| 总输入 Tokens | 8,200,868 | 0 |
| 总输出 Tokens | 1,756,800 | 0 |
| 缓存命中 Tokens（命中率） | 65,410,688 (88.86%) | 0 (0.0%) |
| 工具调用总次数 | 3,971 | 0 |

## 2. 按仓库分层解决率

| 仓库 | 题数 | hermes_orig | deepagents_hermes |
| --- | --- | --- | --- |
| `astropy/astropy` | 6 | 1 / 6 | 0 / 6 |
| `django/django` | 114 | 47 / 114 | 0 / 114 |
| `matplotlib/matplotlib` | 23 | 7 / 23 | 0 / 23 |
| `mwaskom/seaborn` | 4 | 1 / 4 | 0 / 4 |
| `pallets/flask` | 3 | 2 / 3 | 0 / 3 |
| `psf/requests` | 6 | 1 / 6 | 0 / 6 |
| `pydata/xarray` | 5 | 2 / 5 | 0 / 5 |
| `pylint-dev/pylint` | 6 | 2 / 6 | 0 / 6 |
| `pytest-dev/pytest` | 17 | 5 / 17 | 0 / 17 |
| `scikit-learn/scikit-learn` | 23 | 6 / 23 | 0 / 23 |
| `sphinx-doc/sphinx` | 16 | 0 / 16 | 0 / 16 |
| `sympy/sympy` | 77 | 0 / 77 | 0 / 77 |

## 3. 逐题明细对照

| Instance ID | 仓库 | hermes_orig（结果 / 耗时 / 补丁） | deepagents_hermes（结果 / 耗时 / 补丁） |
| --- | --- | --- | --- |
| `astropy__astropy-12907` | `astropy/astropy` | ⏱️ Timeout · 360.07s · 0B | ⬜ Empty · 10.66s · 0B |
| `astropy__astropy-14182` | `astropy/astropy` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.72s · 0B |
| `astropy__astropy-14365` | `astropy/astropy` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.66s · 0B |
| `astropy__astropy-14995` | `astropy/astropy` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 11.95s · 0B |
| `astropy__astropy-6938` | `astropy/astropy` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 10.06s · 0B |
| `astropy__astropy-7746` | `astropy/astropy` | ✅ Resolved · 360.04s · 2149B | ⬜ Empty · 9.98s · 0B |
| `django__django-10914` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.36s · 0B |
| `django__django-10924` | `django/django` | ✅ Resolved · 360.05s · 1962B | ⬜ Empty · 9.57s · 0B |
| `django__django-11001` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 13.36s · 0B |
| `django__django-11019` | `django/django` | ⏱️ Timeout · 360.02s · 0B | ⬜ Empty · 10.0s · 0B |
| `django__django-11039` | `django/django` | ✅ Resolved · 360.04s · 2251B | ⬜ Empty · 10.82s · 0B |
| `django__django-11049` | `django/django` | ✅ Resolved · 360.03s · 1126B | ⬜ Empty · 9.94s · 0B |
| `django__django-11099` | `django/django` | ✅ Resolved · 360.04s · 895B | ⬜ Empty · 12.01s · 0B |
| `django__django-11133` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 8.71s · 0B |
| `django__django-11179` | `django/django` | ✅ Resolved · 360.04s · 608B | ⬜ Empty · 8.77s · 0B |
| `django__django-11283` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 13.2s · 0B |
| `django__django-11422` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.19s · 0B |
| `django__django-11564` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.2s · 0B |
| `django__django-11583` | `django/django` | ✅ Resolved · 360.04s · 2064B | ⬜ Empty · 10.87s · 0B |
| `django__django-11620` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 10.44s · 0B |
| `django__django-11630` | `django/django` | ✅ Resolved · 360.04s · 6115B | ⬜ Empty · 12.09s · 0B |
| `django__django-11742` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.95s · 0B |
| `django__django-11797` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 7.82s · 0B |
| `django__django-11815` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 10.19s · 0B |
| `django__django-11848` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 11.11s · 0B |
| `django__django-11905` | `django/django` | ✅ Resolved · 360.02s · 2823B | ⬜ Empty · 8.18s · 0B |
| `django__django-11910` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.01s · 0B |
| `django__django-11964` | `django/django` | ⏱️ Timeout · 360.02s · 0B | ⬜ Empty · 8.8s · 0B |
| `django__django-11999` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.18s · 0B |
| `django__django-12113` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 10.47s · 0B |
| `django__django-12125` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.9s · 0B |
| `django__django-12184` | `django/django` | ⏱️ Timeout · 360.05s · 0B | ⬜ Empty · 16.76s · 0B |
| `django__django-12284` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 7.94s · 0B |
| `django__django-12286` | `django/django` | ✅ Resolved · 360.04s · 1678B | ⬜ Empty · 12.0s · 0B |
| `django__django-12308` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 13.43s · 0B |
| `django__django-12453` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.06s · 0B |
| `django__django-12470` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.1s · 0B |
| `django__django-12497` | `django/django` | ✅ Resolved · 360.04s · 2107B | ⬜ Empty · 9.74s · 0B |
| `django__django-12589` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.5s · 0B |
| `django__django-12700` | `django/django` | ✅ Resolved · 360.03s · 2662B | ⬜ Empty · 7.78s · 0B |
| `django__django-12708` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.79s · 0B |
| `django__django-12747` | `django/django` | ✅ Resolved · 360.04s · 1543B | ⬜ Empty · 9.25s · 0B |
| `django__django-12856` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.31s · 0B |
| `django__django-12908` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.41s · 0B |
| `django__django-12915` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.73s · 0B |
| `django__django-12983` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.14s · 0B |
| `django__django-13028` | `django/django` | ✅ Resolved · 360.04s · 3402B | ⬜ Empty · 8.24s · 0B |
| `django__django-13033` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.76s · 0B |
| `django__django-13158` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 12.15s · 0B |
| `django__django-13220` | `django/django` | ✅ Resolved · 360.04s · 12636B | ⬜ Empty · 9.83s · 0B |
| `django__django-13230` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.75s · 0B |
| `django__django-13265` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 11.73s · 0B |
| `django__django-13315` | `django/django` | ✅ Resolved · 360.04s · 4946B | ⬜ Empty · 9.15s · 0B |
| `django__django-13321` | `django/django` | ✅ Resolved · 360.04s · 2724B | ⬜ Empty · 9.2s · 0B |
| `django__django-13401` | `django/django` | ✅ Resolved · 360.04s · 2632B | ⬜ Empty · 7.58s · 0B |
| `django__django-13447` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.63s · 0B |
| `django__django-13448` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 11.15s · 0B |
| `django__django-13551` | `django/django` | ⏱️ Timeout · 360.04s · 2168B | ⬜ Empty · 10.98s · 0B |
| `django__django-13590` | `django/django` | ✅ Resolved · 360.04s · 819B | ⬜ Empty · 8.33s · 0B |
| `django__django-13658` | `django/django` | ✅ Resolved · 360.04s · 890B | ⬜ Empty · 8.15s · 0B |
| `django__django-13660` | `django/django` | ✅ Resolved · 360.04s · 925B | ⬜ Empty · 10.03s · 0B |
| `django__django-13710` | `django/django` | ✅ Resolved · 360.03s · 966B | ⬜ Empty · 11.35s · 0B |
| `django__django-13757` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 12.19s · 0B |
| `django__django-13768` | `django/django` | ✅ Resolved · 360.04s · 3090B | ⬜ Empty · 10.64s · 0B |
| `django__django-13925` | `django/django` | ⏱️ Timeout · 360.02s · 0B | ⬜ Empty · 9.93s · 0B |
| `django__django-13933` | `django/django` | ✅ Resolved · 360.02s · 3372B | ⬜ Empty · 9.51s · 0B |
| `django__django-13964` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.83s · 0B |
| `django__django-14016` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.78s · 0B |
| `django__django-14017` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.08s · 0B |
| `django__django-14155` | `django/django` | ✅ Resolved · 360.04s · 970B | ⬜ Empty · 8.1s · 0B |
| `django__django-14238` | `django/django` | ✅ Resolved · 360.06s · 645B | ⬜ Empty · 8.63s · 0B |
| `django__django-14382` | `django/django` | ✅ Resolved · 360.03s · 1572B | ⬜ Empty · 9.83s · 0B |
| `django__django-14411` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.01s · 0B |
| `django__django-14534` | `django/django` | ✅ Resolved · 360.04s · 2083B | ⬜ Empty · 9.63s · 0B |
| `django__django-14580` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.42s · 0B |
| `django__django-14608` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 7.8s · 0B |
| `django__django-14667` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 8.99s · 0B |
| `django__django-14672` | `django/django` | ✅ Resolved · 360.04s · 506B | ⬜ Empty · 9.91s · 0B |
| `django__django-14730` | `django/django` | ✅ Resolved · 360.04s · 4713B | ⬜ Empty · 9.85s · 0B |
| `django__django-14752` | `django/django` | ✅ Resolved · 360.03s · 978B | ⬜ Empty · 8.95s · 0B |
| `django__django-14787` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 8.54s · 0B |
| `django__django-14855` | `django/django` | ✅ Resolved · 360.03s · 692B | ⬜ Empty · 8.58s · 0B |
| `django__django-14915` | `django/django` | ✅ Resolved · 360.04s · 1623B | ⬜ Empty · 9.14s · 0B |
| `django__django-14997` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.15s · 0B |
| `django__django-14999` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 8.41s · 0B |
| `django__django-15061` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.04s · 0B |
| `django__django-15202` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 11.43s · 0B |
| `django__django-15213` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 12.15s · 0B |
| `django__django-15252` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 12.81s · 0B |
| `django__django-15320` | `django/django` | ⏱️ Timeout · 360.02s · 0B | ⬜ Empty · 8.68s · 0B |
| `django__django-15347` | `django/django` | ✅ Resolved · 325.17s · 1967B | ⬜ Empty · 9.76s · 0B |
| `django__django-15388` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 11.16s · 0B |
| `django__django-15400` | `django/django` | ✅ Resolved · 360.04s · 1576B | ⬜ Empty · 9.83s · 0B |
| `django__django-15498` | `django/django` | ✅ Resolved · 360.04s · 1323B | ⬜ Empty · 10.04s · 0B |
| `django__django-15695` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.72s · 0B |
| `django__django-15738` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.2s · 0B |
| `django__django-15781` | `django/django` | ✅ Resolved · 360.03s · 1811B | ⬜ Empty · 8.99s · 0B |
| `django__django-15789` | `django/django` | ✅ Resolved · 360.03s · 3569B | ⬜ Empty · 7.54s · 0B |
| `django__django-15790` | `django/django` | ✅ Resolved · 360.04s · 1864B | ⬜ Empty · 13.03s · 0B |
| `django__django-15814` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 7.73s · 0B |
| `django__django-15819` | `django/django` | ✅ Resolved · 360.04s · 3004B | ⬜ Empty · 8.45s · 0B |
| `django__django-15851` | `django/django` | ✅ Resolved · 360.05s · 1147B | ⬜ Empty · 15.18s · 0B |
| `django__django-15902` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 10.33s · 0B |
| `django__django-15996` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 7.63s · 0B |
| `django__django-16041` | `django/django` | ✅ Resolved · 360.04s · 935B | ⬜ Empty · 12.41s · 0B |
| `django__django-16046` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.91s · 0B |
| `django__django-16139` | `django/django` | ✅ Resolved · 360.03s · 729B | ⬜ Empty · 8.32s · 0B |
| `django__django-16229` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 7.64s · 0B |
| `django__django-16255` | `django/django` | ⏱️ Timeout · 360.03s · 2286B | ⬜ Empty · 9.34s · 0B |
| `django__django-16379` | `django/django` | ✅ Resolved · 327.33s · 696B | ⬜ Empty · 8.51s · 0B |
| `django__django-16400` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.09s · 0B |
| `django__django-16408` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.41s · 0B |
| `django__django-16527` | `django/django` | ✅ Resolved · 360.04s · 543B | ⬜ Empty · 8.42s · 0B |
| `django__django-16595` | `django/django` | ⏱️ Timeout · 360.02s · 0B | ⬜ Empty · 12.31s · 0B |
| `django__django-16816` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 12.73s · 0B |
| `django__django-16820` | `django/django` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 11.91s · 0B |
| `django__django-16873` | `django/django` | ✅ Resolved · 360.04s · 591B | ⬜ Empty · 9.08s · 0B |
| `django__django-16910` | `django/django` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.27s · 0B |
| `django__django-17051` | `django/django` | ✅ Resolved · 360.06s · 7651B | ⬜ Empty · 9.12s · 0B |
| `django__django-17087` | `django/django` | ✅ Resolved · 360.1s · 1927B | ⬜ Empty · 10.12s · 0B |
| `matplotlib__matplotlib-18869` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.05s · 0B | ⬜ Empty · 8.45s · 0B |
| `matplotlib__matplotlib-22711` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 8.78s · 0B |
| `matplotlib__matplotlib-22835` | `matplotlib/matplotlib` | ✅ Resolved · 360.03s · 1655B | ⬜ Empty · 20.58s · 0B |
| `matplotlib__matplotlib-23299` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.09s · 0B |
| `matplotlib__matplotlib-23314` | `matplotlib/matplotlib` | ✅ Resolved · 360.04s · 432B | ⬜ Empty · 10.7s · 0B |
| `matplotlib__matplotlib-23476` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 10.56s · 0B |
| `matplotlib__matplotlib-23562` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.91s · 0B |
| `matplotlib__matplotlib-23563` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.47s · 0B |
| `matplotlib__matplotlib-23913` | `matplotlib/matplotlib` | ✅ Resolved · 360.03s · 2126B | ⬜ Empty · 10.82s · 0B |
| `matplotlib__matplotlib-23964` | `matplotlib/matplotlib` | ✅ Resolved · 360.02s · 1507B | ⬜ Empty · 9.23s · 0B |
| `matplotlib__matplotlib-23987` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.55s · 0B |
| `matplotlib__matplotlib-24149` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.13s · 0B |
| `matplotlib__matplotlib-24265` | `matplotlib/matplotlib` | ✅ Resolved · 360.04s · 4077B | ⬜ Empty · 10.59s · 0B |
| `matplotlib__matplotlib-24334` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.23s · 0B |
| `matplotlib__matplotlib-24970` | `matplotlib/matplotlib` | ✅ Resolved · 360.04s · 1090B | ⬜ Empty · 9.54s · 0B |
| `matplotlib__matplotlib-25079` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.59s · 0B |
| `matplotlib__matplotlib-25311` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.42s · 0B |
| `matplotlib__matplotlib-25332` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.11s · 0B |
| `matplotlib__matplotlib-25433` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.81s · 0B |
| `matplotlib__matplotlib-25442` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 8.87s · 0B |
| `matplotlib__matplotlib-25498` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.99s · 0B |
| `matplotlib__matplotlib-26011` | `matplotlib/matplotlib` | ✅ Resolved · 360.06s · 1984B | ⬜ Empty · 12.05s · 0B |
| `matplotlib__matplotlib-26020` | `matplotlib/matplotlib` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.71s · 0B |
| `mwaskom__seaborn-2848` | `mwaskom/seaborn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.68s · 0B |
| `mwaskom__seaborn-3010` | `mwaskom/seaborn` | ✅ Resolved · 360.04s · 383B | ⬜ Empty · 8.59s · 0B |
| `mwaskom__seaborn-3190` | `mwaskom/seaborn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.16s · 0B |
| `mwaskom__seaborn-3407` | `mwaskom/seaborn` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 8.6s · 0B |
| `pallets__flask-4045` | `pallets/flask` | ✅ Resolved · 360.03s · 2037B | ⬜ Empty · 10.84s · 0B |
| `pallets__flask-4992` | `pallets/flask` | ⏱️ Timeout · 360.04s · 3917B | ⬜ Empty · 10.03s · 0B |
| `pallets__flask-5063` | `pallets/flask` | ✅ Resolved · 360.03s · 5056B | ⬜ Empty · 9.13s · 0B |
| `psf__requests-1963` | `psf/requests` | ⏱️ Timeout · 360.04s · 596B | ⬜ Empty · 8.58s · 0B |
| `psf__requests-2148` | `psf/requests` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.12s · 0B |
| `psf__requests-2317` | `psf/requests` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.25s · 0B |
| `psf__requests-2674` | `psf/requests` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.03s · 0B |
| `psf__requests-3362` | `psf/requests` | ✅ Resolved · 360.03s · 1763B | ⬜ Empty · 11.33s · 0B |
| `psf__requests-863` | `psf/requests` | ⏱️ Timeout · 360.04s · 869B | ⬜ Empty · 9.99s · 0B |
| `pydata__xarray-3364` | `pydata/xarray` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 7.98s · 0B |
| `pydata__xarray-4094` | `pydata/xarray` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 8.83s · 0B |
| `pydata__xarray-4248` | `pydata/xarray` | ✅ Resolved · 360.04s · 4214B | ⬜ Empty · 9.82s · 0B |
| `pydata__xarray-4493` | `pydata/xarray` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 11.08s · 0B |
| `pydata__xarray-5131` | `pydata/xarray` | ✅ Resolved · 326.73s · 1568B | ⬜ Empty · 8.98s · 0B |
| `pylint-dev__pylint-5859` | `pylint-dev/pylint` | ✅ Resolved · 360.03s · 2036B | ⬜ Empty · 12.02s · 0B |
| `pylint-dev__pylint-6506` | `pylint-dev/pylint` | ✅ Resolved · 360.04s · 2335B | ⬜ Empty · 8.38s · 0B |
| `pylint-dev__pylint-7080` | `pylint-dev/pylint` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 12.19s · 0B |
| `pylint-dev__pylint-7114` | `pylint-dev/pylint` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.25s · 0B |
| `pylint-dev__pylint-7228` | `pylint-dev/pylint` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.61s · 0B |
| `pylint-dev__pylint-7993` | `pylint-dev/pylint` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.43s · 0B |
| `pytest-dev__pytest-11143` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 14.15s · 0B |
| `pytest-dev__pytest-11148` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.81s · 0B |
| `pytest-dev__pytest-5103` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 13.64s · 0B |
| `pytest-dev__pytest-5221` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.05s · 0B |
| `pytest-dev__pytest-5227` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.52s · 0B |
| `pytest-dev__pytest-5413` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.81s · 0B |
| `pytest-dev__pytest-5495` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.22s · 0B |
| `pytest-dev__pytest-5692` | `pytest-dev/pytest` | ✅ Resolved · 360.04s · 2063B | ⬜ Empty · 10.36s · 0B |
| `pytest-dev__pytest-6116` | `pytest-dev/pytest` | ✅ Resolved · 360.04s · 1270B | ⬜ Empty · 8.81s · 0B |
| `pytest-dev__pytest-7168` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.03s · 0B |
| `pytest-dev__pytest-7220` | `pytest-dev/pytest` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 11.53s · 0B |
| `pytest-dev__pytest-7373` | `pytest-dev/pytest` | ✅ Resolved · 360.04s · 1660B | ⬜ Empty · 12.75s · 0B |
| `pytest-dev__pytest-7432` | `pytest-dev/pytest` | ⏱️ Timeout · 360.05s · 0B | ⬜ Empty · 11.59s · 0B |
| `pytest-dev__pytest-7490` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.25s · 0B |
| `pytest-dev__pytest-8365` | `pytest-dev/pytest` | ✅ Resolved · 360.03s · 2146B | ⬜ Empty · 9.16s · 0B |
| `pytest-dev__pytest-8906` | `pytest-dev/pytest` | ✅ Resolved · 360.04s · 1490B | ⬜ Empty · 9.05s · 0B |
| `pytest-dev__pytest-9359` | `pytest-dev/pytest` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 15.08s · 0B |
| `scikit-learn__scikit-learn-10297` | `scikit-learn/scikit-learn` | ✅ Resolved · 360.04s · 3049B | ⬜ Empty · 9.49s · 0B |
| `scikit-learn__scikit-learn-10508` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 7.72s · 0B |
| `scikit-learn__scikit-learn-10949` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.07s · 0B | ⬜ Empty · 8.55s · 0B |
| `scikit-learn__scikit-learn-11040` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.43s · 0B |
| `scikit-learn__scikit-learn-11281` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 7.9s · 0B |
| `scikit-learn__scikit-learn-12471` | `scikit-learn/scikit-learn` | ⬜ Empty · 204.43s · 0B | ⬜ Empty · 10.76s · 0B |
| `scikit-learn__scikit-learn-13142` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 15.3s · 0B |
| `scikit-learn__scikit-learn-13241` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 8.75s · 0B |
| `scikit-learn__scikit-learn-13439` | `scikit-learn/scikit-learn` | ✅ Resolved · 360.04s · 911B | ⬜ Empty · 9.86s · 0B |
| `scikit-learn__scikit-learn-13496` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.69s · 0B |
| `scikit-learn__scikit-learn-13497` | `scikit-learn/scikit-learn` | ✅ Resolved · 360.03s · 3475B | ⬜ Empty · 9.51s · 0B |
| `scikit-learn__scikit-learn-13584` | `scikit-learn/scikit-learn` | ✅ Resolved · 360.04s · 1711B | ⬜ Empty · 8.46s · 0B |
| `scikit-learn__scikit-learn-13779` | `scikit-learn/scikit-learn` | ✅ Resolved · 360.04s · 2571B | ⬜ Empty · 9.99s · 0B |
| `scikit-learn__scikit-learn-14087` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 11.77s · 0B |
| `scikit-learn__scikit-learn-14092` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 18.93s · 0B |
| `scikit-learn__scikit-learn-14894` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 15.15s · 0B |
| `scikit-learn__scikit-learn-14983` | `scikit-learn/scikit-learn` | ✅ Resolved · 360.04s · 946B | ⬜ Empty · 11.33s · 0B |
| `scikit-learn__scikit-learn-15512` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.35s · 0B |
| `scikit-learn__scikit-learn-15535` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.76s · 0B |
| `scikit-learn__scikit-learn-25500` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.41s · 0B |
| `scikit-learn__scikit-learn-25570` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.57s · 0B |
| `scikit-learn__scikit-learn-25638` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 11.23s · 0B |
| `scikit-learn__scikit-learn-25747` | `scikit-learn/scikit-learn` | ⏱️ Timeout · 360.04s · 1122B | ⬜ Empty · 8.77s · 0B |
| `sphinx-doc__sphinx-10325` | `sphinx-doc/sphinx` | ⏱️ Timeout · 360.03s · 0B | ⬜ Empty · 9.87s · 0B |
| `sphinx-doc__sphinx-10451` | `sphinx-doc/sphinx` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 10.73s · 0B |
| `sphinx-doc__sphinx-11445` | `sphinx-doc/sphinx` | ⏱️ Timeout · 360.04s · 0B | ⬜ Empty · 9.5s · 0B |
| `sphinx-doc__sphinx-7686` | `sphinx-doc/sphinx` | ⬜ Empty · 100.15s · 0B | ⬜ Empty · 10.02s · 0B |
| `sphinx-doc__sphinx-7738` | `sphinx-doc/sphinx` | ⬜ Empty · 70.4s · 0B | ⬜ Empty · 8.82s · 0B |
| `sphinx-doc__sphinx-7975` | `sphinx-doc/sphinx` | ⬜ Empty · 29.6s · 0B | ⬜ Empty · 9.42s · 0B |
| `sphinx-doc__sphinx-8273` | `sphinx-doc/sphinx` | ⬜ Empty · 21.45s · 0B | ⬜ Empty · 9.47s · 0B |
| `sphinx-doc__sphinx-8282` | `sphinx-doc/sphinx` | ⬜ Empty · 24.15s · 0B | ⬜ Empty · 9.26s · 0B |
| `sphinx-doc__sphinx-8435` | `sphinx-doc/sphinx` | ⬜ Empty · 25.94s · 0B | ⬜ Empty · 11.72s · 0B |
| `sphinx-doc__sphinx-8474` | `sphinx-doc/sphinx` | ⬜ Empty · 27.04s · 0B | ⬜ Empty · 8.98s · 0B |
| `sphinx-doc__sphinx-8506` | `sphinx-doc/sphinx` | ⬜ Empty · 26.75s · 0B | ⬜ Empty · 8.01s · 0B |
| `sphinx-doc__sphinx-8595` | `sphinx-doc/sphinx` | ⬜ Empty · 28.4s · 0B | ⬜ Empty · 11.48s · 0B |
| `sphinx-doc__sphinx-8627` | `sphinx-doc/sphinx` | ⬜ Empty · 27.7s · 0B | ⬜ Empty · 7.62s · 0B |
| `sphinx-doc__sphinx-8713` | `sphinx-doc/sphinx` | ⬜ Empty · 28.08s · 0B | ⬜ Empty · 9.24s · 0B |
| `sphinx-doc__sphinx-8721` | `sphinx-doc/sphinx` | ⬜ Empty · 29.44s · 0B | ⬜ Empty · 10.65s · 0B |
| `sphinx-doc__sphinx-8801` | `sphinx-doc/sphinx` | ⬜ Empty · 25.69s · 0B | ⬜ Empty · 9.78s · 0B |
| `sympy__sympy-11400` | `sympy/sympy` | ⬜ Empty · 28.49s · 0B | ⬜ Empty · 9.54s · 0B |
| `sympy__sympy-11870` | `sympy/sympy` | ⬜ Empty · 28.18s · 0B | ⬜ Empty · 9.15s · 0B |
| `sympy__sympy-11897` | `sympy/sympy` | ⬜ Empty · 27.11s · 0B | ⬜ Empty · 10.16s · 0B |
| `sympy__sympy-12171` | `sympy/sympy` | ⬜ Empty · 30.47s · 0B | ⬜ Empty · 9.11s · 0B |
| `sympy__sympy-12236` | `sympy/sympy` | ⬜ Empty · 27.31s · 0B | ⬜ Empty · 9.66s · 0B |
| `sympy__sympy-12419` | `sympy/sympy` | ⬜ Empty · 26.52s · 0B | ⬜ Empty · 8.09s · 0B |
| `sympy__sympy-12454` | `sympy/sympy` | ⬜ Empty · 27.17s · 0B | ⬜ Empty · 9.57s · 0B |
| `sympy__sympy-12481` | `sympy/sympy` | ⬜ Empty · 27.61s · 0B | ⬜ Empty · 14.16s · 0B |
| `sympy__sympy-13031` | `sympy/sympy` | ⬜ Empty · 26.38s · 0B | ⬜ Empty · 10.34s · 0B |
| `sympy__sympy-13043` | `sympy/sympy` | ⬜ Empty · 27.77s · 0B | ⬜ Empty · 11.97s · 0B |
| `sympy__sympy-13146` | `sympy/sympy` | ⬜ Empty · 28.36s · 0B | ⬜ Empty · 8.71s · 0B |
| `sympy__sympy-13177` | `sympy/sympy` | ⬜ Empty · 25.36s · 0B | ⬜ Empty · 11.82s · 0B |
| `sympy__sympy-13437` | `sympy/sympy` | ⬜ Empty · 27.03s · 0B | ⬜ Empty · 9.0s · 0B |
| `sympy__sympy-13471` | `sympy/sympy` | ⬜ Empty · 29.34s · 0B | ⬜ Empty · 7.7s · 0B |
| `sympy__sympy-13480` | `sympy/sympy` | ⬜ Empty · 29.17s · 0B | ⬜ Empty · 8.61s · 0B |
| `sympy__sympy-13647` | `sympy/sympy` | ⬜ Empty · 29.91s · 0B | ⬜ Empty · 10.29s · 0B |
| `sympy__sympy-13773` | `sympy/sympy` | ⬜ Empty · 27.26s · 0B | ⬜ Empty · 11.49s · 0B |
| `sympy__sympy-13895` | `sympy/sympy` | ⬜ Empty · 28.58s · 0B | ⬜ Empty · 8.72s · 0B |
| `sympy__sympy-13915` | `sympy/sympy` | ⬜ Empty · 27.45s · 0B | ⬜ Empty · 9.67s · 0B |
| `sympy__sympy-13971` | `sympy/sympy` | ⬜ Empty · 26.86s · 0B | ⬜ Empty · 9.01s · 0B |
| `sympy__sympy-14024` | `sympy/sympy` | ⬜ Empty · 26.74s · 0B | ⬜ Empty · 10.51s · 0B |
| `sympy__sympy-14308` | `sympy/sympy` | ⬜ Empty · 26.62s · 0B | ⬜ Empty · 9.51s · 0B |
| `sympy__sympy-14317` | `sympy/sympy` | ⬜ Empty · 29.78s · 0B | ⬜ Empty · 12.03s · 0B |
| `sympy__sympy-14396` | `sympy/sympy` | ⬜ Empty · 27.99s · 0B | ⬜ Empty · 8.81s · 0B |
| `sympy__sympy-14774` | `sympy/sympy` | ⬜ Empty · 26.68s · 0B | ⬜ Empty · 12.45s · 0B |
| `sympy__sympy-14817` | `sympy/sympy` | ⬜ Empty · 28.16s · 0B | ⬜ Empty · 11.03s · 0B |
| `sympy__sympy-15011` | `sympy/sympy` | ⬜ Empty · 26.86s · 0B | ⬜ Empty · 8.45s · 0B |
| `sympy__sympy-15308` | `sympy/sympy` | ⬜ Empty · 24.94s · 0B | ⬜ Empty · 10.48s · 0B |
| `sympy__sympy-15345` | `sympy/sympy` | ⬜ Empty · 29.89s · 0B | ⬜ Empty · 11.44s · 0B |
| `sympy__sympy-15346` | `sympy/sympy` | ⬜ Empty · 29.51s · 0B | ⬜ Empty · 9.72s · 0B |
| `sympy__sympy-15609` | `sympy/sympy` | ⬜ Empty · 26.16s · 0B | ⬜ Empty · 9.4s · 0B |
| `sympy__sympy-15678` | `sympy/sympy` | ⬜ Empty · 27.46s · 0B | ⬜ Empty · 9.56s · 0B |
| `sympy__sympy-16106` | `sympy/sympy` | ⬜ Empty · 29.38s · 0B | ⬜ Empty · 9.94s · 0B |
| `sympy__sympy-16281` | `sympy/sympy` | ⬜ Empty · 25.31s · 0B | ⬜ Empty · 9.69s · 0B |
| `sympy__sympy-16503` | `sympy/sympy` | ⬜ Empty · 33.21s · 0B | ⬜ Empty · 8.99s · 0B |
| `sympy__sympy-16792` | `sympy/sympy` | ⬜ Empty · 28.95s · 0B | ⬜ Empty · 7.74s · 0B |
| `sympy__sympy-16988` | `sympy/sympy` | ⬜ Empty · 27.54s · 0B | ⬜ Empty · 9.53s · 0B |
| `sympy__sympy-17022` | `sympy/sympy` | ⬜ Empty · 27.7s · 0B | ⬜ Empty · 8.76s · 0B |
| `sympy__sympy-17139` | `sympy/sympy` | ⬜ Empty · 28.25s · 0B | ⬜ Empty · 9.8s · 0B |
| `sympy__sympy-17630` | `sympy/sympy` | ⬜ Empty · 28.89s · 0B | ⬜ Empty · 9.7s · 0B |
| `sympy__sympy-17655` | `sympy/sympy` | ⬜ Empty · 26.26s · 0B | ⬜ Empty · 20.81s · 0B |
| `sympy__sympy-18057` | `sympy/sympy` | ⬜ Empty · 27.87s · 0B | ⬜ Empty · 11.54s · 0B |
| `sympy__sympy-18087` | `sympy/sympy` | ⬜ Empty · 28.09s · 0B | ⬜ Empty · 8.96s · 0B |
| `sympy__sympy-18189` | `sympy/sympy` | ⬜ Empty · 28.67s · 0B | ⬜ Empty · 7.88s · 0B |
| `sympy__sympy-18199` | `sympy/sympy` | ⬜ Empty · 31.72s · 0B | ⬜ Empty · 8.64s · 0B |
| `sympy__sympy-18532` | `sympy/sympy` | ⬜ Empty · 26.14s · 0B | ⬜ Empty · 9.31s · 0B |
| `sympy__sympy-18621` | `sympy/sympy` | ⬜ Empty · 27.72s · 0B | ⬜ Empty · 8.61s · 0B |
| `sympy__sympy-18698` | `sympy/sympy` | ⬜ Empty · 28.92s · 0B | ⬜ Empty · 19.53s · 0B |
| `sympy__sympy-18835` | `sympy/sympy` | ⬜ Empty · 28.28s · 0B | ⬜ Empty · 8.72s · 0B |
| `sympy__sympy-19007` | `sympy/sympy` | ⬜ Empty · 25.66s · 0B | ⬜ Empty · 10.75s · 0B |
| `sympy__sympy-19254` | `sympy/sympy` | ⬜ Empty · 27.96s · 0B | ⬜ Empty · 9.25s · 0B |
| `sympy__sympy-19487` | `sympy/sympy` | ⬜ Empty · 25.88s · 0B | ⬜ Empty · 7.51s · 0B |
| `sympy__sympy-20049` | `sympy/sympy` | ⬜ Empty · 26.7s · 0B | ⬜ Empty · 8.44s · 0B |
| `sympy__sympy-20154` | `sympy/sympy` | ⬜ Empty · 27.15s · 0B | ⬜ Empty · 9.87s · 0B |
| `sympy__sympy-20212` | `sympy/sympy` | ⬜ Empty · 27.06s · 0B | ⬜ Empty · 7.43s · 0B |
| `sympy__sympy-20322` | `sympy/sympy` | ⬜ Empty · 28.73s · 0B | ⬜ Empty · 9.61s · 0B |
| `sympy__sympy-20442` | `sympy/sympy` | ⬜ Empty · 28.01s · 0B | ⬜ Empty · 9.48s · 0B |
| `sympy__sympy-20590` | `sympy/sympy` | ⬜ Empty · 30.89s · 0B | ⬜ Empty · 13.2s · 0B |
| `sympy__sympy-20639` | `sympy/sympy` | ⬜ Empty · 27.97s · 0B | ⬜ Empty · 9.45s · 0B |
| `sympy__sympy-21055` | `sympy/sympy` | ⬜ Empty · 24.64s · 0B | ⬜ Empty · 10.46s · 0B |
| `sympy__sympy-21171` | `sympy/sympy` | ⬜ Empty · 32.1s · 0B | ⬜ Empty · 10.45s · 0B |
| `sympy__sympy-21379` | `sympy/sympy` | ⬜ Empty · 26.83s · 0B | ⬜ Empty · 9.18s · 0B |
| `sympy__sympy-21612` | `sympy/sympy` | ⬜ Empty · 27.81s · 0B | ⬜ Empty · 10.0s · 0B |
| `sympy__sympy-21614` | `sympy/sympy` | ⬜ Empty · 26.82s · 0B | ⬜ Empty · 8.73s · 0B |
| `sympy__sympy-21627` | `sympy/sympy` | ⬜ Empty · 26.08s · 0B | ⬜ Empty · 8.96s · 0B |
| `sympy__sympy-21847` | `sympy/sympy` | ⬜ Empty · 31.53s · 0B | ⬜ Empty · 8.78s · 0B |
| `sympy__sympy-22005` | `sympy/sympy` | ⬜ Empty · 29.68s · 0B | ⬜ Empty · 9.59s · 0B |
| `sympy__sympy-22714` | `sympy/sympy` | ⬜ Empty · 28.5s · 0B | ⬜ Empty · 9.35s · 0B |
| `sympy__sympy-22840` | `sympy/sympy` | ⬜ Empty · 26.48s · 0B | ⬜ Empty · 9.08s · 0B |
| `sympy__sympy-23117` | `sympy/sympy` | ⬜ Empty · 28.74s · 0B | ⬜ Empty · 10.92s · 0B |
| `sympy__sympy-23191` | `sympy/sympy` | ⬜ Empty · 26.0s · 0B | ⬜ Empty · 8.99s · 0B |
| `sympy__sympy-23262` | `sympy/sympy` | ⬜ Empty · 24.35s · 0B | ⬜ Empty · 9.23s · 0B |
| `sympy__sympy-24066` | `sympy/sympy` | ⬜ Empty · 28.77s · 0B | ⬜ Empty · 10.16s · 0B |
| `sympy__sympy-24102` | `sympy/sympy` | ⬜ Empty · 27.68s · 0B | ⬜ Empty · 9.32s · 0B |
| `sympy__sympy-24152` | `sympy/sympy` | ⬜ Empty · 26.15s · 0B | ⬜ Empty · 9.76s · 0B |
| `sympy__sympy-24213` | `sympy/sympy` | ⬜ Empty · 26.6s · 0B | ⬜ Empty · 9.57s · 0B |
| `sympy__sympy-24909` | `sympy/sympy` | ⬜ Empty · 25.44s · 0B | ⬜ Empty · 9.44s · 0B |
