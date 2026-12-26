"""Compare paired AI-only vs AI+dbcheck trial files under experiments/eval/runs/."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
TASKS_FILE = HERE / "tasks.json"
DEFAULT_RUNS_DIR = HERE / "runs"


def load_tasks(path: Path = TASKS_FILE) -> dict[str, dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {t["id"]: t for t in data["tasks"]}


def score_trial(trial: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    """Compute recall (unique verified root causes) and false positives for one trial."""
    truth_ids = {g["id"] for g in task["groundTruth"]}
    hits: set[str] = set()
    false_positives = 0
    unverified = 0

    for claim in trial.get("claims", []):
        matched = claim.get("matched_truth_id")
        if matched is None or matched not in truth_ids:
            false_positives += 1
        elif claim.get("repro_verified"):
            hits.add(matched)
        else:
            unverified += 1

    tokens = trial.get("tokens") or {}
    total_tokens = tokens.get("total")
    if total_tokens is None:
        inp = tokens.get("input")
        out = tokens.get("output")
        if inp is not None and out is not None:
            total_tokens = inp + out

    return {
        "task_id": trial["task_id"],
        "arm": trial["arm"],
        "mode": trial["mode"],
        "status": trial.get("status"),
        "hits": len(hits),
        "total_truth": len(truth_ids),
        "false_positives": false_positives,
        "unverified": unverified,
        "total_tokens": total_tokens,
        "wall_seconds": trial.get("wall_seconds"),
        "human_setup_seconds": trial.get("human_setup_seconds"),
        "tool_calls": trial.get("tool_calls"),
        "retries": trial.get("retries"),
        "cost_usd": trial.get("cost_usd"),
    }


def breakeven_runs(
    ai_only_tokens: int | float | None,
    cold_tokens: int | float | None,
    warm_tokens: int | float | None,
) -> int | None:
    """Return minimum repeat runs N* where cold + (N-1)*warm < N*ai_only, or None."""
    if ai_only_tokens is None or cold_tokens is None or warm_tokens is None:
        return None
    savings_per_run = ai_only_tokens - warm_tokens
    if savings_per_run <= 0:
        return None
    setup_overhead = cold_tokens - warm_tokens
    if setup_overhead <= 0:
        return 1
    n = math.floor(setup_overhead / savings_per_run) + 1
    return max(1, n)


def _fmt(val: Any) -> str:
    return "-" if val is None else str(val)


def _fmt_ratio(hits: int, total: int) -> str:
    if total == 0:
        return f"0/0 (ctrl)"
    return f"{hits}/{total}"


def render_table(rows: list[dict[str, Any]], tasks: dict[str, dict[str, Any]]) -> str:
    if not rows:
        return "No completed trial files found in runs/."
    by_task: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
    for r in rows:
        by_task.setdefault(r["task_id"], {})[(r["arm"], r["mode"])] = r

    lines = [
        "| Task | AI only (hits/FP/tok/s) | AI+dbcheck cold (hits/FP/tok/s) | AI+dbcheck warm (hits/FP/tok/s) | Break-even N* |",
        "|---|---|---|---|---:|",
    ]
    for task_id in tasks:
        if task_id not in by_task:
            continue
        entries = by_task[task_id]

        def cell(key: tuple[str, str]) -> str:
            e = entries.get(key)
            if not e:
                return "-"
            return (
                f"{_fmt_ratio(e['hits'], e['total_truth'])} / "
                f"{e['false_positives']} FP / "
                f"{_fmt(e['total_tokens'])} tok / "
                f"{_fmt(e['wall_seconds'])}s"
            )

        ai = entries.get(("ai_only", "single"))
        cold = entries.get(("ai_plus_dbcheck", "cold"))
        warm = entries.get(("ai_plus_dbcheck", "warm"))
        n_star = breakeven_runs(
            ai["total_tokens"] if ai else None,
            cold["total_tokens"] if cold else None,
            warm["total_tokens"] if warm else None,
        )
        lines.append(
            f"| {task_id} | {cell(('ai_only', 'single'))} | "
            f"{cell(('ai_plus_dbcheck', 'cold'))} | "
            f"{cell(('ai_plus_dbcheck', 'warm'))} | "
            f"{'-' if n_star is None else n_star} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR)
    parser.add_argument("--tasks", type=Path, default=TASKS_FILE)
    args = parser.parse_args()

    tasks = load_tasks(args.tasks)
    if not args.runs_dir.is_dir():
        print("No completed trial files found in runs/.")
        return 0
    rows: list[dict[str, Any]] = []
    for path in sorted(args.runs_dir.glob("*.json")):
        trial = json.loads(path.read_text(encoding="utf-8"))
        task_id = trial["task_id"]
        if task_id not in tasks:
            raise ValueError(f"{path}: unknown task_id {task_id!r}")
        if trial.get("status") == "PENDING":
            continue
        rows.append(score_trial(trial, tasks[task_id]))
    print(render_table(rows, tasks))
    return 0


if __name__ == "__main__":
    sys.exit(main())
