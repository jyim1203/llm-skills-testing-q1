# Full 120-Attempt Replication Guide

This is the single-command runbook for reproducing the **20-task × 3-condition × 2-repeat (120-attempt)** DeepSeek mechanism study (`A` baseline vs. `B` direct prompt vs. `C` skill) on SWE-bench Pro V2.

- **Offline verification (~1 s, no Docker/API key):**
  ```bash
  python3 scripts/verify_replication.py
  ```
- **Live 120-attempt re-run (~6 hours, 2 concurrent workers):** uses the pinned runner image (`ghcr.io/jyim1203/llm-skills-testing-q1/replication:0.25.0`) and [scripts/replicate_120.py](scripts/replicate_120.py) so you do not need to install Harbor, Python packages, or dataset tools on your host.

> DeepSeek exposes no sampling seed, so a fresh run is a new stochastic draw from the frozen protocol: task IDs, budgets, workflow hash, image digests, `rc=0`, and C-only skill loading should match exactly; exact solve counts will vary slightly. See [results/mechanism-20-combined/RESULTS.md](results/mechanism-20-combined/RESULTS.md) for the published reference results and [docs/mechanism-study/PROTOCOL.md](docs/mechanism-study/PROTOCOL.md) for the study design.

---

## Prerequisites

- **Git**
- **Docker:** Docker Desktop (Windows with WSL 2 Ubuntu integration enabled) or Docker Engine (Linux)
- **Disk space:** ~60 GB free for the 20 SWE-bench Pro V2 task images, Harbor `jobs/`, and logs
- **API key:** a DeepSeek API key with access to `deepseek-flash`
- **Persistent terminal:** `tmux`/`screen` or a dedicated WSL terminal (a full 120-attempt run takes ~6 hours)

---

## Step 1 — Clone Both Repositories (Pinned Benchmark Commit)

Use WSL Ubuntu (on Windows) or Linux, and avoid spaces in paths if possible:

```bash
# 1. Harness repository
git clone https://github.com/jyim1203/llm-skills-testing-q1.git
cd llm-skills-testing-q1

# 2. SWE-bench Pro benchmark checkout (pinned commit)
git clone https://github.com/scaleapi/SWE-bench_Pro-os.git ../SWE-bench_Pro-os
git -C ../SWE-bench_Pro-os checkout 66f92766bba642462d4bbe5479e83f91f9211862

export PRO_DIR="$(cd ../SWE-bench_Pro-os && pwd)"
```

*(If Git inside WSL complains about "dubious ownership" on `/mnt/c/...`, run `git config --global --add safe.directory "$PWD"` and `git config --global --add safe.directory "$PRO_DIR"`.)*

---

## Step 2 — Configure Credentials

```bash
cp .env.example .env
```

Edit `.env` and set only your DeepSeek key:

```dotenv
DEEPSEEK_API_KEY=sk-...
```

`.env` is gitignored and never logged by the runner.

---

## Step 3 — Run the Full 120-Attempt Replication (Container Path)

[scripts/run_120_docker.sh](scripts/run_120_docker.sh) mounts this repo and `$PRO_DIR` into the pinned runner container (`ghcr.io/jyim1203/llm-skills-testing-q1/replication:0.25.0`), then executes [scripts/replicate_120.py](scripts/replicate_120.py).

### 3a. Dry run (free, ~5 seconds)
Verifies the workflow prompt hash and prints the shuffled Harbor commands without calling the API or pulling images:

```bash
PRO_DIR="$PRO_DIR" scripts/run_120_docker.sh --dry-run
```

### 3b. One-trial smoke check (recommended before a 6-hour run)
Verifies your API key, Docker socket, Harbor `0.25.0`, image pulls, and dataset index on 1 attempt:

```bash
PRO_DIR="$PRO_DIR" scripts/run_120_docker.sh --run-id mechanism-20-repro-01 --limit 1
```

### 3c. Run all 120 attempts (or resume remaining 119)
Re-using the same `--run-id` automatically picks up where `--limit 1` (or any interruption) left off:

```bash
PRO_DIR="$PRO_DIR" scripts/run_120_docker.sh --run-id mechanism-20-repro-01 --workers 2
```

What this single command handles automatically:
1. **Preflight:** validates `workflow_instructions_v2.md` SHA-256 (`586b1376...`), `PRO_DIR` commit (`66f92766...`), `DEEPSEEK_API_KEY`, Harbor `0.25.0`, and Docker.
2. **Unified interleaved plan:** generates `data/repro/<run-id>/plan.json` (`20 frozen tasks × A/B/C × 2 repeats = 120`, shuffled with `--seed 20261130`), keeping A, B, and C interleaved across all 20 tasks.
3. **Prep:** builds `data/raw/swebench_pro_default.json` (F2P/P2P test membership) if missing and pre-pulls any uncached `ghcr.io/scaleapi/swe-bench_pro-v2:<task_id>` images.
4. **Execution:** runs trials at `--workers 2` concurrency and flushes `run_status.jsonl` after every attempt.
5. **Post-processing & verification:** once 120/120 complete, runs extraction → manifest & task summary → paired statistical analysis → invariant verification.

---

## Safe Resume, Monitoring, and Resetting

- **Safe resume:** If the run is interrupted (`Ctrl+C`, reboot, Docker hiccup, or `--limit`), re-run the **exact same command** with the same `--run-id` (and `--seed`). The runner ignores any truncated trailing line in `run_status.jsonl`, preserves completed `rc=0` trials, recovers trials that finished on disk before status flush, removes partial job folders before retrying failed/interrupted trials, and runs only what remains.
- **Note on the invariant verification:** the automatic final verification runs only once all 120/120 attempts are complete (or via 3b with `--limit 1`). A partial run does not yet match the frozen plan's completion invariants, so verification is expected to fail loudly mid-run — that is by design, not a bug.
- **Monitor progress from another terminal:**
  ```bash
  wc -l data/repro/mechanism-20-repro-01/run_status.jsonl
  tail -n 5 data/repro/mechanism-20-repro-01/run_status.jsonl
  docker ps
  ```
- **Start fresh:** Pass `--fresh` to wipe `data/repro/<run-id>/`, `data/derived/repro/<run-id>/`, `results/repro/<run-id>/`, and matching Harbor `jobs/` directories, or choose a new `--run-id`.

---

## Outputs

Every replication run is isolated under its `--run-id` (gitignored) so the committed reference results (`mechanism-pilot-01`, `mechanism-20-combined`) are never modified:

| Output | Path |
|---|---|
| Frozen plan, status & per-trial logs | `data/repro/<run-id>/{plan.json,run_status.jsonl,logs/}` |
| Derived attempt & tool-event tables | `data/derived/repro/<run-id>/{attempts.csv,attempts.json,events.csv}` |
| Manifest, task summary & paired stats | `results/repro/<run-id>/{run_manifest.json,analysis.json,statistical_analysis.json}` |
| Raw Harbor job artifacts | `$PRO_DIR/jobs/<run-id>-001-*` … `<run-id>-120-*` |

Re-run analysis and verification on completed jobs without touching Harbor:
```bash
PRO_DIR="$PRO_DIR" scripts/run_120_docker.sh --run-id mechanism-20-repro-01 --skip-run
```

Verify a completed run standalone with the offline verifier (defaults read `data/repro/` and `results/repro/`; expected output: a `PASSED n/n checks` summary):
```bash
python3 scripts/verify_replication.py --run mechanism-20-repro-01
```

---

## Native Path (Without the Runner Container)

If you prefer not to pull the GHCR runner image, install Python 3.11+, `uv`, `harbor==0.25.0`, `openai>=1.40` (inside Harbor's tool venv), `datasets>=2`, and `scipy` natively in WSL/Linux (see [docs/mechanism-study/REPLICATION.md](docs/mechanism-study/REPLICATION.md) §3–4), then run:

```bash
python3 scripts/replicate_120.py --pro-dir "$PRO_DIR" --run-id mechanism-20-repro-01 --workers 2
```

---

## Further Documentation

- [docs/mechanism-study/CONTAINER.md](docs/mechanism-study/CONTAINER.md) — runner image details & digest pinning
- [docs/mechanism-study/TASKS_20.md](docs/mechanism-study/TASKS_20.md) — the 20 frozen tasks, checksums, and image digests
- [docs/mechanism-study/REPLICATION.md](docs/mechanism-study/REPLICATION.md) — historical 60-attempt (`mechanism-pilot-01`) runbook and troubleshooting table
- [results/mechanism-20-combined/RESULTS.md](results/mechanism-20-combined/RESULTS.md) — published 20-task results (note: assembled historically across `mechanism-pilot-01`, A-only screens, and `mechanism-20bc-pilot-01`, whereas `replicate_120.py` interleaves all 120 attempts in one pass)
