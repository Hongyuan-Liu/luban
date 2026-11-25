"""Side-by-side SWE-bench runner for `hermes-agent` vs `deepagents_hermes`.

Features:
- Shared local bare git mirrors (`evals/swebench/repos/`) for fast isolated checkouts.
- Identical model, base_url, temperature=0, and prompt across both harnesses.
- Per-instance isolated HOME directories (`HERMES_HOME` / `DEEPAGENTS_HERMES_HOME`).
- Extracts real Token & Prompt Cache telemetry from SQLite (`state.db` / `archive.sqlite`).
- Outputs official SWE-bench `predictions_<agent>.jsonl` + `telemetry_<agent>.jsonl`.
- Supports `--resume` (default True) and `--workers N` for seamless scaling to 300 tasks.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ORIG_HERMES_BIN = "/home/liuhongyuan/workspace/opensource/agents/hermes-agent/.venv/bin/hermes"
DA_PYTHON_BIN = "/home/liuhongyuan/workspace/experiments/deepagents_hermes/.venv/bin/python"
DEFAULT_BASE_URL = "https://token-plan-cn.xiaomimimo.com/v1"
DEFAULT_MODEL_ID = "mimo-v2.6-pro"

_REPO_LOCKS: dict[str, threading.Lock] = {}
_REPO_LOCKS_GUARD = threading.Lock()
_WRITE_LOCK = threading.Lock()


def _get_repo_lock(repo: str) -> threading.Lock:
    with _REPO_LOCKS_GUARD:
        if repo not in _REPO_LOCKS:
            _REPO_LOCKS[repo] = threading.Lock()
        return _REPO_LOCKS[repo]


def _load_api_key(env_name: str = "MIMO_API_KEY") -> str:
    if os.environ.get(env_name):
        return os.environ[env_name]
    env_file = Path.home() / ".deepagents-hermes" / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith(f"{env_name}="):
                return line.partition("=")[2].strip().strip('"').strip("'")
    raise RuntimeError(f"API key {env_name!r} not found in environment or {env_file}")


def _clean_env(extra: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("ALL_PROXY", None)
    env.pop("all_proxy", None)
    env.update(extra)
    return env


def ensure_commit_cache(repo: str, base_commit: str, mirrors_dir: Path) -> Path:
    """Fetch a single `base_commit` shallowly (`--depth 1`) and cache it locally for both agents."""
    safe = repo.replace("/", "__")
    cache_dir = mirrors_dir / "commits" / f"{safe}__{base_commit[:12]}"
    lock_key = f"{repo}@{base_commit}"
    with _get_repo_lock(lock_key):
        if cache_dir.is_dir() and (cache_dir / ".git").is_dir():
            return cache_dir
        if cache_dir.exists():
            shutil.rmtree(cache_dir, ignore_errors=True)
        cache_dir.parent.mkdir(parents=True, exist_ok=True)
        tmp_dir = cache_dir.with_name(f".{cache_dir.name}.tmp")
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        tmp_dir.mkdir(parents=True, exist_ok=True)
        url = f"https://github.com/{repo}.git"
        try:
            subprocess.run(["git", "init", "-q"], cwd=tmp_dir, check=True, timeout=30)
            subprocess.run(
                ["git", "remote", "add", "origin", url],
                cwd=tmp_dir,
                check=True,
                timeout=30,
            )
            subprocess.run(
                ["git", "fetch", "--depth", "1", "origin", base_commit],
                cwd=tmp_dir,
                check=True,
                capture_output=True,
                text=True,
                timeout=300,
            )
            subprocess.run(
                ["git", "checkout", "-q", "--force", "FETCH_HEAD"],
                cwd=tmp_dir,
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
            tmp_dir.replace(cache_dir)
        except Exception:
            shutil.rmtree(tmp_dir, ignore_errors=True)
            raise
    return cache_dir


def checkout_instance_workspace(
    repo: str,
    base_commit: str,
    mirrors_dir: Path,
    workspace_dir: Path,
) -> None:
    """Copy the cached shallow commit checkout into an isolated workspace directory."""
    cached = ensure_commit_cache(repo, base_commit, mirrors_dir)
    if workspace_dir.exists():
        shutil.rmtree(workspace_dir)
    shutil.copytree(cached, workspace_dir, symlinks=True)


def build_prompt(instance: dict[str, Any]) -> str:
    """Build a neutral, fair SWE-bench engineering prompt shared by both agents."""
    return (
        f"You are solving a real GitHub issue in repository `{instance['repo']}` "
        f"(checked out in the current workspace directory at commit `{instance['base_commit']}`).\n\n"
        f"## Issue Description\n\n"
        f"{instance['problem_statement'].strip()}\n\n"
        f"## Instructions\n"
        f"1. Inspect the repository files to locate the exact root cause of the issue.\n"
        f"2. Implement a minimal, clean, accurate fix directly in the repository source files.\n"
        f"3. Do NOT install packages, modify system environments, or create virtualenvs. "
        f"If repository test dependencies are unavailable on the host, verify your edits with "
        f"careful code review and `python3 -m py_compile <modified_file>` instead of debugging missing dependencies.\n"
        f"4. Do NOT commit changes, and leave no stray untracked temporary files behind.\n"
        f"5. Briefly summarize the root cause and your fix when done."
    )


def _setup_orig_home(root: Path, *, api_key: str, model_id: str, base_url: str) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".env").write_text(f"MIMO_API_KEY={api_key}\n", encoding="utf-8")
    (root / "config.yaml").write_text(
        f"""providers:
  mimo:
    base_url: "{base_url}"
    key_env: "MIMO_API_KEY"
model:
  default: "{model_id}"
  provider: "mimo"
  temperature: 0.0
memory:
  memory_enabled: false
  user_profile_enabled: false
""",
        encoding="utf-8",
    )
    return _clean_env(
        {
            "HERMES_HOME": str(root),
            "MIMO_API_KEY": api_key,
            "HERMES_INTERACTIVE": "0",
        }
    )


def _setup_da_home(root: Path, *, api_key: str, model_id: str, base_url: str) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".env").write_text(f"MIMO_API_KEY={api_key}\n", encoding="utf-8")
    (root / "config.yaml").write_text(
        f"""model:
  primary: openai:{model_id}
  base_url: {base_url}
  api_key_env: MIMO_API_KEY
  temperature: 0.0
memory:
  enabled: false
security:
  approval_mode: deny_dangerous
toolsets:
  enabled: ["core"]
  subagents_enabled: false
""",
        encoding="utf-8",
    )
    return _clean_env(
        {
            "DEEPAGENTS_HERMES_HOME": str(root),
            "PYTHONSAFEPATH": "1",
        }
    )


def _read_da_usage(home_dir: Path) -> dict[str, int]:
    candidates = [home_dir / "state" / "archive.sqlite", home_dir / "archive.sqlite"]
    db_path = next((p for p in candidates if p.is_file()), None)
    if db_path is None:
        return {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "tool_calls": 0}
    try:
        conn = sqlite3.connect(str(db_path))
        row = conn.execute(
            "SELECT COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), "
            "COALESCE(SUM(cache_read_tokens),0), COALESCE(SUM(tool_calls),0) "
            "FROM sessions"
        ).fetchone()
        conn.close()
        return {
            "input_tokens": int(row[0]),
            "output_tokens": int(row[1]),
            "cache_read_tokens": int(row[2]),
            "tool_calls": int(row[3]),
        }
    except sqlite3.Error:
        return {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "tool_calls": 0}


def _read_orig_usage(home_dir: Path) -> dict[str, int]:
    db_path = home_dir / "state.db"
    if not db_path.is_file():
        return {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "tool_calls": 0}
    try:
        conn = sqlite3.connect(str(db_path))
        cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()}
        in_col = "input_tokens" if "input_tokens" in cols else "0"
        out_col = "output_tokens" if "output_tokens" in cols else "0"
        cache_col = "cache_read_tokens" if "cache_read_tokens" in cols else "0"
        tc_col = "tool_call_count" if "tool_call_count" in cols else "0"
        row = conn.execute(
            f"SELECT COALESCE(SUM({in_col}),0), COALESCE(SUM({out_col}),0), "
            f"COALESCE(SUM({cache_col}),0), COALESCE(SUM({tc_col}),0) FROM sessions"
        ).fetchone()
        conn.close()
        return {
            "input_tokens": int(row[0]),
            "output_tokens": int(row[1]),
            "cache_read_tokens": int(row[2]),
            "tool_calls": int(row[3]),
        }
    except sqlite3.Error:
        return {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "tool_calls": 0}


def _extract_git_diff(workspace_dir: Path) -> tuple[str, list[str]]:
    diff_proc = subprocess.run(
        ["git", "diff", "--no-color"],
        cwd=workspace_dir,
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    files_proc = subprocess.run(
        ["git", "diff", "--name-only"],
        cwd=workspace_dir,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    files = [f.strip() for f in files_proc.stdout.splitlines() if f.strip()]
    return diff_proc.stdout, files


def run_single_instance(
    agent: str,
    instance: dict[str, Any],
    *,
    mirrors_dir: Path,
    api_key: str,
    model_id: str,
    base_url: str,
    timeout_s: int,
    max_turns: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one agent on one SWE-bench instance and return `(prediction, telemetry)`."""
    iid = instance["instance_id"]
    prompt = build_prompt(instance)

    with tempfile.TemporaryDirectory(
        prefix=f"sweb_{agent}_{iid[:24]}_",
        ignore_cleanup_errors=True,
    ) as tmp_root_str:
        tmp_root = Path(tmp_root_str)
        ws = tmp_root / "repo"
        home_dir = tmp_root / "home"
        checkout_instance_workspace(instance["repo"], instance["base_commit"], mirrors_dir, ws)

        if agent == "hermes_orig":
            env = _setup_orig_home(home_dir, api_key=api_key, model_id=model_id, base_url=base_url)
            cmd = [
                ORIG_HERMES_BIN,
                "chat",
                "-q",
                prompt,
                "-Q",
                "-m",
                model_id,
                "--provider",
                "mimo",
            ]
            model_label = f"hermes-agent__{model_id}"
        elif agent == "deepagents_hermes":
            env = _setup_da_home(home_dir, api_key=api_key, model_id=model_id, base_url=base_url)
            cmd = [
                DA_PYTHON_BIN,
                "-m",
                "deepagents_hermes",
                "run",
                prompt,
                "--workspace",
                str(ws),
            ]
            model_label = f"deepagents-hermes__{model_id}"
        else:
            raise ValueError(f"Unknown agent: {agent}")

        t0 = time.monotonic()
        timed_out = False
        rc = -1
        stdout_tail = ""
        stderr_tail = ""
        proc = subprocess.Popen(
            cmd,
            cwd=ws,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            out_s, err_s = proc.communicate(timeout=timeout_s)
            rc = proc.returncode
            stdout_tail = (out_s or "")[-1500:]
            stderr_tail = (err_s or "")[-1500:]
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            out_s, _ = proc.communicate()
            stdout_tail = (out_s or "")[-1500:]
            stderr_tail = f"TIMEOUT after {timeout_s}s"
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elapsed_s = round(time.monotonic() - t0, 2)

        patch_text, patch_files = _extract_git_diff(ws)
        usage = _read_orig_usage(home_dir) if agent == "hermes_orig" else _read_da_usage(home_dir)

        prediction = {
            "instance_id": iid,
            "model_name_or_path": model_label,
            "model_patch": patch_text,
        }
        telemetry = {
            "agent": agent,
            "instance_id": iid,
            "repo": instance["repo"],
            "model": model_id,
            "rc": rc,
            "timed_out": timed_out,
            "elapsed_s": elapsed_s,
            "patch_non_empty": bool(patch_text.strip()),
            "patch_chars": len(patch_text),
            "patch_files": patch_files,
            **usage,
            "stdout_tail": stdout_tail,
            "stderr_tail": stderr_tail,
            "finished_at": datetime.now(UTC).isoformat(),
        }
        return prediction, telemetry


def _load_completed_ids(pred_file: Path) -> set[str]:
    if not pred_file.is_file():
        return set()
    done: set[str] = set()
    for line in pred_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            done.add(json.loads(line)["instance_id"])
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
    return done


def main() -> None:
    parser = argparse.ArgumentParser(description="Run SWE-bench comparison for both agents.")
    parser.add_argument("--subset", type=Path, required=True, help="Path to subset JSON.")
    parser.add_argument("--run-dir", type=Path, required=True, help="Output directory for run.")
    parser.add_argument(
        "--agents",
        nargs="+",
        choices=["hermes_orig", "deepagents_hermes"],
        default=["hermes_orig", "deepagents_hermes"],
    )
    parser.add_argument("--model", default=DEFAULT_MODEL_ID)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--timeout", type=int, default=300, help="Per-instance timeout (seconds).")
    parser.add_argument("--max-turns", type=int, default=40, help="Max turns for hermes-agent.")
    parser.add_argument("--workers", type=int, default=2, help="Concurrent workers per agent.")
    parser.add_argument("--no-resume", action="store_true", help="Overwrite existing run outputs.")
    parser.add_argument(
        "--mirrors-dir",
        type=Path,
        default=Path("evals/swebench/repos"),
        help="Shared bare git mirror cache directory.",
    )
    args = parser.parse_args()

    subset_payload = json.loads(args.subset.read_text(encoding="utf-8"))
    instances: list[dict[str, Any]] = subset_payload["instances"]
    api_key = _load_api_key("MIMO_API_KEY")

    args.run_dir.mkdir(parents=True, exist_ok=True)
    meta_file = args.run_dir / "run_meta.json"
    meta_file.write_text(
        json.dumps(
            {
                "subset": str(args.subset),
                "subset_name": subset_payload.get("subset_name"),
                "count": len(instances),
                "agents": args.agents,
                "model": args.model,
                "base_url": args.base_url,
                "timeout_s": args.timeout,
                "max_turns": args.max_turns,
                "workers": args.workers,
                "started_at": datetime.now(UTC).isoformat(),
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    print(
        f"Prepared run directory {args.run_dir} for {len(instances)} instances "
        "(shallow commit caches will be fetched on demand and shared across both agents)."
    )

    for agent in args.agents:
        pred_file = args.run_dir / f"predictions_{agent}.jsonl"
        tel_file = args.run_dir / f"telemetry_{agent}.jsonl"
        if args.no_resume:
            pred_file.unlink(missing_ok=True)
            tel_file.unlink(missing_ok=True)
        completed = _load_completed_ids(pred_file)
        pending = [inst for inst in instances if inst["instance_id"] not in completed]
        print(
            f"\n=== Running {agent}: {len(pending)} pending / {len(instances)} total "
            f"(workers={args.workers}, timeout={args.timeout}s) ==="
        )

        def _worker(
            inst: dict[str, Any],
            *,
            _agent: str = agent,
            _pred_file: Path = pred_file,
            _tel_file: Path = tel_file,
        ) -> dict[str, Any]:
            pred, tel = run_single_instance(
                _agent,
                inst,
                mirrors_dir=args.mirrors_dir,
                api_key=api_key,
                model_id=args.model,
                base_url=args.base_url,
                timeout_s=args.timeout,
                max_turns=args.max_turns,
            )
            with _WRITE_LOCK:
                err_blob = f"{tel.get('stderr_tail', '')}\n{tel.get('stdout_tail', '')}".lower()
                is_quota_429 = tel["rc"] != 0 and ("429" in err_blob and "quota" in err_blob)
                if not is_quota_429:
                    with _pred_file.open("a", encoding="utf-8") as pf:
                        pf.write(json.dumps(pred, ensure_ascii=False) + "\n")
                    with _tel_file.open("a", encoding="utf-8") as tf:
                        tf.write(json.dumps(tel, ensure_ascii=False) + "\n")
            tel["_quota_429"] = is_quota_429
            return tel

        consecutive_429 = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = {pool.submit(_worker, inst): inst["instance_id"] for inst in pending}
            done_cnt = len(completed)
            for fut in concurrent.futures.as_completed(futs):
                tel = fut.result()
                if tel.get("_quota_429"):
                    consecutive_429 += 1
                    print(
                        f"[{agent}] {tel['instance_id']} -> SKIPPED (HTTP 429 quota exhausted; "
                        f"not recorded so --resume will retry)",
                        flush=True,
                    )
                    if consecutive_429 >= max(3, args.workers):
                        print(
                            f"\n[STOP] Detected {consecutive_429} consecutive HTTP 429 quota "
                            "exhausted errors. Stopping cleanly; re-run with --resume after quota resets.",
                            flush=True,
                        )
                        for pending_fut in futs:
                            pending_fut.cancel()
                        raise SystemExit(2)
                    continue
                consecutive_429 = 0
                done_cnt += 1
                status_tag = (
                    "PATCH"
                    if tel["patch_non_empty"]
                    else ("TIMEOUT" if tel["timed_out"] else "EMPTY")
                )
                print(
                    f"[{agent} {done_cnt}/{len(instances)}] {tel['instance_id']} -> "
                    f"{status_tag} ({tel['elapsed_s']}s, {tel['patch_chars']} chars, "
                    f"in={tel['input_tokens']}, cache={tel['cache_read_tokens']}, tools={tel['tool_calls']})",
                    flush=True,
                )


if __name__ == "__main__":
    main()
