"""Prepare the local Vikunja v2.9.1 checkout without patching upstream source."""
from __future__ import annotations

import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-vikunja"
REV = "69a5f97cf68a876a313444642949f3c3f8d12138"


def prepare() -> None:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip()
    if head != REV:
        raise RuntimeError(f"Expected Vikunja v2.9.1 ({REV}), got {head}")
    config_path = APP / "dbcheck.config.json"
    flows_path = APP / "dbcheck.flows.json"
    if config_path.exists() or flows_path.exists():
        raise RuntimeError("Existing dbcheck config/flows found in ../dbcheck-vikunja")
    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-vikunja-pg16", "port": 55439},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 60000,
            "healthPath": "/health",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 120000},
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
        token = "tk_" + secrets.token_hex(20)
        headers = {"Authorization": f"Bearer {token}"}
        flows = [
            {
                "id": "kanban_board_dual_limit",
                "description": "Compare SQL count on kanban view tasks at per_page=5 vs 50.",
                "steps": [
                    {
                        "id": "board",
                        "method": "GET",
                        "path": "/api/v1/projects/1/views/1/tasks",
                        "headers": headers,
                        "attack": {
                            "mode": "dual_limit",
                            "limitParam": "per_page",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "project_tasks_dual_limit",
                "description": "Compare SQL count on flat project task list at per_page=5 vs 50.",
                "steps": [
                    {
                        "id": "tasks",
                        "method": "GET",
                        "path": "/api/v1/projects/1/tasks",
                        "headers": headers,
                        "attack": {
                            "mode": "dual_limit",
                            "limitParam": "per_page",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "move_task_same_bucket_burst",
                "description": "Concurrent moves of task 1 into bucket 2 must leave one row in task_buckets.",
                "steps": [
                    {
                        "id": "move",
                        "method": "POST",
                        "path": "/api/v1/projects/1/views/1/buckets/2/tasks",
                        "headers": headers,
                        "body": {"task_id": 1, "bucket_id": 2, "project_view_id": 1},
                        "setupSql": (
                            "UPDATE task_buckets SET bucket_id=1 WHERE task_id=1 AND project_view_id=1; "
                            "UPDATE tasks SET done=false, done_at=NULL WHERE id=1"
                        ),
                        "expectStatus": [200],
                        "attack": {"mode": "same_key_burst", "concurrency": 8},
                    }
                ],
                "invariants": [
                    {
                        "id": "single_membership",
                        "sql": "SELECT count(*) FROM task_buckets WHERE task_id=1 AND project_view_id=1",
                        "expect": 1,
                    },
                    {
                        "id": "final_bucket_is_2",
                        "sql": "SELECT bucket_id FROM task_buckets WHERE task_id=1 AND project_view_id=1",
                        "expect": 2,
                    },
                ],
            },
            {
                "id": "move_two_tasks_deadlock_pair",
                "description": "Concurrent moves of tasks 2 and 3 into bucket 2 on view 1.",
                "steps": [
                    {
                        "id": "move",
                        "method": "POST",
                        "path": "/api/v1/projects/1/views/1/buckets/2/tasks",
                        "headers": headers,
                        "body": {"task_id": 2, "bucket_id": 2, "project_view_id": 1},
                        "setupSql": (
                            "UPDATE task_buckets SET bucket_id=1 WHERE task_id IN (2, 3) AND project_view_id=1; "
                            "UPDATE tasks SET done=false, done_at=NULL WHERE id IN (2, 3)"
                        ),
                        "expectStatus": [200],
                        "attack": {
                            "mode": "deadlock_pair",
                            "trials": 10,
                            "pairBodyA": {"task_id": 2, "bucket_id": 2, "project_view_id": 1},
                            "pairBodyB": {"task_id": 3, "bucket_id": 2, "project_view_id": 1},
                        },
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
