#!/usr/bin/env python3
"""End-to-end unified 120-attempt replication runner (20 tasks x 3 conditions x 2 repeats).

Generates and runs an interleaved 120-attempt plan from the frozen 20-task
set (`data/mechanism-20-final/tasks.json`) under an isolated `--run-id`
namespace (`data/repro/<run-id>/`, `data/derived/repro/<run-id>/`,
`results/repro/<run-id>/`), so committed reference results are never modified.

Supports automatic safe resume on interruption: completed attempts (`rc=0` and
valid Harbor trial output) are preserved, partial/failed job directories are
cleaned before retry, and `run_status.jsonl` is flushed per attempt.

Example (native WSL as root, or via `scripts/run_120_docker.sh`):
    python3 scripts/replicate_120.py --pro-dir "/path/to/SWE-bench_Pro-os" --dry-run
    python3 scripts/replicate_120.py --pro-dir "/path/to/SWE-bench_Pro-os" --limit 1
    python3 scripts/replicate_120.py --pro-dir "/path/to/SWE-bench_Pro-os" --workers 2
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
SCRIPTS_DIR = ROOT / "scripts"
for path in (SRC_DIR, SCRIPTS_DIR):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import run_mechanism_wsl as wsl_runner  # noqa: E402
from skills_experiment.env import load_dotenv  # noqa: E402

FROZEN_TASKS = ROOT / "data" / "mechanism-20-final" / "tasks.json"
WORKFLOW_FILE = SRC_DIR / "skills_experiment" / "assets" / "prompts" / "workflow_instructions_v2.md"
DATASET_INDEX = ROOT / "data" / "raw" / "swebench_pro_default.json"

PINNED_PRO_COMMIT = "66f92766bba642462d4bbe5479e83f91f9211862"
PINNED_WORKFLOW_SHA256 = "586b13769c48f7fea32d0723a4948f58f016c14094063e3bf4606376f5dc78ab"
PINNED_HARBOR_VERSION = "0.25.0"
DEFAULT_RUN_ID = "mechanism-20-repro-01"
DEFAULT_SEED = 20261130
ORDER_WIDTH = 3

RESERVED_RUN_IDS = {
    "mechanism-pilot-01",
    "mechanism-20-combined",
    "mechanism-20a-pilot-01",
    "mechanism-20a-screen-02",
    "mechanism-20a-screen-03",
    "mechanism-20bc-pilot-01",
    "mechanism-20-final",
}
RUN_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{1,47}$")

CONDITIONS = (
    ("A", "A_baseline"),
    ("B", "B_prompt_instructions"),
    ("C", "C_skill"),
)


def validate_run_id(run_id: str) -> str:
    """Reject reserved names (committed reference runs) and unsafe job-name chars."""
    if run_id in RESERVED_RUN_IDS:
        raise ValueError(f"run_id {run_id!r} is reserved for committed reference runs")
    if not RUN_ID_RE.match(run_id):
        raise ValueError(
            f"invalid run_id {run_id!r}: use 2-48 chars matching [a-zA-Z0-9._-]"
        )
    return run_id


def sha256_body(path: Path) -> str:
    """SHA-256 of the file content, UTF-8 with surrounding whitespace stripped."""
    return hashlib.sha256(path.read_text(encoding="utf-8").strip().encode("utf-8")).hexdigest()


def build_unified_plan(
    tasks_path: Path,
    run_id: str,
    seed: int,
) -> dict[str, Any]:
    """Build a single shuffled 120-attempt plan from the frozen 20-task set."""
    frozen = json.loads(tasks_path.read_text(encoding="utf-8"))
    tasks = frozen["tasks"]
    if len(tasks) != 20:
        raise ValueError(f"expected 20 frozen tasks in {tasks_path}, got {len(tasks)}")

    order: list[dict[str, Any]] = []
    for task in tasks:
        for condition, condition_label in CONDITIONS:
            for repeat in (0, 1):
                order.append(
                    {
                        "task_id": task["task_id"],
                        "short": task["short"],
                        "stratum": task["stratum"],
                        "repo": task["repo"],
                        "condition": condition,
                        "condition_label": condition_label,
                        "repeat": repeat,
                    }
                )

    random.Random(seed).shuffle(order)
    for idx, row in enumerate(order, start=1):
        row["order"] = idx

    return {
        "run_id": run_id,
        "purpose": "Unified interleaved 20-task replication (A/B/C interleaved across all 20 frozen tasks).",
        "benchmark": frozen["benchmark"],
        "benchmark_commit": frozen["benchmark_commit"],
        "workflow_version": frozen["workflow_version"],
        "frozen_tasks": str(tasks_path.relative_to(ROOT)),
        "seed": seed,
        "job_prefix": run_id,
        "order_width": ORDER_WIDTH,
        "tasks": len(tasks),
        "conditions": [cond for cond, _ in CONDITIONS],
        "repeats": 2,
        "attempts": len(order),
        "order": order,
    }


def ensure_plan(
    plan_path: Path,
    tasks_path: Path,
    run_id: str,
    seed: int,
    *,
    write: bool = True,
) -> dict[str, Any]:
    """Load existing plan (validating parity) or generate a new frozen plan."""
    expected = build_unified_plan(tasks_path, run_id, seed)
    if plan_path.exists():
        existing = json.loads(plan_path.read_text(encoding="utf-8"))
        if existing.get("run_id") != run_id:
            raise ValueError(
                f"existing plan {plan_path} has run_id={existing.get('run_id')!r}, expected {run_id!r}"
            )
        if existing.get("seed") != seed:
            raise ValueError(
                f"existing plan {plan_path} uses seed={existing.get('seed')}; "
                f"pass --seed {existing.get('seed')} to resume or --fresh to regenerate"
            )
        if existing.get("order") != expected["order"]:
            raise ValueError(
                f"existing plan {plan_path} disagrees with frozen task set or seed; pass --fresh to regenerate"
            )
        return existing

    if write:
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(expected, indent=2) + "\n", encoding="utf-8")
    return expected


def load_valid_status(status_path: Path) -> dict[int, dict[str, Any]]:
    """Parse run_status.jsonl, tolerating a truncated trailing line after a crash."""
    by_order: dict[int, dict[str, Any]] = {}
    if not status_path.exists():
        return by_order
    lines = status_path.read_text(encoding="utf-8", errors="replace").splitlines()
    for idx, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            if idx == len(lines):
                print(
                    f"[resume] ignoring truncated trailing line in {status_path}",
                    file=sys.stderr,
                )
                continue
            raise ValueError(f"corrupt JSON line {idx} in {status_path}")
        if isinstance(item, dict) and "order" in item and "returncode" in item:
            by_order[int(item["order"])] = item
    return by_order


def is_job_complete(pro_dir: Path, job: str) -> bool:
    """Return True if Harbor finished writing a valid, exception-free trial result."""
    job_dir = pro_dir / "jobs" / job
    if not (job_dir / "result.json").is_file():
        return False
    for child in job_dir.iterdir():
        trial_result = child / "result.json"
        if not child.is_dir() or not trial_result.is_file():
            continue
        try:
            payload = json.loads(trial_result.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            isinstance(payload, dict)
            and not payload.get("exception_info")
            and bool(payload.get("finished_at"))
            and isinstance(payload.get("agent_result"), dict)
            and bool(payload.get("task_checksum"))
        ):
            return True
    return False


def reconcile_resume_state(
    plan: dict[str, Any],
    pro_dir: Path,
    status_path: Path,
    log_dir: Path,
    job_prefix: str,
    order_width: int,
    *,
    write: bool = True,
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
    """Identify completed vs pending attempts and sanitize status + partial job dirs."""
    raw_status = load_valid_status(status_path)
    completed: dict[int, dict[str, Any]] = {}
    pending: list[dict[str, Any]] = []

    for row in plan["order"]:
        order = int(row["order"])
        name = wsl_runner.job_name(row, job_prefix, order_width=order_width)
        job_ok = is_job_complete(pro_dir, name)
        status_row = raw_status.get(order)

        if status_row and int(status_row.get("returncode", 1)) == 0 and job_ok:
            completed[order] = status_row
            continue

        if job_ok and (status_row is None or int(status_row.get("returncode", 1)) != 0):
            # Harbor completed the trial right before an interruption before status flush.
            completed[order] = {
                "order": order,
                "job": name,
                "returncode": 0,
                "seconds": status_row.get("seconds") if status_row else None,
                "log": str(log_dir / f"{name}.log"),
                "recovered": True,
            }
            continue

        pending.append(row)

    if write and (status_path.exists() or completed):
        status_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(completed[order]) for order in sorted(completed)]
        status_path.write_text(
            ("\n".join(lines) + "\n") if lines else "",
            encoding="utf-8",
        )

    return pending, completed


def clean_partial_job(pro_dir: Path, job: str) -> None:
    job_dir = pro_dir / "jobs" / job
    if job_dir.exists():
        shutil.rmtree(job_dir)


def clean_run_state(
    run_id: str,
    pro_dir: Path,
    data_dir: Path,
    derived_dir: Path,
    results_dir: Path,
) -> None:
    for directory in (data_dir, derived_dir, results_dir):
        if directory.exists():
            shutil.rmtree(directory)
    jobs_root = pro_dir / "jobs"
    if jobs_root.is_dir():
        for job_dir in jobs_root.glob(f"{run_id}-[0-9][0-9][0-9]-*"):
            if job_dir.is_dir():
                shutil.rmtree(job_dir)


def find_datasets_python() -> str | None:
    """First available interpreter importing `datasets`: live process, then the
    runner-image / host venv fallbacks (Linux and Windows layouts)."""
    candidates = [
        sys.executable,
        "/opt/data-venv/bin/python",
        str(ROOT / ".venv-data" / "bin" / "python"),
        str(ROOT / ".venv-data" / "Scripts" / "python.exe"),
    ]
    for candidate in candidates:
        if not Path(candidate).exists() and candidate != sys.executable:
            continue
        proc = subprocess.run(
            [candidate, "-c", "import datasets"],
            capture_output=True,
            text=True,
        )
        if proc.returncode == 0:
            return candidate
    return None


def ensure_dataset_index(dataset_path: Path) -> None:
    """Build `data/raw/swebench_pro_default.json` (F2P/P2P index) if absent,
    via load_dataset(ScaleAI/SWE-bench_Pro) in the datasets-enabled interpreter."""
    if dataset_path.is_file() and dataset_path.stat().st_size > 0:
        print(f"[prep] dataset index present: {dataset_path}")
        return
    py = find_datasets_python()
    if py is None:
        raise RuntimeError(
            f"missing {dataset_path} and no Python environment with `datasets` found. "
            "Install `datasets>=2` (see docs/mechanism-study/REPLICATION.md) or pass --skip-dataset."
        )
    dataset_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[prep] building {dataset_path} using {py}...")
    code = (
        "import json, sys; from datasets import load_dataset; "
        "rows = load_dataset('ScaleAI/SWE-bench_Pro', split='test'); "
        "open(sys.argv[1], 'w', encoding='utf-8').write(json.dumps(rows.to_list()))"
    )
    subprocess.run([py, "-c", code, str(dataset_path)], check=True)
    print(f"[prep] wrote {dataset_path}")


def local_image_digests() -> dict[str, str | None]:
    """Digest of each already-cached swe-bench_pro-v2 image, keyed by tag."""
    proc = subprocess.run(
        ["docker", "images", "--digests", "--format", "{{.Repository}}|{{.Tag}}|{{.Digest}}"],
        capture_output=True,
        text=True,
        check=True,
    )
    digests: dict[str, str | None] = {}
    for line in proc.stdout.splitlines():
        parts = line.split("|")
        if len(parts) == 3 and parts[0] == "ghcr.io/scaleapi/swe-bench_pro-v2":
            digests[parts[1]] = parts[2] if parts[2] and parts[2] != "<none>" else None
    return digests


def prepull_images(tasks_path: Path) -> None:
    """Docker-pull any of the 20 pinned task images not cached, then warn if a
    local digest differs from the one recorded in tasks.json."""
    tasks = json.loads(tasks_path.read_text(encoding="utf-8"))["tasks"]
    present = local_image_digests()
    missing = [t for t in tasks if t["task_id"] not in present]
    print(f"[prep] task images cached={len(tasks) - len(missing)}/{len(tasks)}")
    for task in missing:
        ref = f"ghcr.io/scaleapi/swe-bench_pro-v2:{task['task_id']}"
        print(f"[prep] pulling {ref}")
        subprocess.run(["docker", "pull", ref], check=True)

    updated = local_image_digests()
    mismatched = [
        t["short"]
        for t in tasks
        if updated.get(t["task_id"]) and updated.get(t["task_id"]) != t["image_digest"]
    ]
    if mismatched:
        print(
            f"[warn] local image digest differs from tasks.json for: {', '.join(mismatched)}",
            file=sys.stderr,
        )


def check_preflight(
    pro_dir: Path,
    *,
    dry_run: bool,
    skip_run: bool,
    allow_pro_commit_mismatch: bool,
) -> None:
    """Validate the frozen protocol before any trial starts, in REPLICATION.md's order:
    workflow hash -> Pro checkout + commit -> API key -> Harbor binary/venv -> Docker.
    Dry-run / --skip-run only check the workflow hash.
    """
    if not WORKFLOW_FILE.is_file():
        raise RuntimeError(f"missing workflow file: {WORKFLOW_FILE}")
    digest = sha256_body(WORKFLOW_FILE)
    if digest != PINNED_WORKFLOW_SHA256:
        raise RuntimeError(
            f"workflow_instructions_v2.md hash {digest} != pinned {PINNED_WORKFLOW_SHA256}"
        )

    if dry_run or skip_run:
        return

    if not pro_dir.is_dir() or not (pro_dir / "v2" / "tasks").is_dir():
        raise RuntimeError(
            f"--pro-dir {pro_dir} does not look like SWE-bench_Pro-os (missing v2/tasks)"
        )

    proc = subprocess.run(
        ["git", "-C", str(pro_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0:
        commit = proc.stdout.strip()
        if commit != PINNED_PRO_COMMIT and not allow_pro_commit_mismatch:
            raise RuntimeError(
                f"SWE-bench_Pro-os at {commit}, expected {PINNED_PRO_COMMIT} "
                "(pass --allow-pro-commit-mismatch to override)"
            )

    if not os.environ.get("DEEPSEEK_API_KEY"):
        raise RuntimeError(
            "DEEPSEEK_API_KEY is not set (add it to .env or export it in your environment)"
        )

    harbor = wsl_runner.HARBOR
    if not harbor.exists():
        raise RuntimeError(
            f"Harbor binary not found at {harbor} (set HARBOR_BIN or use scripts/run_120_docker.sh)"
        )
    harbor_ver = subprocess.run(
        [str(harbor), "--version"], capture_output=True, text=True
    )
    if harbor_ver.returncode != 0:
        raise RuntimeError(f"failed to run {harbor} --version: {harbor_ver.stderr}")
    if PINNED_HARBOR_VERSION not in harbor_ver.stdout:
        print(
            f"[warn] Harbor version {harbor_ver.stdout.strip()!r} != {PINNED_HARBOR_VERSION}",
            file=sys.stderr,
        )

    harbor_py = Path("/root/.local/share/uv/tools/harbor/bin/python")
    if harbor_py.exists():
        env = dict(os.environ)
        env["PYTHONPATH"] = str(SRC_DIR)
        check_imp = subprocess.run(
            [
                str(harbor_py),
                "-c",
                "import openai, skills_experiment.harbor_agent",
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        if check_imp.returncode != 0:
            raise RuntimeError(
                f"Harbor venv failed importing openai/agent: {check_imp.stderr.strip()}"
            )

    docker_ok = subprocess.run(["docker", "info"], capture_output=True, text=True)
    if docker_ok.returncode != 0:
        raise RuntimeError(
            "Docker daemon is not reachable; start Docker Desktop with WSL integration"
        )


def current_harness_commit() -> str:
    """Short harness-repo HEAD recorded into the run manifest provenance."""
    proc = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "unknown"


def execute_pending(
    pending: list[dict[str, Any]],
    pro_dir: Path,
    log_dir: Path,
    status_path: Path,
    job_prefix: str,
    workers: int,
    completed_count: int,
    total_count: int,
) -> tuple[int, int]:
    """Run pending trials concurrently, cleaning stale dirs and syncing status per row."""
    log_dir.mkdir(parents=True, exist_ok=True)
    status_lock = threading.Lock()
    succeeded = 0
    failed = 0
    started = time.time()

    for row in pending:
        clean_partial_job(
            pro_dir,
            wsl_runner.job_name(row, job_prefix, order_width=ORDER_WIDTH),
        )

    print(
        f"[run] executing {len(pending)} pending attempts with {workers} workers "
        f"({completed_count}/{total_count} already complete)",
        flush=True,
    )

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(
                wsl_runner.run_one,
                row,
                pro_dir,
                str(SRC_DIR),
                log_dir,
                job_prefix,
                ORDER_WIDTH,
            ): row
            for row in pending
        }
        try:
            for future in as_completed(futures):
                result = future.result()
                row = futures[future]
                job_ok = (
                    int(result.get("returncode", 1)) == 0
                    and is_job_complete(pro_dir, result["job"])
                )
                if not job_ok and int(result.get("returncode", 1)) == 0:
                    result["returncode"] = 1
                    result["error"] = "incomplete_or_exception_in_trial_result"

                with status_lock:
                    with status_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(result) + "\n")
                        fh.flush()
                        os.fsync(fh.fileno())

                if job_ok:
                    succeeded += 1
                else:
                    failed += 1
                done_now = completed_count + succeeded + failed
                print(
                    f"[{int(row['order']):03d}/{total_count}] ({done_now}/{total_count}) "
                    f"rc={result['returncode']} {result['seconds']}s {result['job']}",
                    flush=True,
                )
        except KeyboardInterrupt:
            print(
                "\n[interrupted] stopping workers; re-run the same command to safely resume.",
                file=sys.stderr,
                flush=True,
            )
            pool.shutdown(wait=False, cancel_futures=True)
            raise

    print(
        f"[run] finished batch in {round(time.time() - started, 1)}s "
        f"(succeeded={succeeded}, failed={failed})",
        flush=True,
    )
    return succeeded, failed


def run_postprocess(
    run_id: str,
    seed: int,
    pro_dir: Path,
    data_dir: Path,
    derived_dir: Path,
    results_dir: Path,
    dataset_path: Path,
) -> None:
    """Extract behavior tables, build manifest/analysis, compute stats, and verify."""
    plan_path = data_dir / "plan.json"
    status_path = data_dir / "run_status.jsonl"
    attempts_json = derived_dir / "attempts.json"

    extract_cmd = [
        sys.executable,
        str(SCRIPTS_DIR / "extract_behavior.py"),
        "--jobs",
        str(pro_dir / "jobs"),
        "--pattern",
        f"{run_id}-[0-9][0-9][0-9]-*",
        "--out",
        str(derived_dir),
    ]
    if dataset_path.is_file():
        extract_cmd.extend(["--dataset", str(dataset_path)])
    print("[post] extracting behavior and efficiency tables...")
    subprocess.run(extract_cmd, check=True)

    print("[post] summarizing manifest and task-level results...")
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "summarize_mechanism_run.py"),
            "--experiment",
            run_id,
            "--plan",
            str(plan_path),
            "--attempts",
            str(attempts_json),
            "--status",
            str(status_path),
            "--out",
            str(results_dir),
            "--harness-commit-at-run",
            current_harness_commit(),
            "--harbor-version",
            PINNED_HARBOR_VERSION,
        ],
        check=True,
    )

    print("[post] computing paired statistics...")
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "statistical_analysis_mechanism_20.py"),
            "--attempts",
            str(attempts_json),
            "--tasks",
            str(FROZEN_TASKS),
            "--out",
            str(results_dir / "statistical_analysis.json"),
            "--experiment",
            run_id,
            "--seed",
            str(seed),
        ],
        check=True,
    )

    print("[post] verifying replication invariants...")
    subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "verify_replication.py"),
            "--run",
            run_id,
            "--data-root",
            str(data_dir.parent),
            "--results-root",
            str(results_dir.parent),
        ],
        check=True,
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-id",
        default=DEFAULT_RUN_ID,
        help=f"Isolated run identifier and Harbor job prefix (default: {DEFAULT_RUN_ID})",
    )
    parser.add_argument(
        "--pro-dir",
        default=os.environ.get("PRO_DIR", ""),
        help="Path to SWE-bench_Pro-os checkout (or set PRO_DIR)",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Run at most N pending attempts (e.g. --limit 1 for a smoke check)",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--fresh",
        action="store_true",
        help="Delete prior state for --run-id before starting",
    )
    parser.add_argument("--skip-pull", action="store_true")
    parser.add_argument("--skip-dataset", action="store_true")
    parser.add_argument(
        "--skip-run",
        action="store_true",
        help="Skip Harbor execution and run extraction/analysis/verification only",
    )
    parser.add_argument(
        "--allow-pro-commit-mismatch",
        action="store_true",
        help="Allow running even if SWE-bench_Pro-os HEAD != pinned commit",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv(ROOT / ".env")
    args = parse_args(argv)
    run_id = validate_run_id(args.run_id)
    if not args.pro_dir:
        raise SystemExit("error: --pro-dir (or PRO_DIR env var) is required")
    pro_dir = Path(args.pro_dir).resolve()

    data_dir = ROOT / "data" / "repro" / run_id
    derived_dir = ROOT / "data" / "derived" / "repro" / run_id
    results_dir = ROOT / "results" / "repro" / run_id
    plan_path = data_dir / "plan.json"
    status_path = data_dir / "run_status.jsonl"
    log_dir = data_dir / "logs"

    check_preflight(
        pro_dir,
        dry_run=args.dry_run,
        skip_run=args.skip_run,
        allow_pro_commit_mismatch=args.allow_pro_commit_mismatch,
    )

    if args.fresh and not args.dry_run:
        print(f"[fresh] removing prior state for {run_id}")
        clean_run_state(run_id, pro_dir, data_dir, derived_dir, results_dir)

    plan = ensure_plan(
        plan_path, FROZEN_TASKS, run_id, args.seed, write=not args.dry_run
    )
    pending, completed = reconcile_resume_state(
        plan,
        pro_dir,
        status_path,
        log_dir,
        run_id,
        ORDER_WIDTH,
        write=not args.dry_run,
    )
    total = len(plan["order"])

    if args.dry_run:
        to_show = pending[: args.limit] if args.limit else pending
        print(
            f"[dry-run] run_id={run_id} seed={args.seed} "
            f"completed={len(completed)}/{total} pending={len(pending)} showing={len(to_show)}"
        )
        for row in to_show:
            print(" ".join(wsl_runner.command(row, pro_dir, run_id, order_width=ORDER_WIDTH)))
        return 0

    if not args.skip_dataset:
        ensure_dataset_index(DATASET_INDEX)

    if not args.skip_run:
        if not args.skip_pull and pending:
            prepull_images(FROZEN_TASKS)

        batch = pending[: args.limit] if args.limit else pending
        if batch:
            try:
                _, failed = execute_pending(
                    batch,
                    pro_dir,
                    log_dir,
                    status_path,
                    run_id,
                    args.workers,
                    len(completed),
                    total,
                )
            except KeyboardInterrupt:
                return 130
            if failed:
                print(
                    f"[resume] {failed} attempt(s) failed; re-run the exact same command to retry them.",
                    file=sys.stderr,
                )
                return 1
        else:
            print(f"[run] all {total}/{total} attempts already completed")

        _, completed_after = reconcile_resume_state(
            plan, pro_dir, status_path, log_dir, run_id, ORDER_WIDTH
        )
        if len(completed_after) < total:
            print(
                f"[partial] {len(completed_after)}/{total} attempts complete. "
                "Re-run without --limit to resume remaining attempts."
            )
            return 0

    run_postprocess(
        run_id,
        args.seed,
        pro_dir,
        data_dir,
        derived_dir,
        results_dir,
        DATASET_INDEX,
    )
    print(f"[done] full 120-attempt replication complete under results/repro/{run_id}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
