"""Prepare reproducible stratified SWE-bench Lite subsets (smoke-2, lite-25, or full-300)."""

from __future__ import annotations

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path
from typing import Any

from datasets import load_dataset

DATASET_NAME = "princeton-nlp/SWE-bench_Lite"
DEFAULT_SEED = 20261125


def stratified_sample(
    rows: list[dict[str, Any]],
    count: int,
    *,
    seed: int = DEFAULT_SEED,
) -> list[dict[str, Any]]:
    """Sample *count* instances across repositories proportionally with deterministic seed."""
    if count >= len(rows):
        return list(rows)

    rng = random.Random(seed)
    by_repo: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_repo[row["repo"]].append(row)

    for repo_rows in by_repo.values():
        repo_rows.sort(key=lambda r: r["instance_id"])
        rng.shuffle(repo_rows)

    repos = sorted(by_repo.keys())
    selected: list[dict[str, Any]] = []
    idx = 0
    while len(selected) < count:
        progressed = False
        for repo in repos:
            if len(selected) >= count:
                break
            bucket = by_repo[repo]
            if idx < len(bucket):
                selected.append(bucket[idx])
                progressed = True
        if not progressed:
            break
        idx += 1

    selected.sort(key=lambda r: (r["repo"], r["instance_id"]))
    return selected


def slim_record(row: dict[str, Any]) -> dict[str, Any]:
    """Keep the fields needed for reproducible execution and traceability."""
    return {
        "instance_id": row["instance_id"],
        "repo": row["repo"],
        "base_commit": row["base_commit"],
        "version": row.get("version", ""),
        "problem_statement": row["problem_statement"],
        "hints_text": row.get("hints_text", ""),
        "created_at": row.get("created_at", ""),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare SWE-bench Lite evaluation subsets.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("evals/swebench/subsets"),
        help="Directory to write subset JSON files.",
    )
    parser.add_argument("--count", type=int, default=25, help="Main stratified subset size.")
    parser.add_argument("--smoke-count", type=int, default=2, help="Smoke test subset size.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="Deterministic RNG seed.")
    args = parser.parse_args()

    print(f"Loading {DATASET_NAME} (split=test)...")
    ds = load_dataset(DATASET_NAME, split="test")
    rows = [dict(r) for r in ds]
    print(f"Loaded {len(rows)} instances across {len({r['repo'] for r in rows})} repos.")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    main_subset = stratified_sample(rows, args.count, seed=args.seed)
    # Pick 2 lightweight pure-Python instances for fast smoke verification
    light_repos = ("pytest-dev/pytest", "psf/requests", "pallets/flask", "mwaskom/seaborn")
    smoke_pool = [r for r in main_subset if r["repo"] in light_repos] or main_subset
    smoke_subset = smoke_pool[: args.smoke_count]

    main_path = args.out_dir / f"lite_{args.count}.json"
    smoke_path = args.out_dir / f"smoke_{args.smoke_count}.json"
    full_path = args.out_dir / "lite_full.json"

    for path, items, label in (
        (main_path, main_subset, f"lite_{args.count}"),
        (smoke_path, smoke_subset, f"smoke_{args.smoke_count}"),
        (full_path, sorted(rows, key=lambda r: (r["repo"], r["instance_id"])), "lite_full"),
    ):
        payload = {
            "dataset": DATASET_NAME,
            "split": "test",
            "subset_name": label,
            "seed": args.seed,
            "count": len(items),
            "repos": sorted({r["repo"] for r in items}),
            "instances": [slim_record(r) for r in items],
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Wrote {path} ({len(items)} instances, {len(payload['repos'])} repos)")


if __name__ == "__main__":
    main()
