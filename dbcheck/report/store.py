"""Atomic persistence for .dbcheck/runs/*.json archives and dbcheck-baseline.json."""

from __future__ import annotations

import datetime as dt
import os
import subprocess
from pathlib import Path

from dbcheck.config.schema import RunReport


def get_git_sha(repo_root: Path) -> str:
    res = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip()
    return "nogit"


def make_run_id(git_sha: str) -> str:
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{git_sha}-{ts}"


def _atomic_write_json(target: Path, payload: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_text(payload, encoding="utf-8")
    os.replace(tmp, target)


def save_run_report(repo_root: Path, report: RunReport, save_baseline: bool = False) -> Path:
    runs_dir = repo_root / ".dbcheck" / "runs"
    out_path = runs_dir / f"{report.run_id}.json"
    serialized = report.model_dump_json(by_alias=True, indent=2)
    _atomic_write_json(out_path, serialized)
    if save_baseline:
        baseline_path = repo_root / "dbcheck-baseline.json"
        _atomic_write_json(baseline_path, serialized)
    return out_path


def load_run_report(path: Path) -> RunReport:
    return RunReport.model_validate_json(path.read_text(encoding="utf-8"))
