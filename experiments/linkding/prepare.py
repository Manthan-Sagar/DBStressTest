"""One-time CLI setup for the pinned, local Linkding checkout. No detector calls."""
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-linkding"
PY = APP / ".venv/Scripts/python.exe"
REV = "24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f"


def prepare():
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip() != REV:
        raise RuntimeError("Expected Linkding v1.47.0")
    if not PY.is_file():
        raise RuntimeError("Install Linkding's Windows dependencies first (see REPORT.md)")
    config = APP / "dbcheck.config.json"
    spec = APP / "dbcheck.flows.json"
    if config.exists() or spec.exists():
        raise RuntimeError("Already configured. Reuse the existing config with dbcheck run.")
    command = f'"{PY}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-linkding-pg16", "port": 55433},
        "app": {"startCommand": command + " serve", "startupTimeoutMs": 60000},
        "migrations": {"command": command + " migrate", "timeoutMs": 120000},
        "seed": {"customSeedCommand": command + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2), encoding="utf8")
    try:
        subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", APP], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf8")
        digest = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]
        headers = {"Authorization": "Token " + secrets.token_hex(20)}
        checks = [
            ("reading_list", "/api/bookmarks/", "pagination"),
            ("active", "/api/bookmarks/", "dual_limit"),
            ("archived", "/api/bookmarks/archived/", "dual_limit"),
            ("shared", "/api/bookmarks/shared/", "dual_limit"),
            ("tags", "/api/tags/", "dual_limit"),
        ]
        flows = [
            {"id": name, "steps": [{"id": "list", "method": "GET", "path": path,
                                    "headers": headers, "attack": {"mode": mode}}]}
            for name, path, mode in checks
        ]
        spec.write_text(json.dumps({"schemaHash": digest, "flows": flows}, indent=2), encoding="utf8")
    except BaseException:
        config.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
