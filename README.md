# Skills vs. Prompt Instructions — SWE-bench Pro V2 Mechanism Study

An empirical study of a single controlled question:

> **When the substantive workflow instructions are identical, does delivering them as an agent *Skill* (`C`) differ from pasting them directly into the system prompt (`B`), relative to an unguided baseline (`A`)?**

| Condition | System Prompt | Workflow Text | `load_skill` |
|---|---|---|---|
| **A — baseline** | Base prompt only | None | No |
| **B — direct prompt** | Base prompt + full `v2` workflow inline | Inline | No |
| **C — skill** | Base prompt + skill metadata + require-load rule | Identical `v2` body in `SKILL.md` | Yes |

Both **B** and **C** share the exact same canonical workflow body ([`workflow_instructions_v2.md`](src/skills_experiment/assets/prompts/workflow_instructions_v2.md), body SHA-256 `586b13769c48f7fea32d0723a4948f58f016c14094063e3bf4606376f5dc78ab` — hash of the UTF-8 content with surrounding whitespace stripped, as the harness/verifier compute it), evaluated on 20 frozen tasks from **SWE-bench Pro V2** (`deepseek-flash` via Harbor `0.25.0`, 2 repeats per task-condition = **120 attempts**).

---

## Reproducing the Study

- **Full 120-attempt live re-run (recommended):** see [**`REPLICATION.md`**](REPLICATION.md) for the single-command Docker setup (`scripts/run_120_docker.sh` / `scripts/replicate_120.py`) with preflight checks, image pre-pulling, safe resume, extraction, and paired statistics.
- **Offline artifact verification (~1 s, no Docker or API key):**
  ```bash
  python3 scripts/verify_replication.py
  ```
- **Runner image:** `ghcr.io/jyim1203/llm-skills-testing-q1/replication:0.25.0` ([`docs/mechanism-study/CONTAINER.md`](docs/mechanism-study/CONTAINER.md)).

---

## Key Results & Artifacts

| Artifact | Scope | Link |
|---|---|---|
| 20-task combined results (120 attempts) | Main paired outcomes, strata & caveats | [`results/mechanism-20-combined/RESULTS.md`](results/mechanism-20-combined/RESULTS.md) |
| Formal statistical analysis | Paired permutation, Wilcoxon, Holm & bootstrap CIs | [`results/mechanism-20-combined/STATISTICAL_ANALYSIS.md`](results/mechanism-20-combined/STATISTICAL_ANALYSIS.md) |
| 10-task interleaved pilot (60 attempts) | First interleaved A/B/C batch | [`results/mechanism-pilot-01/RESULTS.md`](results/mechanism-pilot-01/RESULTS.md) |
| Frozen 20-task set | Task IDs, strata, checksums, image digests | [`docs/mechanism-study/TASKS_20.md`](docs/mechanism-study/TASKS_20.md) |
| Study protocol & data schema | Endpoints, instrumentation, analysis rules | [`docs/mechanism-study/PROTOCOL.md`](docs/mechanism-study/PROTOCOL.md) |
| Study index | Reproduction levels, pinning map & directory guide | [`docs/mechanism-study/README.md`](docs/mechanism-study/README.md) |

Headline 20-task summary (`deepseek-flash`, 40 attempts per condition, task-level means; see [`results/mechanism-20-combined/RESULTS.md`](results/mechanism-20-combined/RESULTS.md) for caveats including non-interleaved new-task A screens):

- **Resolved:** A `0.725`, B `0.800`, C `0.700` (`C - B = -0.100`, 95% CI `[-0.250, +0.025]`, sign `p = 0.375`).
- **Behavior (`C - B`):** C made more test calls (`+1.60`, `[+0.58, +2.80]`) and took more steps (`+3.15`, `[+1.08, +5.33]`), though neither survives Holm correction across the 10 secondary endpoints (`p = 0.085` / `0.119`).
- **Manipulation check:** `load_skill` succeeded in `40/40` C attempts and `0/40` in A and B.

---

## Repository Layout

```text
REPLICATION.md                  One-command 120-attempt replication guide
configs/
  conditions/                   A / B / C condition definitions
  models/                       Provider profiles (deepseek-flash-1017, etc.)
data/
  mechanism-pilot-01/           60-attempt interleaved plan
  mechanism-20-final/           Frozen 20-task provenance (tasks.json)
  mechanism-20-combined/        Combined 120-attempt analysis plan & status
  mechanism-20a-*/              Historical A-only candidate screens
  mechanism-20bc-pilot-01/      Historical 10-task B/C extension plan
docker/                         Pinned Harbor 0.25.0 runner image & entrypoint
docs/mechanism-study/           Protocol, task tables, schemas & analysis docs
results/                        Committed manifests, summaries & stats JSON/MD
scripts/                        Replication runner, extraction, summary & stats
src/skills_experiment/          Agent loop, Harbor adapter, providers & tools
tests/                          Unit tests and committed-artifact CI guards
archive/                        Prior SWE-bench Lite/Verified pilots & legacy scripts
```

---

## Running Tests

```bash
uv run --extra dev python3 -m pytest -q   # base install has no pytest; --extra dev pulls it in
python3 scripts/verify_replication.py     # committed-artifact check, ~1 s, no Docker or API key
```

Equivalent without `uv`: `pip install -e ".[dev]"` first, then `python3 -m pytest -q`.
