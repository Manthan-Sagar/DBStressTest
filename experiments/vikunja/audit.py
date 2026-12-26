"""Independent HTTP + SQL audit for Vikunja v2.9.1 against PostgreSQL 16."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

import httpx
import psycopg

from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-vikunja"
TARGET = HERE / "target.py"
DB_NAME = "dbcheck_tmp_vikunja_audit"


def _auth_header() -> dict[str, str]:
    flows = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf8"))["flows"]
    return dict(flows[0]["steps"][0]["headers"])


def _seed_temp_db(pg, dbname: str) -> None:
    env = os.environ.copy()
    dsn = build_dsn(pg, dbname)
    env.update(
        DATABASE_URL=dsn,
        PGHOST=pg.host,
        PGPORT=str(pg.port),
        PGDATABASE=dbname,
        PGUSER=pg.user,
        PGPASSWORD=pg.password,
        DBCHECK_SCALE_ROWS="2000",
    )
    subprocess.run([sys.executable, str(TARGET), "migrate"], env=env, check=True)
    subprocess.run([sys.executable, str(TARGET), "seed"], env=env, check=True)


def _trace_get(client: httpx.Client, observer: psycopg.Connection, container: str, path: str):
    token = uuid.uuid4().hex
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}start'; END $$")
    resp = client.get(path)
    if resp.status_code >= 400:
        raise RuntimeError(f"GET {path} -> HTTP {resp.status_code}: {resp.text[:400]}")
    data = resp.json()
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}end'; END $$")
    raw = subprocess.run(
        ["docker", "logs", "--tail", "2500", container],
        check=True,
        capture_output=True,
        encoding="utf8",
        errors="replace",
    )
    combined = raw.stdout + "\n" + raw.stderr
    assert token + "start" in combined and token + "end" in combined
    segment = combined.split(token + "start")[-1].split(token + "end")[0]
    sql = re.findall(
        r"LOG:  (?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH)\b",
        segment,
        re.I,
    )
    temp_files = [int(n) for n in re.findall(r"temporary file:.*?size (\d+)", segment)]
    return data, sql, temp_files


def _board_task_buckets(client: httpx.Client, view_id: int) -> dict[int, list[int]]:
    resp = client.get(f"/api/v1/projects/1/views/{view_id}/tasks?per_page=50&page=1")
    resp.raise_for_status()
    membership: dict[int, list[int]] = {}
    for bucket in resp.json():
        bid = bucket["id"]
        for task in bucket.get("tasks") or []:
            membership.setdefault(task["id"], []).append(bid)
    return membership


def _move(base_url: str, headers: dict[str, str], view_id: int, bucket_id: int, task_id: int) -> tuple[int, int, str]:
    with httpx.Client(base_url=base_url, headers=headers, timeout=20, trust_env=False) as c:
        r = c.post(
            f"/api/v1/projects/1/views/{view_id}/buckets/{bucket_id}/tasks",
            json={"task_id": task_id, "bucket_id": bucket_id, "project_view_id": view_id},
        )
        return task_id, r.status_code, r.text[:160]


def audit(base_url: str, headers: dict[str, str], db: psycopg.Connection, observer: psycopg.Connection, container: str) -> dict:
    out: dict = {}
    with httpx.Client(base_url=base_url, headers=headers, timeout=20, trust_env=False) as client:
        # 1. Statement counts and temp files for board & flat task endpoints.
        for name, path in (
            ("board_5", "/api/v1/projects/1/views/1/tasks?per_page=5&page=1"),
            ("board_50", "/api/v1/projects/1/views/1/tasks?per_page=50&page=1"),
            ("tasks_5", "/api/v1/projects/1/tasks?per_page=5&page=1"),
            ("tasks_50", "/api/v1/projects/1/tasks?per_page=50&page=1"),
            ("buckets_count", "/api/v1/projects/1/views/1/buckets?expand=count"),
        ):
            data, sql, temp_files = _trace_get(client, observer, container, path)
            out[name] = {
                "statements": len(sql),
                "tempFileBytes": temp_files,
                "returnedItems": len(data) if isinstance(data, list) else 1,
            }

        # 2. Pagination check on flat project tasks (pages 1..4 of size 50).
        expected_ids = [
            r[0] for r in db.execute("SELECT id FROM tasks WHERE project_id=1 ORDER BY id ASC LIMIT 200")
        ]
        seen_ids = []
        for page in range(1, 5):
            r = client.get(f"/api/v1/projects/1/tasks?per_page=50&page={page}")
            r.raise_for_status()
            seen_ids.extend(item["id"] for item in r.json())
        out["pagination_page1_4"] = {
            "returned": len(seen_ids),
            "distinct": len(set(seen_ids)),
            "exactMatchAsc": seen_ids == expected_ids,
        }

        # 3. Single-task done-bucket control move (1 -> 3 Done -> 1 To Do).
        db.execute("UPDATE task_buckets SET bucket_id=1 WHERE task_id=1 AND project_view_id=1")
        db.execute("UPDATE tasks SET done=false, done_at=NULL WHERE id=1")
        r_done = client.post(
            "/api/v1/projects/1/views/1/buckets/3/tasks",
            json={"task_id": 1, "bucket_id": 3, "project_view_id": 1},
        )
        r_done.raise_for_status()
        state_done = db.execute(
            "SELECT tb.bucket_id, t.done FROM task_buckets tb JOIN tasks t ON t.id=tb.task_id "
            "WHERE tb.task_id=1 AND tb.project_view_id=1"
        ).fetchone()
        r_back = client.post(
            "/api/v1/projects/1/views/1/buckets/1/tasks",
            json={"task_id": 1, "bucket_id": 1, "project_view_id": 1},
        )
        r_back.raise_for_status()
        state_back = db.execute(
            "SELECT tb.bucket_id, t.done FROM task_buckets tb JOIN tasks t ON t.id=tb.task_id "
            "WHERE tb.task_id=1 AND tb.project_view_id=1"
        ).fetchone()
        out["done_bucket_control"] = {
            "afterMoveToDone": {"bucket_id": state_done[0], "done": state_done[1]},
            "afterMoveToTodo": {"bucket_id": state_back[0], "done": state_back[1]},
        }

        # 4. Concurrent conflicting moves of task 1 across buckets 1, 2, 3 (Done).
        rounds_ok = 0
        done_mismatches = 0
        http_sql_mismatches = 0
        dup_memberships = 0
        final_buckets: dict[str, int] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            for _ in range(10):
                db.execute("UPDATE task_buckets SET bucket_id=1 WHERE task_id=1 AND project_view_id=1")
                db.execute("UPDATE tasks SET done=false, done_at=NULL WHERE id=1")
                futs = [pool.submit(_move, base_url, headers, 1, b, 1) for b in (1, 2, 3)]
                results = [f.result() for f in futs]
                statuses = [s for _, s, _ in results]
                rows = db.execute(
                    "SELECT bucket_id FROM task_buckets WHERE task_id=1 AND project_view_id=1"
                ).fetchall()
                done = db.execute("SELECT done FROM tasks WHERE id=1").fetchone()[0]
                membership = _board_task_buckets(client, 1)
                http_buckets = membership.get(1, [])
                if len(rows) != 1:
                    dup_memberships += 1
                sql_bucket = rows[0][0] if rows else None
                final_buckets[str(sql_bucket)] = final_buckets.get(str(sql_bucket), 0) + 1
                if http_buckets != [sql_bucket]:
                    http_sql_mismatches += 1
                if (sql_bucket == 3) != bool(done):
                    done_mismatches += 1
                if all(s == 200 for s in statuses) and len(rows) == 1 and http_buckets == [sql_bucket] and (sql_bucket == 3) == bool(done):
                    rounds_ok += 1
        out["concurrent_same_task_moves"] = {
            "rounds": 10,
            "roundsOk": rounds_ok,
            "dupMemberships": dup_memberships,
            "httpSqlMismatches": http_sql_mismatches,
            "doneMismatches": done_mismatches,
            "finalBucketCounts": final_buckets,
        }

        # 5. Concurrent multi-task moves (tasks 1..9 spread across buckets 1, 2, 3).
        targets = {i: ((i - 1) % 3) + 1 for i in range(1, 10)}
        db.execute("UPDATE task_buckets SET bucket_id=1 WHERE task_id BETWEEN 1 AND 9 AND project_view_id=1")
        db.execute("UPDATE tasks SET done=false, done_at=NULL WHERE id BETWEEN 1 AND 9")
        with concurrent.futures.ThreadPoolExecutor(max_workers=9) as pool:
            futs = [pool.submit(_move, base_url, headers, 1, b, tid) for tid, b in targets.items()]
            multi_res = [f.result() for f in futs]
        sql_rows = db.execute(
            "SELECT tb.task_id, tb.bucket_id, t.done FROM task_buckets tb "
            "JOIN tasks t ON t.id=tb.task_id "
            "WHERE tb.project_view_id=1 AND tb.task_id BETWEEN 1 AND 9 ORDER BY tb.task_id"
        ).fetchall()
        membership = _board_task_buckets(client, 1)
        exact_target = all(r[1] == targets[r[0]] for r in sql_rows) and len(sql_rows) == 9
        exact_done = all((r[1] == 3) == bool(r[2]) for r in sql_rows)
        exact_http = all(membership.get(tid, []) == [targets[tid]] for tid in targets)
        out["concurrent_multi_task_moves"] = {
            "all200": all(s == 200 for _, s, _ in multi_res),
            "sqlRows": len(sql_rows),
            "exactTargetBuckets": exact_target,
            "exactDoneFlags": exact_done,
            "exactHttpBoardView": exact_http,
        }

        # 6. Concurrent WIP-limit enforcement (View 2, Bucket 5 limit=2, 8 tasks racing).
        db.execute("UPDATE task_buckets SET bucket_id=4 WHERE project_view_id=2")
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_move, base_url, headers, 2, 5, tid) for tid in range(11, 19)]
            wip_res = [f.result() for f in futs]
        status_counts: dict[str, int] = {}
        for _, status, _ in wip_res:
            status_counts[str(status)] = status_counts.get(str(status), 0) + 1
        stored_in_limited = db.execute(
            "SELECT count(*) FROM task_buckets WHERE project_view_id=2 AND bucket_id=5"
        ).fetchone()[0]
        sample_err = next((msg for _, s, msg in wip_res if s != 200), None)
        out["concurrent_wip_limit"] = {
            "bucketLimit": 2,
            "racers": 8,
            "statusCounts": status_counts,
            "storedCount": stored_in_limited,
            "limitEnforced": stored_in_limited == 2 and status_counts.get("200") == 2,
            "sampleRejection": sample_err,
        }
    return out


def main() -> None:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf8"))
    headers = _auth_header()
    pg, pg_version = ensure_postgres(cfg.postgres)
    drop_managed_db(pg, DB_NAME)
    create_managed_db(pg, DB_NAME, role="tmp")
    try:
        _seed_temp_db(pg, DB_NAME)
        with psycopg.connect(build_dsn(pg), autocommit=True) as observer:
            observer.execute(f"ALTER DATABASE {DB_NAME} SET log_statement='all'")
            observer.execute(f"ALTER DATABASE {DB_NAME} SET log_temp_files=0")
            observer.execute(f"ALTER DATABASE {DB_NAME} SET log_parameter_max_length=0")
            with start_app(cfg.app, pg, DB_NAME, APP) as server, psycopg.connect(
                build_dsn(pg, DB_NAME), autocommit=True
            ) as db:
                result = audit(server.base_url, headers, db, observer, pg.container_name)
                result["pgVersion"] = pg_version
                out_dir = HERE / ".dbcheck"
                out_dir.mkdir(exist_ok=True)
                (out_dir / "audit.json").write_text(json.dumps(result, indent=2), encoding="utf8")
                print(json.dumps(result, indent=2))
    finally:
        drop_managed_db(pg, DB_NAME)


if __name__ == "__main__":
    main()
