# SWE-bench Lite 双端对比评测手册（`hermes-agent` vs `deepagents_hermes`）

本目录沉淀了一套**完全可复现、有迹可循、与 SWE-bench Lite 全量 300 题完全同构**的双端对比评测管线。

## 1. 评测原则（控制变量）

- **底座模型一致**：双端均使用同一模型（如 `mimo-v2.6-pro`）、同一 `base_url`、`temperature=0.0`。
- **提示词与工作区一致**：同一套中立问题陈述模板，每题从共享本地裸仓库镜像独立 checkout 到精确 `base_commit`。
- **环境严格隔离**：每题分配独立临时 `HERMES_HOME` / `DEEPAGENTS_HERMES_HOME` 并关闭跨题记忆，避免题目间串扰。
- **官方权威判分**：补丁导出为标准 `predictions_<agent>.jsonl`，直接交给官方 `swebench.harness.run_evaluation` 在 Docker 容器中执行 `FAIL_TO_PASS` 与 `PASS_TO_PASS` 验证。

## 2. 目录结构

- `evals/.venv/`：独立评测虚拟环境（安装 `swebench` 与 `datasets`，不污染项目主 `.venv`）。
- `evals/swebench/prepare_subset.py`：拉取 `princeton-nlp/SWE-bench_Lite` 并按固定种子 `20261125` 分层抽样，产出 `smoke_2.json`、`lite_25.json`、`lite_full.json`。
- `evals/swebench/run_agents.py`：双端执行器（支持断点续跑 `--resume`、并发 `--workers`、SQLite Token/Cache 遥测采集）。
- `evals/swebench/evaluate_and_report.py`：调用官方 Docker 判分并汇总生成 `summary.json` 与 `report.md`。
- `evals/swebench/subsets/`：固化抽样清单（已入库，保证随时可复现）。
- `evals/swebench/runs/<run_id>/`：每次实验的完整留痕（`run_meta.json`、`predictions_*.jsonl`、`telemetry_*.jsonl`、`official_reports/`、`summary.json`、`report.md`）。

## 3. 标准执行命令

```bash
# 1) 生成分层抽样清单（2 题冒烟 / 25 题标准子集 / 300 题全量）
ALL_PROXY= all_proxy= evals/.venv/bin/python evals/swebench/prepare_subset.py --count 25 --smoke-count 2

# 2) 跑 2 题端到端冒烟验证（全链路验证：执行 -> 补丁 -> 官方 Docker 判分 -> 报告）
ALL_PROXY= all_proxy= evals/.venv/bin/python evals/swebench/run_agents.py \
  --subset evals/swebench/subsets/smoke_2.json \
  --run-dir evals/swebench/runs/smoke_2 \
  --workers 2 --timeout 240

ALL_PROXY= all_proxy= evals/.venv/bin/python evals/swebench/evaluate_and_report.py \
  --subset evals/swebench/subsets/smoke_2.json \
  --run-dir evals/swebench/runs/smoke_2 \
  --max-workers 2

# 3) 正式跑 25 题分层子集（扩到 300 题只需把 --subset 改为 lite_full.json）
ALL_PROXY= all_proxy= evals/.venv/bin/python evals/swebench/run_agents.py \
  --subset evals/swebench/subsets/lite_25.json \
  --run-dir evals/swebench/runs/lite_25 \
  --workers 2 --timeout 300

ALL_PROXY= all_proxy= evals/.venv/bin/python evals/swebench/evaluate_and_report.py \
  --subset evals/swebench/subsets/lite_25.json \
  --run-dir evals/swebench/runs/lite_25 \
  --max-workers 4 \
  --report-out docs/07-swebench-lite-25-evaluation.md
```
