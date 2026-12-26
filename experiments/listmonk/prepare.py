"""Prepare the local listmonk checkout. Test application code is never patched."""
from pathlib import Path
import json
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-listmonk"
REV = "ef0a75872463f10a4848af6c547d1c057405453a"
API_USER = "dbcheck-api"

LISTS = {
    "all": "/api/subscribers",
    "solo": "/api/subscribers?list_id=5",
    "overlap": "/api/subscribers?list_id=3&list_id=4",
    "overlap_created": "/api/subscribers?list_id=3&list_id=4&order_by=created_at&order=desc",
    "single_created": "/api/subscribers?list_id=3&order_by=created_at&order=desc",
}


def prepare():
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip()
    if head != REV:
        raise RuntimeError(f"Expected listmonk v6.2.0 ({REV}), got {head}")
    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Use the existing configuration")
    if not (APP / ".dbcheck" / "listmonk.exe").is_file():
        raise RuntimeError("Missing .dbcheck/listmonk.exe release binary")

    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-listmonk-pg16", "port": 55435},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 60000,
            "healthPath": "/health",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 120000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf8")
    allow_blocked_init = "--allow-blocked-init" in sys.argv[1:]
    try:
        try:
            subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)], check=True)
            brief = (APP / "dbcheck.init.md").read_text(encoding="utf8")
            digest = re.search(r"schemaHash: `(sha256:\w+)`", brief)[1]
        except subprocess.CalledProcessError:
            if not allow_blocked_init:
                raise
            # dbcheck init currently crashes on indexed materialized views (pg_catalog.py:310).
            # Leave runnable config and flows so parent can rerun after fixing introspect_schema.
            digest = "sha256:pending_pg_catalog_matview_fix"
        token = secrets.token_hex(32)
        headers = {"Authorization": f"token {API_USER}:{token}"}
        checks = []
        for name, path in LISTS.items():
            checks.append(
                {
                    "id": f"{name}_dual_limit",
                    "steps": [
                        {
                            "id": "list",
                            "path": path,
                            "method": "GET",
                            "headers": headers,
                            "attack": {
                                "mode": "dual_limit",
                                "limitParam": "per_page",
                                "resultsPath": "data.results",
                                "smallLimit": 5,
                                "largeLimit": 50,
                            },
                        }
                    ],
                }
            )
        # Use the original offset flow only to reproduce the detector miss.
        baseline = "--baseline" in sys.argv
        for name in ("solo", "overlap", "overlap_created", "single_created"):
            checks.append(
                {
                    "id": f"{name}_pagination_offset_mismatch" if baseline else f"{name}_pagination",
                    "steps": [
                        {
                            "id": "list",
                            "path": LISTS[name],
                            "method": "GET",
                            "headers": headers,
                            "attack": {
                                "mode": "pagination",
                                "resultsPath": "data.results",
                                "identity": "id",
                                "limitParam": "per_page",
                                **({"offsetParam": "page"} if baseline else {"pageParam": "page", "uniqueIds": True}),
                                "pageSize": 10,
                                "maxPages": 3,
                            },
                        }
                    ],
                }
            )
        flows.write_text(
            json.dumps({"schemaHash": digest, "flows": checks}, indent=2) + "\n",
            encoding="utf8",
        )
    except BaseException:
        config.unlink(missing_ok=True)
        flows.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
