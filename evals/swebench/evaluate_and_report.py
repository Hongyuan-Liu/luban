"""Run official SWE-bench Docker evaluation and build side-by-side Markdown comparison report."""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DATASET_NAME = "princeton-nlp/SWE-bench_Lite"


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    items: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            items.append(json.loads(line))
    return items


def _swebench_image_key(instance_id: str) -> str:
    return f"swebench/sweb.eval.x86_64.{instance_id.replace('__', '_1776_').lower()}:latest"


def _prepull_images(preds: list[dict[str, Any]]) -> list[str]:
    """Pre-pull SWE-bench images via `registry-1.docker.io` to bypass broken local mirrors."""
    non_empty_ids = sorted(
        {p["instance_id"] for p in preds if str(p.get("model_patch") or "").strip()}
    )
    direct_aliases: list[str] = []
    for iid in non_empty_ids:
        img = _swebench_image_key(iid)
        check = subprocess.run(
            ["docker", "image", "inspect", img],
            check=False,
            capture_output=True,
            text=True,
        )
        if check.returncode == 0:
            continue
        direct = f"registry-1.docker.io/{img}"
        print(f"Pre-pulling {direct} ...", flush=True)
        subprocess.run(["docker", "pull", direct], check=True)
        subprocess.run(["docker", "tag", direct, img], check=True)
        direct_aliases.append(direct)
    return direct_aliases


def _cleanup_direct_aliases(aliases: list[str]) -> None:
    """Remove extra `registry-1.docker.io/...` tags so swebench `--clean True` can free layers."""
    for alias in aliases:
        subprocess.run(["docker", "rmi", alias], check=False, capture_output=True, text=True)


def run_official_eval(
    *,
    python_bin: str,
    predictions_path: Path,
    run_id: str,
    report_dir: Path,
    max_workers: int,
    cache_level: str,
    clean: bool,
    batch_size: int = 20,
) -> dict[str, Any]:
    """Invoke `swebench.harness.run_evaluation` in disk-safe chunks and merge official JSON."""
    report_dir.mkdir(parents=True, exist_ok=True)
    preds = _load_jsonl(predictions_path)
    if not preds:
        return {
            "total_instances": 0,
            "submitted_instances": 0,
            "completed_instances": 0,
            "resolved_instances": 0,
            "unresolved_instances": 0,
            "empty_patch_instances": 0,
            "error_instances": 0,
            "resolved_ids": [],
            "unresolved_ids": [],
            "empty_patch_ids": [],
            "error_ids": [],
        }

    non_empty = [p for p in preds if str(p.get("model_patch") or "").strip()]
    empty_ids = sorted(
        {p["instance_id"] for p in preds if not str(p.get("model_patch") or "").strip()}
    )

    if not non_empty:
        return {
            "total_instances": len(preds),
            "submitted_instances": len(preds),
            "completed_instances": 0,
            "resolved_instances": 0,
            "unresolved_instances": 0,
            "empty_patch_instances": len(empty_ids),
            "error_instances": 0,
            "resolved_ids": [],
            "unresolved_ids": [],
            "empty_patch_ids": empty_ids,
            "error_ids": [],
        }

    resolved_all: set[str] = set()
    unresolved_all: set[str] = set()
    error_all: set[str] = set()
    completed_all: set[str] = set()

    chunks = [non_empty[i : i + batch_size] for i in range(0, len(non_empty), batch_size)]
    for idx, chunk in enumerate(chunks, 1):
        chunk_run_id = run_id if len(chunks) == 1 else f"{run_id}_b{idx:02d}"
        existing = sorted(
            report_dir.glob(f"*{chunk_run_id}*.json"), key=lambda p: p.stat().st_mtime
        )
        if existing and len(chunks) > 1:
            print(f"\n>>> Reusing completed chunk report {existing[-1].name} ({idx}/{len(chunks)})")
            chunk_rep = json.loads(existing[-1].read_text(encoding="utf-8"))
        else:
            for stale in (
                *report_dir.glob(f"*{chunk_run_id}*.json"),
                *Path.cwd().glob(f"*{chunk_run_id}*.json"),
            ):
                stale.unlink(missing_ok=True)

            chunk_pred_path = report_dir / f".{chunk_run_id}.predictions.jsonl"
            chunk_pred_path.write_text(
                "\n".join(json.dumps(p, ensure_ascii=False) for p in chunk) + "\n",
                encoding="utf-8",
            )
            aliases = _prepull_images(chunk)
            cmd = [
                python_bin,
                "-m",
                "swebench.harness.run_evaluation",
                "--dataset_name",
                DATASET_NAME,
                "--split",
                "test",
                "--predictions_path",
                str(chunk_pred_path.resolve()),
                "--max_workers",
                str(max_workers),
                "--run_id",
                chunk_run_id,
                "--report_dir",
                str(report_dir.resolve()),
                "--cache_level",
                cache_level,
                "--clean",
                "True" if clean else "False",
            ]
            print(
                f"\n>>> Running official SWE-bench Docker evaluation for {chunk_run_id} "
                f"({len(chunk)} patches, batch {idx}/{len(chunks)})...",
                flush=True,
            )
            try:
                subprocess.run(cmd, check=True)
            finally:
                if clean:
                    _cleanup_direct_aliases(aliases)
                chunk_pred_path.unlink(missing_ok=True)

            for cwd_file in sorted(
                Path.cwd().glob(f"*{chunk_run_id}*.json"), key=lambda p: p.stat().st_mtime
            ):
                cwd_file.replace(report_dir / cwd_file.name)
            candidates = sorted(
                report_dir.glob(f"*{chunk_run_id}*.json"), key=lambda p: p.stat().st_mtime
            )
            if not candidates:
                raise FileNotFoundError(
                    f"Official SWE-bench report not found in {report_dir} for {chunk_run_id}"
                )
            chunk_rep = json.loads(candidates[-1].read_text(encoding="utf-8"))

        resolved_all.update(chunk_rep.get("resolved_ids", []))
        unresolved_all.update(chunk_rep.get("unresolved_ids", []))
        error_all.update(chunk_rep.get("error_ids", []))
        completed_all.update(chunk_rep.get("completed_ids", []))

    merged = {
        "total_instances": len(preds),
        "submitted_instances": len(preds),
        "completed_instances": len(completed_all),
        "resolved_instances": len(resolved_all),
        "unresolved_instances": len(unresolved_all),
        "empty_patch_instances": len(empty_ids),
        "error_instances": len(error_all),
        "resolved_ids": sorted(resolved_all),
        "unresolved_ids": sorted(unresolved_all),
        "empty_patch_ids": empty_ids,
        "error_ids": sorted(error_all),
    }
    if len(chunks) > 1:
        (report_dir / f"merged.{run_id}.json").write_text(
            json.dumps(merged, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
    return merged


def _summarize_agent(
    agent: str,
    official: dict[str, Any],
    telemetry: list[dict[str, Any]],
) -> dict[str, Any]:
    resolved_set = set(official.get("resolved_ids", []))
    total = len(telemetry)
    elapsed_vals = [t["elapsed_s"] for t in telemetry]
    in_tok = sum(t.get("input_tokens", 0) for t in telemetry)
    out_tok = sum(t.get("output_tokens", 0) for t in telemetry)
    cache_tok = sum(t.get("cache_read_tokens", 0) for t in telemetry)
    tool_calls = sum(t.get("tool_calls", 0) for t in telemetry)
    non_empty = sum(1 for t in telemetry if t.get("patch_non_empty"))
    timeouts = sum(1 for t in telemetry if t.get("timed_out"))

    denom = (in_tok + cache_tok) if cache_tok > in_tok else in_tok
    return {
        "agent": agent,
        "total": total,
        "resolved": len(resolved_set),
        "resolve_rate_pct": round((len(resolved_set) / total * 100.0), 2) if total else 0.0,
        "patch_generated": non_empty,
        "timeouts": timeouts,
        "avg_elapsed_s": round(statistics.mean(elapsed_vals), 2) if elapsed_vals else 0.0,
        "median_elapsed_s": round(statistics.median(elapsed_vals), 2) if elapsed_vals else 0.0,
        "total_elapsed_s": round(sum(elapsed_vals), 2),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "cache_read_tokens": cache_tok,
        "cache_hit_pct": round((cache_tok / denom * 100.0), 2) if denom else 0.0,
        "tool_calls": tool_calls,
        "resolved_ids": sorted(resolved_set),
    }


def render_markdown_report(
    *,
    meta: dict[str, Any],
    subset: dict[str, Any],
    summaries: dict[str, dict[str, Any]],
    telemetry_by_agent: dict[str, dict[str, dict[str, Any]]],
    official_by_agent: dict[str, dict[str, Any]],
) -> str:
    """Render a traceable Markdown evaluation report comparing both agents."""
    agents = list(summaries.keys())
    lines: list[str] = [
        f"# SWE-bench Lite 对比评测报告（{subset.get('subset_name', 'custom')}）",
        "",
        f"- **生成时间（UTC）**：`{datetime.now(UTC).isoformat()}`",
        f"- **数据集**：`{subset.get('dataset', DATASET_NAME)}`（`split=test`，抽样种子 `{subset.get('seed')}`，共 **{subset.get('count')}** 题）",
        f"- **底座模型**：`{meta.get('model')}`（`base_url={meta.get('base_url')}`，`temperature=0.0`，单题超时 `{meta.get('timeout_s')}s`）",
        "- **评测方式**：官方 `swebench.harness.run_evaluation` Docker 容器全链路验证（`FAIL_TO_PASS` + `PASS_TO_PASS`）",
        "",
        "---",
        "",
        "## 1. 核心指标总览",
        "",
        "| 指标 | " + " | ".join(agents) + " |",
        "| --- | " + " | ".join("---" for _ in agents) + " |",
    ]

    rows = [
        ("官方 Resolved 解决数", lambda s: f"**{s['resolved']} / {s['total']}**"),
        ("官方解决率（Pass@1）", lambda s: f"**{s['resolve_rate_pct']}%**"),
        ("产出非空补丁数", lambda s: f"{s['patch_generated']} / {s['total']}"),
        ("超时题数", lambda s: str(s["timeouts"])),
        ("平均单题耗时（s）", lambda s: f"{s['avg_elapsed_s']}s"),
        ("中位单题耗时（s）", lambda s: f"{s['median_elapsed_s']}s"),
        ("总耗时（s）", lambda s: f"{s['total_elapsed_s']}s"),
        ("总输入 Tokens", lambda s: f"{s['input_tokens']:,}"),
        ("总输出 Tokens", lambda s: f"{s['output_tokens']:,}"),
        (
            "缓存命中 Tokens（命中率）",
            lambda s: f"{s['cache_read_tokens']:,} ({s['cache_hit_pct']}%)",
        ),
        ("工具调用总次数", lambda s: f"{s['tool_calls']:,}"),
    ]
    for label, fn in rows:
        lines.append(f"| {label} | " + " | ".join(fn(summaries[a]) for a in agents) + " |")

    # Per-repo breakdown
    by_repo: dict[str, list[str]] = defaultdict(list)
    for inst in subset["instances"]:
        by_repo[inst["repo"]].append(inst["instance_id"])

    lines.extend(
        [
            "",
            "## 2. 按仓库分层解决率",
            "",
            "| 仓库 | 题数 | " + " | ".join(agents) + " |",
            "| --- | --- | " + " | ".join("---" for _ in agents) + " |",
        ]
    )
    for repo in sorted(by_repo):
        iids = by_repo[repo]
        cells = []
        for a in agents:
            rset = set(official_by_agent[a].get("resolved_ids", []))
            hit = sum(1 for i in iids if i in rset)
            cells.append(f"{hit} / {len(iids)}")
        lines.append(f"| `{repo}` | {len(iids)} | " + " | ".join(cells) + " |")

    # Per-instance matrix
    lines.extend(
        [
            "",
            "## 3. 逐题明细对照",
            "",
            "| Instance ID | 仓库 | "
            + " | ".join(f"{a}（结果 / 耗时 / 补丁）" for a in agents)
            + " |",
            "| --- | --- | " + " | ".join("---" for _ in agents) + " |",
        ]
    )
    for inst in subset["instances"]:
        iid = inst["instance_id"]
        cells = []
        for a in agents:
            tel = telemetry_by_agent[a].get(iid, {})
            rset = set(official_by_agent[a].get("resolved_ids", []))
            if iid in rset:
                tag = "✅ Resolved"
            elif tel.get("timed_out"):
                tag = "⏱️ Timeout"
            elif not tel.get("patch_non_empty"):
                tag = "⬜ Empty"
            else:
                tag = "❌ Failed"
            cells.append(f"{tag} · {tel.get('elapsed_s', '-')}s · {tel.get('patch_chars', 0)}B")
        lines.append(f"| `{iid}` | `{inst['repo']}` | " + " | ".join(cells) + " |")

    lines.append("")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Evaluate SWE-bench predictions and generate report."
    )
    parser.add_argument("--subset", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument(
        "--agents",
        nargs="+",
        choices=["hermes_orig", "deepagents_hermes"],
        default=["hermes_orig", "deepagents_hermes"],
    )
    parser.add_argument("--max-workers", type=int, default=4)
    parser.add_argument("--cache-level", default="env", choices=["none", "base", "env", "instance"])
    parser.add_argument("--no-clean", action="store_true")
    parser.add_argument(
        "--report-out", type=Path, default=None, help="Optional extra Markdown report path."
    )
    args = parser.parse_args()

    subset = json.loads(args.subset.read_text(encoding="utf-8"))
    meta = json.loads((args.run_dir / "run_meta.json").read_text(encoding="utf-8"))
    run_tag = args.run_dir.name

    official_by_agent: dict[str, dict[str, Any]] = {}
    telemetry_by_agent: dict[str, dict[str, dict[str, Any]]] = {}
    summaries: dict[str, dict[str, Any]] = {}

    for agent in args.agents:
        pred_file = args.run_dir / f"predictions_{agent}.jsonl"
        tel_list = _load_jsonl(args.run_dir / f"telemetry_{agent}.jsonl")
        telemetry_by_agent[agent] = {t["instance_id"]: t for t in tel_list}

        official = run_official_eval(
            python_bin=sys.executable,
            predictions_path=pred_file,
            run_id=f"{run_tag}_{agent}",
            report_dir=args.run_dir / "official_reports",
            max_workers=args.max_workers,
            cache_level=args.cache_level,
            clean=not args.no_clean,
        )
        official_by_agent[agent] = official
        summaries[agent] = _summarize_agent(agent, official, tel_list)

    summary_json = {
        "meta": meta,
        "summaries": summaries,
        "official": official_by_agent,
    }
    (args.run_dir / "summary.json").write_text(
        json.dumps(summary_json, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    md = render_markdown_report(
        meta=meta,
        subset=subset,
        summaries=summaries,
        telemetry_by_agent=telemetry_by_agent,
        official_by_agent=official_by_agent,
    )
    run_md = args.run_dir / "report.md"
    run_md.write_text(md, encoding="utf-8")
    print(f"\nReport written to {run_md}")

    if args.report_out is not None:
        args.report_out.parent.mkdir(parents=True, exist_ok=True)
        args.report_out.write_text(md, encoding="utf-8")
        print(f"Copied report to {args.report_out}")


if __name__ == "__main__":
    main()
