# Archived Prior Pilots & Legacy Files

This directory preserves earlier exploratory work and scripts from before the final **SWE-bench Pro V2 mechanism study** so the main repository stays focused on the active codebase and replication workflow.

- `docs/` — Prior protocols (`PROTOCOL.md` for SWE-bench Lite, `PROTOCOL-main-local.md` for local Qwen 3.5 9B, `EXPERIMENT_SETUP_VERIFIED.md` for the paused SWE-bench Verified run) and the deferred V3 `CONTENT_AUDIT.md`.
- `prompts/` — Unused `workflow_instructions_v3.md` draft.
- `configs/` — Earlier `experiments/*.toml` sweeps and legacy model profiles (`local-qwen*`, `groq-gpt-oss-120b`).
- `data/` — Cached SWE-bench Lite task instances (`instances/`), Docker `image_locks/`, and `task_selection*.json` files.
- `results/` — Outputs from earlier pilots (`pilot-01`, `main-local-pilot-01`, `main-local-01`, `harbor-pilot-01`, `verified-pilot-01`).
- `scripts/` — Legacy local/Lite setup, validation, and runner scripts superseded by Harbor and `scripts/replicate_120.py`.

For the active study and replication instructions, see [`../README.md`](../README.md) and [`../REPLICATION.md`](../REPLICATION.md).
