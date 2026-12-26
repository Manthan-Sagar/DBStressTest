"""Prepare the local Healthchecks v5.1 checkout. Test application code is never patched."""
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-healthchecks"
PY = APP / ".venv" / "Scripts" / "python.exe"
REV = "484ecda4c6e0ff5779ee417811d58ccfb72c9803"
TARGET_CHECK_UUID = "00000000-0000-4000-8000-000000000001"
HISTORY_CHECK_UUID = "00000000-0000-4000-8000-000000000002"


def prepare() -> None:
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip() != REV:
        raise RuntimeError("Expected Healthchecks v5.1")
    if not PY.is_file():
        raise RuntimeError(f"Install Healthchecks dependencies into {PY.parents[1]} first")
    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Use the existing configuration")

    cmd = f'"{PY}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-healthchecks-pg16", "port": 55438},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 60000,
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

        # Healthchecks requires API keys of length exactly 32.
        headers = {"X-Api-Key": secrets.token_hex(16)}
        reset_sql = (
            f"DELETE FROM api_ping WHERE owner_id = (SELECT id FROM api_check WHERE code = '{TARGET_CHECK_UUID}'); "
            f"DELETE FROM api_flip WHERE owner_id = (SELECT id FROM api_check WHERE code = '{TARGET_CHECK_UUID}'); "
            f"UPDATE api_check SET n_pings = 0, status = 'new', last_ping = NULL, "
            f"last_start = NULL, last_start_rid = NULL, last_duration = NULL, alert_after = NULL "
            f"WHERE code = '{TARGET_CHECK_UUID}'"
        )
        checks = [
            {
                "id": "parallel_ping_burst",
                "description": "20 concurrent success pings must persist every accepted event within retention.",
                "steps": [
                    {
                        "id": "ping",
                        "path": f"/ping/{TARGET_CHECK_UUID}",
                        "method": "POST",
                        "setupSql": reset_sql,
                        "expectStatus": [200],
                        "attack": {"mode": "same_key_burst", "concurrency": 20},
                    }
                ],
                "invariants": [
                    {
                        "id": "n_pings_matches_burst",
                        "sql": f"SELECT n_pings FROM api_check WHERE code = '{TARGET_CHECK_UUID}'",
                        "expect": "${accepted}",
                    },
                    {
                        "id": "stored_ping_rows_match_burst",
                        "sql": (
                            f"SELECT COUNT(*) FROM api_ping "
                            f"WHERE owner_id = (SELECT id FROM api_check WHERE code = '{TARGET_CHECK_UUID}')"
                        ),
                        "expect": "${accepted}",
                    },
                ],
            },
            {
                "id": "checks_list_explain",
                "steps": [
                    {
                        "id": "list",
                        "path": "/api/v3/checks/",
                        "method": "GET",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "checks_tag_filter_explain",
                "steps": [
                    {
                        "id": "list_tag",
                        "path": "/api/v3/checks/?tag=local",
                        "method": "GET",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "pings_history_explain",
                "steps": [
                    {
                        "id": "pings",
                        "path": f"/api/v3/checks/{HISTORY_CHECK_UUID}/pings/",
                        "method": "GET",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "flips_explain",
                "steps": [
                    {
                        "id": "flips",
                        "path": f"/api/v3/checks/{HISTORY_CHECK_UUID}/flips/",
                        "method": "GET",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "channels_explain",
                "steps": [
                    {
                        "id": "channels",
                        "path": "/api/v3/channels/",
                        "method": "GET",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
        ]
        from copy import deepcopy
        pair = deepcopy(checks[0])
        pair.update(id="two_pings", description="Two simultaneous pings")
        pair["steps"][0]["attack"]["concurrency"] = 2
        checks.append(pair)
        flows.write_text(
            json.dumps({"schemaHash": digest, "flows": checks}, indent=2) + "\n",
            encoding="utf-8",
        )
    except BaseException:
        config.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
