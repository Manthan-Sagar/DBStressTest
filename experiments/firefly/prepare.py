"""Prepare the local Firefly III v6.7.24 checkout without patching upstream source."""
from __future__ import annotations

import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-firefly"
STATE = APP / ".dbcheck"
REV = "6534e32814746d805f75b5839fdfee974dd19068"


def prepare() -> None:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip()
    if head != REV:
        raise RuntimeError(f"Expected Firefly III v6.7.24 ({REV}), got {head}")
    config_path = APP / "dbcheck.config.json"
    flows_path = APP / "dbcheck.flows.json"
    if config_path.exists() or flows_path.exists():
        raise RuntimeError("Existing dbcheck config/flows found in ../dbcheck-firefly")
    oauth_path = STATE / "oauth_seed.json"
    if not oauth_path.is_file():
        raise RuntimeError(f"Missing Passport seed metadata: {oauth_path}")
    jwt = json.loads(oauth_path.read_text(encoding="utf8"))["jwt"]
    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-firefly-pg16", "port": 55440},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 120000,
            "healthPath": "/health",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 180000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config_path.write_text(json.dumps(settings, indent=2), encoding="utf8")
    try:
        subprocess.run(
            [sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)],
            check=True,
        )
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf8")
        digest = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]
        headers = {
            "Authorization": f"Bearer {jwt}",
            "Accept": "application/vnd.api+json",
            "Content-Type": "application/json",
        }
        flows = [
            {
                "id": "transactions_dual_limit",
                "description": "Compare SQL count on transfer list at limit=5 vs 50.",
                "steps": [
                    {
                        "id": "list",
                        "method": "GET",
                        "path": "/api/v1/transactions?type=transfer",
                        "headers": headers,
                        "attack": {
                            "mode": "dual_limit",
                            "limitParam": "limit",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "accounts_dual_limit",
                "description": "Compare SQL count on asset account list at limit=5 vs 50.",
                "steps": [
                    {
                        "id": "list",
                        "method": "GET",
                        "path": "/api/v1/accounts?type=asset",
                        "headers": headers,
                        "attack": {
                            "mode": "dual_limit",
                            "limitParam": "limit",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "transfer_same_key_burst",
                "description": "Concurrent same-currency transfers must keep double-entry sum at 0.",
                "steps": [
                    {
                        "id": "transfer",
                        "method": "POST",
                        "path": "/api/v1/transactions",
                        "headers": headers,
                        "body": {
                            "error_if_duplicate_hash": False,
                            "apply_rules": False,
                            "fire_webhooks": False,
                            "transactions": [
                                {
                                    "type": "transfer",
                                    "date": "2026-06-01T12:00:00+00:00",
                                    "amount": "10.00",
                                    "description": "Burst transfer " + secrets.token_hex(4),
                                    "currency_code": "USD",
                                    "source_id": "1",
                                    "destination_id": "2",
                                }
                            ],
                        },
                        "expectStatus": [200],
                        "attack": {"mode": "same_key_burst", "concurrency": 6},
                    }
                ],
                "invariants": [
                    {
                        "id": "double_entry_zero_sum",
                        "sql": "SELECT COALESCE(SUM(amount), 0) FROM transactions WHERE deleted_at IS NULL",
                        "expect": 0,
                    }
                ],
            },
        ]
        flows_path.write_text(
            json.dumps({"schemaHash": digest, "flows": flows}, indent=2),
            encoding="utf8",
        )
    except BaseException:
        config_path.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
