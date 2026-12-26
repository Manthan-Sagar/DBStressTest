"""Prepare the local PLANKA v2.3.1 checkout. Upstream application code is never patched."""
from __future__ import annotations

import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-planka"
PREBUILD = APP / ".dbcheck" / "planka-prebuild" / "planka"
REV = "27219fd3635e695b2ec4e2a9d9ed6bec6560370f"

sys.path.insert(0, str(HERE))
import target  # noqa: E402


def prepare() -> None:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip()
    if head != REV:
        raise RuntimeError(f"Expected PLANKA v2.3.1 ({REV}), got {head}")
    if not (PREBUILD / "app.js").is_file():
        raise RuntimeError(f"Missing PLANKA prebuild at {PREBUILD}")
    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Use the existing configuration")

    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-planka-pg16", "port": 55444},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 60000,
            "healthPath": "/api/bootstrap",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 180000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    try:
        subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf-8")
        digest = re.search(r"schemaHash: `(sha256:\w+)`", brief)[1]

        api_key = "pk_" + secrets.token_urlsafe(32)
        headers = {"x-api-key": api_key}

        reset_card_1_sql = (
            f"UPDATE card SET list_id = {target.LIST_TODO_ID}, prev_list_id = NULL, "
            f"is_closed = false, position = 65536.0 WHERE id = {target.MOVE_CARD_1_ID}; "
            f"UPDATE card c SET position = s.pos FROM ("
            f"SELECT id, ROW_NUMBER() OVER (ORDER BY id) * 65536.0 AS pos "
            f"FROM card WHERE list_id = {target.LIST_IN_PROGRESS_ID}"
            f") s WHERE c.id = s.id; "
            f"DELETE FROM action WHERE card_id = {target.MOVE_CARD_1_ID}"
        )
        reset_card_2_sql = (
            f"UPDATE card SET list_id = {target.LIST_TODO_ID}, prev_list_id = NULL, "
            f"is_closed = false, position = 131072.0 WHERE id = {target.MOVE_CARD_2_ID}; "
            f"UPDATE card c SET position = s.pos FROM ("
            f"SELECT id, ROW_NUMBER() OVER (ORDER BY id) * 65536.0 AS pos "
            f"FROM card WHERE list_id = {target.LIST_DONE_ID}"
            f") s WHERE c.id = s.id; "
            f"DELETE FROM action WHERE card_id = {target.MOVE_CARD_2_ID}"
        )

        checks = [
            {
                "id": "board_show_explain",
                "description": "Explain probe for full kanban board fetch including lists and cards.",
                "steps": [
                    {
                        "id": "board",
                        "path": f"/api/boards/{target.BOARD_ID}",
                        "method": "GET",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "list_show_explain",
                "description": "Explain probe for finite list fetch including cards and relations.",
                "steps": [
                    {
                        "id": "list",
                        "path": f"/api/lists/{target.LIST_TODO_ID}",
                        "method": "GET",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "move_card_same_list_burst",
                "description": "Concurrent moves of card 100001 into list 1002 at position 65536 must preserve membership and distinct positions.",
                "steps": [
                    {
                        "id": "move",
                        "path": f"/api/cards/{target.MOVE_CARD_1_ID}",
                        "method": "PATCH",
                        "headers": headers,
                        "body": {"listId": str(target.LIST_IN_PROGRESS_ID), "position": 65536},
                        "setupSql": reset_card_1_sql,
                        "expectStatus": [200],
                        "attack": {"mode": "same_key_burst", "concurrency": 12},
                    }
                ],
                "invariants": [
                    {
                        "id": "card_in_target_list",
                        "sql": (
                            f"SELECT COUNT(*) FROM card "
                            f"WHERE id = {target.MOVE_CARD_1_ID} AND list_id = {target.LIST_IN_PROGRESS_ID}"
                        ),
                        "expect": 1,
                    },
                    {
                        "id": "board_card_count_preserved",
                        "sql": f"SELECT COUNT(*) FROM card WHERE board_id = {target.BOARD_ID}",
                        "expect": 2000,
                    },
                    {
                        "id": "card_list_belongs_to_board",
                        "sql": (
                            f"SELECT COUNT(*) FROM card c JOIN list l ON l.id = c.list_id "
                            f"WHERE c.id = {target.MOVE_CARD_1_ID} AND c.board_id = l.board_id"
                        ),
                        "expect": 1,
                    },
                    {
                        "id": "target_list_positions_distinct",
                        "sql": (
                            f"SELECT COUNT(*) - COUNT(DISTINCT position) FROM card "
                            f"WHERE list_id = {target.LIST_IN_PROGRESS_ID}"
                        ),
                        "expect": 0,
                    },
                ],
            },
            {
                "id": "move_card_closed_list_burst",
                "description": "Concurrent moves of card 100002 into closed list 1003 must persist list membership, is_closed, and distinct positions.",
                "steps": [
                    {
                        "id": "move",
                        "path": f"/api/cards/{target.MOVE_CARD_2_ID}",
                        "method": "PATCH",
                        "headers": headers,
                        "body": {"listId": str(target.LIST_DONE_ID), "position": 65536},
                        "setupSql": reset_card_2_sql,
                        "expectStatus": [200],
                        "attack": {"mode": "same_key_burst", "concurrency": 12},
                    }
                ],
                "invariants": [
                    {
                        "id": "card_in_done_list",
                        "sql": (
                            f"SELECT COUNT(*) FROM card "
                            f"WHERE id = {target.MOVE_CARD_2_ID} AND list_id = {target.LIST_DONE_ID} "
                            f"AND is_closed = true"
                        ),
                        "expect": 1,
                    },
                    {
                        "id": "board_card_count_preserved",
                        "sql": f"SELECT COUNT(*) FROM card WHERE board_id = {target.BOARD_ID}",
                        "expect": 2000,
                    },
                    {
                        "id": "done_list_positions_distinct",
                        "sql": (
                            f"SELECT COUNT(*) - COUNT(DISTINCT position) FROM card "
                            f"WHERE list_id = {target.LIST_DONE_ID}"
                        ),
                        "expect": 0,
                    },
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
