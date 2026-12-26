"""Prepare the local Gotify v3.2.0 checkout. Test application code is never patched."""
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-gotify"
BIN = APP / ".dbcheck" / "gotify-windows-amd64.exe"
REV = "f9b1bc6572545ab1aaec99c5d928d7708711233b"


def prepare() -> None:
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip() != REV:
        raise RuntimeError("Expected Gotify v3.2.0")
    if not BIN.is_file():
        raise RuntimeError(f"Missing Gotify binary at {BIN}")
    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Use the existing configuration")

    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-gotify-pg16", "port": 55437},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 300000,
            "healthPath": "/health",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 120000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    try:
        subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf-8")
        digest = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]

        # Avoid Gotify's enhanced token prefix ("gtfy") so legacy direct token lookup is used.
        client_headers = {"X-Gotify-Key": "localc_" + secrets.token_hex(20)}
        app_headers = {"X-Gotify-Key": "locala_" + secrets.token_hex(20)}

        checks = [
            {
                "id": "messages_all_dual_limit",
                "steps": [
                    {
                        "id": "list",
                        "path": "/message",
                        "method": "GET",
                        "headers": client_headers,
                        "attack": {
                            "mode": "dual_limit",
                            "resultsPath": "messages",
                            "limitParam": "limit",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "messages_app_dual_limit",
                "steps": [
                    {
                        "id": "list",
                        "path": "/application/1/message",
                        "method": "GET",
                        "headers": client_headers,
                        "attack": {
                            "mode": "dual_limit",
                            "resultsPath": "messages",
                            "limitParam": "limit",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "messages_cursor_explain",
                "description": "Cursor read using since=10000 (not offset pagination).",
                "steps": [
                    {
                        "id": "cursor_page",
                        "path": "/message?limit=50&since=10000",
                        "method": "GET",
                        "headers": client_headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "applications_explain",
                "steps": [
                    {
                        "id": "list",
                        "path": "/application",
                        "method": "GET",
                        "headers": client_headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "clients_explain",
                "steps": [
                    {
                        "id": "list",
                        "path": "/client",
                        "method": "GET",
                        "headers": client_headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "create_message_burst",
                "description": "Concurrent POST /message writes must persist every accepted message.",
                "steps": [
                    {
                        "id": "send",
                        "path": "/message",
                        "method": "POST",
                        "headers": app_headers,
                        "body": {
                            "title": "burst-probe",
                            "message": "synthetic burst payload",
                            "priority": 2,
                        },
                        "setupSql": "DELETE FROM messages WHERE title = 'burst-probe'",
                        "expectStatus": [200],
                        "attack": {"mode": "same_key_burst", "concurrency": 10},
                    }
                ],
                "invariants": [
                    {
                        "id": "all_accepted_messages_persisted",
                        "sql": "SELECT COUNT(*) FROM messages WHERE title = 'burst-probe'",
                        "expect": "${accepted}",
                    }
                ],
            },
        ]
        checks.append({
                "id": "messages_cursor",
                "steps": [{
                    "id": "history",
                    "path": "/message?since=20001",
                    "method": "GET",
                    "headers": client_headers,
                    "attack": {"mode": "pagination", "cursorParam": "since",
                               "cursorPath": "paging.since", "resultsPath": "messages",
                               "pageSize": 200, "maxPages": 100, "uniqueIds": True},
                }],
            })
        flows.write_text(
            json.dumps({"schemaHash": digest, "flows": checks}, indent=2) + "\n",
            encoding="utf-8",
        )
    except BaseException:
        config.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
