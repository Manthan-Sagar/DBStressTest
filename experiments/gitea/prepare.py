"""Prepare the local Gitea v28.5.0 checkout. Test application code is never patched."""
from __future__ import annotations

import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-gitea"
BIN = APP / ".dbcheck" / "gitea-28.5.0-windows-amd64.exe"
REV = "e8593fc0200c32cf9a6511de73fe87d93f8fceb2"


def prepare() -> None:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip()
    if head != REV:
        raise RuntimeError(f"Expected Gitea v28.5.0 ({REV}), got {head}")
    if not BIN.is_file():
        raise RuntimeError(f"Missing Gitea binary at {BIN}")
    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Use the existing configuration")

    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-gitea-pg16", "port": 55443},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 60000,
            "healthPath": "/api/healthz",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 180000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    try:
        subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf-8")
        digest = re.search(r"schemaHash: `(sha256:\w+)`", brief)[1]

        headers = {"Authorization": f"token {secrets.token_hex(20)}"}
        checks = [
            {
                "id": "issues_all_dual_limit",
                "description": "Query growth on repo issues with tied timestamps and multiple labels.",
                "steps": [
                    {
                        "id": "list",
                        "path": "/api/v1/repos/bench/tracker/issues?state=all&type=issues",
                        "method": "GET",
                        "headers": headers,
                        "attack": {
                            "mode": "dual_limit",
                            "limitParam": "limit",
                            "resultsPath": "$",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "issues_labels_dual_limit",
                "description": "Query growth when filtering open issues by multiple labels (bug,backend).",
                "steps": [
                    {
                        "id": "list",
                        "path": "/api/v1/repos/bench/tracker/issues?state=open&type=issues&labels=bug,backend",
                        "method": "GET",
                        "headers": headers,
                        "attack": {
                            "mode": "dual_limit",
                            "limitParam": "limit",
                            "resultsPath": "$",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "issues_tied_pagination",
                "description": "Numbered pagination across tied created_unix timestamps on all issues.",
                "steps": [
                    {
                        "id": "list",
                        "path": "/api/v1/repos/bench/tracker/issues?state=all&type=issues",
                        "method": "GET",
                        "headers": headers,
                        "attack": {
                            "mode": "pagination",
                            "pageParam": "page",
                            "limitParam": "limit",
                            "resultsPath": "$",
                            "identity": "id",
                            "uniqueIds": True,
                            "pageSize": 10,
                            "maxPages": 3,
                        },
                    }
                ],
            },
            {
                "id": "issues_labels_pagination",
                "description": "Numbered pagination across tied timestamps filtered by labels bug,backend.",
                "steps": [
                    {
                        "id": "list",
                        "path": "/api/v1/repos/bench/tracker/issues?state=open&type=issues&labels=bug,backend",
                        "method": "GET",
                        "headers": headers,
                        "attack": {
                            "mode": "pagination",
                            "pageParam": "page",
                            "limitParam": "limit",
                            "resultsPath": "$",
                            "identity": "id",
                            "uniqueIds": True,
                            "pageSize": 10,
                            "maxPages": 3,
                        },
                    }
                ],
            },
            {
                "id": "issues_search_explain",
                "description": "Cross-repo issue search filtered by label with db indexer.",
                "steps": [
                    {
                        "id": "search",
                        "path": "/api/v1/repos/issues/search?state=all&type=issues&labels=bug&limit=50",
                        "method": "GET",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
        ]
        flows.write_text(
            json.dumps({"schemaHash": digest, "flows": checks}, indent=2) + "\n",
            encoding="utf-8",
        )
    except BaseException:
        config.unlink(missing_ok=True)
        flows.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
