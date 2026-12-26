"""Apply the second-round checks to a prepared fixture without altering auth."""
import json
from pathlib import Path

FLOW_FILE = Path(__file__).resolve().parents[3] / "dbcheck-vikunja" / "dbcheck.flows.json"


def extend(flows):
    by_id = {f["id"]: f for f in flows}
    board = by_id["kanban_board_dual_limit"]
    board["description"] = "Profile the board. The top-level items are buckets."
    board["steps"][0]["attack"] = {"mode": "explain_probe"}
    headers = board["steps"][0]["headers"]
    additions = [
        {
            "id": "task_pages",
            "steps": [{
                "id": "tasks", "method": "GET", "path": "/api/v1/projects/1/tasks",
                "headers": headers,
                "attack": {"mode": "pagination", "resultsPath": "$", "uniqueIds": True,
                           "limitParam": "per_page", "pageParam": "page", "pageSize": 50, "maxPages": 4},
            }],
        },
        {
            "id": "race_same_task",
            "steps": [{
                "id": "move", "method": "POST",
                "path": "/api/v1/projects/1/views/1/buckets/${bucket}/tasks",
                "body": {"task_id": 1, "bucket_id": "${bucket}", "project_view_id": 1},
                "setupSql": by_id["move_task_same_bucket_burst"]["steps"][0]["setupSql"],
                "headers": headers,
                "attack": {"mode": "same_key_burst", "concurrency": 3,
                           "invariantClass": "invariant_violation",
                           "workerVars": [{"bucket": i} for i in (1, 2, 3)]},
            }],
            "invariants": [{
                "id": "one_consistent_membership",
                "sql": "SELECT count(*) = 1 AND bool_and(tb.bucket_id IN (1,2,3) AND "
                       "t.done = (tb.bucket_id = 3)) FROM task_buckets tb JOIN tasks t "
                       "ON t.id=tb.task_id WHERE tb.task_id=1 AND tb.project_view_id=1",
                "expect": True,
            }],
        },
        {
            "id": "bucket_capacity",
            "steps": [{
                "id": "move", "method": "POST",
                "path": "/api/v1/projects/1/views/2/buckets/5/tasks",
                "body": {"task_id": "${task}", "bucket_id": 5, "project_view_id": 2},
                "setupSql": "UPDATE task_buckets SET bucket_id=4 WHERE project_view_id=2",
                "headers": headers, "expectStatus": [200, 412],
                "attack": {"mode": "same_key_burst", "concurrency": 8,
                           "invariantClass": "invariant_violation",
                           "workerVars": [{"task": i} for i in range(11, 19)]},
            }],
            "invariants": [{
                "id": "capacity",
                "sql": "SELECT count(*) FROM task_buckets WHERE project_view_id=2 AND bucket_id=5",
                "expect": 2,
            }, {
                "id": "accepted_matches_memberships",
                "sql": "SELECT count(DISTINCT task_id) FROM task_buckets WHERE project_view_id=2 AND bucket_id=5",
                "expect": "${accepted}",
            }],
        },
    ]
    by_id.update({f["id"]: f for f in additions})
    return list(by_id.values())


if __name__ == "__main__":
    payload = json.loads(FLOW_FILE.read_bytes())
    payload["flows"] = extend(payload["flows"])
    FLOW_FILE.write_text(json.dumps(payload, indent=2), encoding="utf8")
