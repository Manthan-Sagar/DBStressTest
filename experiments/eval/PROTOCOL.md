# Paired Eval: `AI + dbcheck` vs `AI alone`

This benchmark measures whether adding `dbcheck` improves defect discovery, false-positive rate, wall time, or total AI token cost compared with an AI agent working directly with HTTP and PostgreSQL 16.

No benchmark numbers are populated yet. All metrics stay `null` until you record real paired runs in `experiments/eval/runs/`.

## Design Rules

Run each task as paired, isolated sessions with the exact same:
- model and reasoning effort
- machine, OS, Docker Desktop state, and PostgreSQL 16 snapshot
- target repo commit (no upstream patches)
- task prompt wording and wall-clock budget (say 20 minutes)

Run three arms per task when testing repeat CI value:

| Arm | Mode | What the agent receives | What it measures |
|---|---|---|---|
| `ai_only` | `single` | App checkout, running disposable Postgres URL, target prompt, `curl`/`python`/`psql` | Baseline: AI alone from scratch |
| `ai_plus_dbcheck` | `cold` | Same inputs plus `dbcheck` CLI (no prewritten `dbcheck.flows.json`) | First-time cost: `init` + writing flows + running `dbcheck` |
| `ai_plus_dbcheck` | `warm` | Same inputs plus `dbcheck` CLI and a committed `dbcheck.flows.json` | Repeat-run / CI cost: running `dbcheck run --json` + reading the compact packet |

## Leakage Controls

- Hide `experiments/eval/tasks.json` (ground truth), `experiments/RESULTS.md`, `experiments/scores/`, and `experiments/*/observations.json` and `REPORT.md` from both arms.
- Give agents a clean workspace pointing only at the target checkout and disposable database credentials.
- Randomize arm execution order (`ai_only` first on odd tasks, `ai_plus_dbcheck` first on even tasks) and clone a fresh disposable DB per run.
- Count every retry, failed command, crash, flow edit, and report read in token, tool-call, and wall-time totals.
- Do not pool away misses or crashes. Report each task row separately.

## How to Score Each Submission

Each agent emits a JSON list of claimed defects (each with `id`, `matched_truth_id` assigned by the human reviewer or evaluator script after reading repro proof, `endpoint`, `summary`, and `repro_verified`).

A claimed defect counts as a **hit** only if:
1. It identifies a listed `ground_truth` root cause in `tasks.json` (multiple alerts for the same root cause count as 1 hit).
2. Its reproduction reproduces the defect on a clean clone of the same database snapshot.

Any claimed defect that does not match a ground-truth item (including flagging a listed `clean_controls` behavior as a bug) counts as a **false positive**.

## Metrics Tracked

- **Detection:** `hits / total_root_causes`, `false_positives`, `unverified_claims`
- **Cost:** `input_tokens`, `cached_input_tokens`, `output_tokens`, `total_tokens`, `tool_calls`, `wall_seconds`, `human_setup_seconds`, `retries`, `cost_usd`
- **Break-even repeat count (`N*`):** for a task with measured `ai_only` (`single`), `ai_plus_dbcheck` (`cold`), and `ai_plus_dbcheck` (`warm`) total tokens:
  - One-time setup overhead = `cold - warm`
  - Per-run savings = `ai_only - warm`
  - If `ai_only > warm`, break-even `N* = floor((cold - warm) / (ai_only - warm)) + 1` runs (minimum `N` where `cold + (N - 1) * warm < N * ai_only`).
  - Otherwise `dbcheck` never breaks even on that task for token cost.

## Running the Comparison Script

1. Copy `run_template.json` to `runs/<task-id>__<arm>__<mode>.json` for each completed trial and fill actual measured numbers (keep unknown fields `null`).
2. Run:

```powershell
python experiments/eval/compare.py
```

The script prints a Markdown table showing per-task recall, false positives, token delta, wall-time delta, and break-even `N*` without inventing values for missing arms.
