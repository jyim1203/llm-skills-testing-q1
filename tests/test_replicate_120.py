"""Tests for the unified 120-attempt replication runner and safe resume."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import replicate_120 as rep  # noqa: E402
import run_mechanism_wsl as wsl_runner  # noqa: E402


def _write_valid_job(pro_dir: Path, job: str, task_id: str) -> None:
    job_dir = pro_dir / "jobs" / job
    trial_dir = job_dir / "trial-1"
    trial_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "result.json").write_text(json.dumps({"id": job}), encoding="utf-8")
    (trial_dir / "result.json").write_text(
        json.dumps(
            {
                "task_name": f"swebench-pro/{task_id}",
                "trial_name": "trial-1",
                "agent_result": {"n_input_tokens": 10, "n_output_tokens": 5, "metadata": {}},
                "exception_info": None,
                "finished_at": "2026-12-01T00:00:00Z",
                "task_checksum": "abc123",
            }
        ),
        encoding="utf-8",
    )


def test_validate_run_id_rejects_reserved_and_bad_names() -> None:
    for reserved in ("mechanism-pilot-01", "mechanism-20-combined", "mechanism-20bc-pilot-01"):
        with pytest.raises(ValueError):
            rep.validate_run_id(reserved)
    for invalid in ("", "a", "bad name", "../escape", "-leading-dash"):
        with pytest.raises(ValueError):
            rep.validate_run_id(invalid)
    assert rep.validate_run_id("mechanism-20-repro-01") == "mechanism-20-repro-01"


def test_build_unified_plan_is_interleaved_and_complete() -> None:
    plan = rep.build_unified_plan(rep.FROZEN_TASKS, "my-repro-01", seed=20261130)
    rows = plan["order"]
    assert plan["attempts"] == 120
    assert plan["tasks"] == 20
    assert len(rows) == 120
    assert [row["order"] for row in rows] == list(range(1, 121))
    assert len({(row["task_id"], row["condition"], row["repeat"]) for row in rows}) == 120
    # Verify conditions are interleaved rather than grouped all-A then all-B.
    first_ten_conditions = {row["condition"] for row in rows[:10]}
    assert first_ten_conditions == {"A", "B", "C"}


def test_ensure_plan_detects_seed_mismatch(tmp_path: Path) -> None:
    plan_path = tmp_path / "plan.json"
    first = rep.ensure_plan(plan_path, rep.FROZEN_TASKS, "repro-a", seed=111)
    again = rep.ensure_plan(plan_path, rep.FROZEN_TASKS, "repro-a", seed=111)
    assert first == again
    with pytest.raises(ValueError, match="seed"):
        rep.ensure_plan(plan_path, rep.FROZEN_TASKS, "repro-a", seed=222)


def test_safe_resume_handles_crashes_partial_dirs_and_recovery(tmp_path: Path) -> None:
    pro_dir = tmp_path / "pro"
    data_dir = tmp_path / "data"
    log_dir = data_dir / "logs"
    status_path = data_dir / "run_status.jsonl"
    data_dir.mkdir(parents=True)

    plan = rep.build_unified_plan(rep.FROZEN_TASKS, "repro-test", seed=20261130)
    rows = plan["order"]
    job1 = wsl_runner.job_name(rows[0], "repro-test", order_width=3)
    job2 = wsl_runner.job_name(rows[1], "repro-test", order_width=3)
    job3 = wsl_runner.job_name(rows[2], "repro-test", order_width=3)
    job4 = wsl_runner.job_name(rows[3], "repro-test", order_width=3)

    # Order 1: cleanly completed in both status and disk.
    _write_valid_job(pro_dir, job1, rows[0]["task_id"])
    # Order 2: completed cleanly on disk, but process died before status flush.
    _write_valid_job(pro_dir, job2, rows[1]["task_id"])
    # Order 3: failed earlier with partial directory on disk.
    (pro_dir / "jobs" / job3 / "partial").mkdir(parents=True)
    # Order 4: recorded rc=0 in status, but trial had an exception_info -> must retry.
    _write_valid_job(pro_dir, job4, rows[3]["task_id"])
    trial4 = pro_dir / "jobs" / job4 / "trial-1" / "result.json"
    payload4 = json.loads(trial4.read_text(encoding="utf-8"))
    payload4["exception_info"] = {"type": "TimeoutError"}
    trial4.write_text(json.dumps(payload4), encoding="utf-8")

    # Include a truncated trailing JSON line as if killed mid-write.
    status_path.write_text(
        "\n".join(
            [
                json.dumps({"order": 1, "job": job1, "returncode": 0, "seconds": 12.0}),
                json.dumps({"order": 3, "job": job3, "returncode": 1, "seconds": 4.0}),
                json.dumps({"order": 4, "job": job4, "returncode": 0, "seconds": 9.0}),
                '{"order": 5, "job": "truncated',
            ]
        ),
        encoding="utf-8",
    )

    pending, completed = rep.reconcile_resume_state(
        plan, pro_dir, status_path, log_dir, "repro-test", order_width=3
    )

    assert sorted(completed) == [1, 2]
    assert completed[2]["recovered"] is True
    assert [r["order"] for r in pending[:2]] == [3, 4]
    assert len(pending) == 118

    # Sanitized status file now holds only orders 1 and 2.
    reloaded = rep.load_valid_status(status_path)
    assert sorted(reloaded) == [1, 2]


def test_execute_pending_cleans_stale_dirs_and_records_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pro_dir = tmp_path / "pro"
    log_dir = tmp_path / "logs"
    status_path = tmp_path / "run_status.jsonl"

    plan = rep.build_unified_plan(rep.FROZEN_TASKS, "repro-exec", seed=20261130)
    batch = plan["order"][:2]
    stale_job = wsl_runner.job_name(batch[0], "repro-exec", order_width=3)
    stale_marker = pro_dir / "jobs" / stale_job / "stale_marker.txt"
    stale_marker.parent.mkdir(parents=True)
    stale_marker.write_text("stale", encoding="utf-8")

    def fake_run_one(
        row: dict,
        pdir: Path,
        pythonpath: str,
        ldir: Path,
        prefix: str,
        order_width: int = 2,
    ) -> dict:
        name = wsl_runner.job_name(row, prefix, order_width=order_width)
        assert not (pdir / "jobs" / name / "stale_marker.txt").exists()
        _write_valid_job(pdir, name, row["task_id"])
        return {
            "order": row["order"],
            "job": name,
            "returncode": 0,
            "seconds": 0.1,
            "log": str(ldir / f"{name}.log"),
        }

    monkeypatch.setattr(wsl_runner, "run_one", fake_run_one)

    succeeded, failed = rep.execute_pending(
        batch,
        pro_dir,
        log_dir,
        status_path,
        "repro-exec",
        workers=2,
        completed_count=0,
        total_count=120,
    )

    assert succeeded == 2
    assert failed == 0
    assert sorted(rep.load_valid_status(status_path)) == [1, 2]


def test_dry_run_cli_writes_nothing_and_prints_commands(tmp_path: Path) -> None:
    pro_dir = tmp_path / "pro"
    (pro_dir / "v2" / "tasks").mkdir(parents=True)
    run_id = "test-dry-run-isolated"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "replicate_120.py"),
            "--run-id",
            run_id,
            "--pro-dir",
            str(pro_dir),
            "--limit",
            "3",
            "--dry-run",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    assert "completed=0/120 pending=120 showing=3" in proc.stdout
    assert f"{run_id}-001-" in proc.stdout
    assert not (ROOT / "data" / "repro" / run_id).exists()


def test_verify_replication_supports_custom_roots(tmp_path: Path) -> None:
    import shutil

    run_id = "mechanism-pilot-01"
    data_root = tmp_path / "data"
    results_root = tmp_path / "results"
    (data_root / run_id).mkdir(parents=True)
    (results_root / run_id).mkdir(parents=True)
    shutil.copy2(ROOT / "data" / run_id / "plan.json", data_root / run_id / "plan.json")
    shutil.copy2(
        ROOT / "results" / run_id / "run_manifest.json",
        results_root / run_id / "run_manifest.json",
    )
    shutil.copy2(
        ROOT / "results" / run_id / "analysis.json",
        results_root / run_id / "analysis.json",
    )

    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "verify_replication.py"),
            "--run",
            run_id,
            "--data-root",
            str(data_root),
            "--results-root",
            str(results_root),
            "--quiet",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f"{proc.stdout}\n{proc.stderr}"
    assert "PASSED" in proc.stdout


def test_statistical_analysis_custom_paths(tmp_path: Path) -> None:
    attempts = ROOT / "data" / "derived" / "mechanism-20-combined" / "attempts.json"
    if not attempts.is_file():
        pytest.skip("local derived combined attempts.json not present")
    out = tmp_path / "stats.json"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "statistical_analysis_mechanism_20.py"),
            "--attempts",
            str(attempts),
            "--out",
            str(out),
            "--experiment",
            "repro-test-stats",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["experiment"] == "repro-test-stats"
    assert payload["n_attempts"] == 120

