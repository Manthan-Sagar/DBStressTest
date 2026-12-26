"""Run one prepared sibling checkout and preserve a small, reviewable scorecard."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def git(repo: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", help="NAME from ../dbcheck-NAME")
    parser.add_argument("phase", choices=["before", "after", "control", "holdout"])
    parser.add_argument("--repo", type=Path)
    args = parser.parse_args()
    if not args.name.replace("-", "").isalnum():
        parser.error("invalid checkout name")
    repo = (args.repo or ROOT.parent / f"dbcheck-{args.name}").resolve()
    out = ROOT / "experiments" / "scores" / f"{args.name}-{args.phase}.json"
    engine = git(ROOT, "rev-parse", "HEAD:dbcheck")
    if git(ROOT, "status", "--porcelain", "--", "dbcheck"):
        parser.error("commit engine changes before scoring")
    target = git(repo, "rev-parse", "HEAD")
    result = subprocess.run(
        [sys.executable, "-m", "dbcheck.cli", "run", "--repo", str(repo), "--json"],
        cwd=ROOT, capture_output=True, timeout=1200,
    )
    try:
        packet = json.loads(result.stdout)
        if result.returncode != {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[packet["status"]]:
            raise ValueError("unexpected CLI exit code")
        path = Path(packet["full_log"]).resolve()
        if path.parent != repo / ".dbcheck" / "runs":
            raise ValueError("unexpected archive location")
        run = json.loads(path.read_bytes())
    except (KeyError, ValueError, OSError) as error:
        print(f"No valid run archive ({error}). No score recorded.", file=sys.stderr)
        sys.stderr.buffer.write((result.stderr or result.stdout)[-2000:])
        return 2
    if engine != git(ROOT, "rev-parse", "HEAD:dbcheck") or git(ROOT, "status", "--porcelain", "--", "dbcheck"):
        parser.error("engine changed during run")
    if not target.startswith(run["gitSha"]):
        parser.error("target commit differs from run")
    # Avoid persisting raw request URLs, auth headers, response bodies and SQL.
    record = {
        "engineTree": engine, "target": target, "packetBytes": len(result.stdout),
        "status": packet["status"],
        **{k: run[k] for k in ("runId", "pgVersion", "scaleRows", "durationMs", "summary")},
        "warningCount": len(run["warnings"]),
        "findings": [{k: f[k] for k in ("id", "flow_id", "status", "repro_confirm")}
                     for f in run["findings"]],
        "metrics": list(run["metrics"].values()),
        "probes": run.get("probes", []),
    }
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(out, record["status"], record["summary"], record["probes"])
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
