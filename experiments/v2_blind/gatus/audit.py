"""Independent HTTP+SQL audit for Gatus blind benchmark."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

import psycopg

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db

HERE = Path(__file__).resolve().parent
APP = HERE.parents[3] / "dbcheck-v2-gatus"
TARGET = HERE / "target.py"
PORT = 18202


def _req(method: str, path: str, headers: dict | None = None):
    r = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main() -> int:
    pg, _ = ensure_postgres(PostgresConfig())
    dbname = "dbcheck_tmp_gatus_audit"
    drop_managed_db(pg, dbname)
    create_managed_db(pg, dbname, role="audit")
    dsn = build_dsn(pg, dbname)
    env = os.environ.copy()
    env.update({
        "PGHOST": "127.0.0.1", "PGPORT": str(pg.port), "PGUSER": pg.user,
        "PGPASSWORD": pg.password, "PGDATABASE": dbname, "DATABASE_URL": dsn,
        "PORT": str(PORT),
    })
    subprocess.check_call([sys.executable, str(TARGET), "migrate"], env=env)
    subprocess.check_call([sys.executable, str(TARGET), "seed"], env=env)
    tok = json.loads((APP / ".dbcheck" / "secrets.json").read_text(encoding="utf-8"))["pushToken"]

    with psycopg.connect(dsn) as db:
        pre_endpoints = db.execute("SELECT count(*) FROM endpoints").fetchone()[0]
        pre_results = db.execute("SELECT count(*) FROM endpoint_results").fetchone()[0]
        pre_conditions = db.execute("SELECT count(*) FROM endpoint_result_conditions").fetchone()[0]
        pre_events = db.execute("SELECT count(*) FROM endpoint_events").fetchone()[0]

    proc = subprocess.Popen([sys.executable, str(TARGET), "serve"], env=env)
    try:
        for _ in range(45):
            time.sleep(0.5)
            try:
                s, _ = _req("GET", "/api/v1/endpoints/statuses")
                if s == 200:
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("Gatus did not start")
        time.sleep(2.0)

        with psycopg.connect(dsn) as db:
            post_endpoints = db.execute("SELECT count(*) FROM endpoints").fetchone()[0]
            post_results = db.execute("SELECT count(*) FROM endpoint_results").fetchone()[0]
            post_conditions = db.execute("SELECT count(*) FROM endpoint_result_conditions").fetchone()[0]
            post_events = db.execute("SELECT count(*) FROM endpoint_events").fetchone()[0]

        obs: dict = {
            "startupPruning": {
                "before": {"endpoints": pre_endpoints, "results": pre_results, "conditions": pre_conditions, "events": pre_events},
                "after": {"endpoints": post_endpoints, "results": post_results, "conditions": post_conditions, "events": post_events},
            }
        }

        hdrs = {"Authorization": f"Bearer {tok}"}

        def push_one(ok: str):
            return _req("POST", f"/api/v1/endpoints/core_api-push/external?success={ok}&duration=25ms", hdrs)[0]

        rounds = []
        for r_idx in range(3):
            payloads = ["true" if i % 2 == 0 else "false" for i in range(10)]
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
                statuses = sorted(ex.map(push_one, payloads))
            accepted = sum(1 for s in statuses if 200 <= s < 300)
            rounds.append({"round": r_idx + 1, "statuses": statuses, "accepted": accepted})

        time.sleep(0.5)
        with psycopg.connect(dsn) as db:
            res_count, succ_count = db.execute(
                "SELECT count(*), COALESCE(SUM(CASE WHEN r.success THEN 1 ELSE 0 END), 0) "
                "FROM endpoint_results r JOIN endpoints e ON e.endpoint_id = r.endpoint_id "
                "WHERE e.endpoint_key = 'core_api-push'"
            ).fetchone()
            up_total, up_succ, up_rt = db.execute(
                "SELECT COALESCE(SUM(u.total_executions), 0), COALESCE(SUM(u.successful_executions), 0), "
                "COALESCE(SUM(u.total_response_time), 0) "
                "FROM endpoint_uptimes u JOIN endpoints e ON e.endpoint_id = u.endpoint_id "
                "WHERE e.endpoint_key = 'core_api-push'"
            ).fetchone()
            evt_count = db.execute(
                "SELECT count(*) FROM endpoint_events ev JOIN endpoints e ON e.endpoint_id = ev.endpoint_id "
                "WHERE e.endpoint_key = 'core_api-push'"
            ).fetchone()[0]
        obs["concurrentPushes"] = {
            "rounds": rounds,
            "totalSent": 30,
            "expectedSuccess": 15,
            "resultsCount": int(res_count),
            "resultsSuccess": int(succ_count),
            "uptimeTotal": int(up_total),
            "uptimeSuccess": int(up_succ),
            "uptimeTotalResponseTime": int(up_rt),
            "eventsCount": int(evt_count),
        }
        s_st, b_st = _req("GET", "/api/v1/endpoints/statuses")
        parsed = json.loads(b_st)
        obs["statusesEndpoint"] = {"status": s_st, "endpointKeys": [x.get("key") for x in parsed]}

        (HERE / "observations.json").write_text(json.dumps(obs, indent=2, default=str) + "\n", encoding="utf-8")
        print(json.dumps(obs, indent=2, default=str))
        return 0
    finally:
        subprocess.run([sys.executable, str(TARGET), "cleanup"], env=env, check=False)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        drop_managed_db(pg, dbname)


if __name__ == "__main__":
    raise SystemExit(main())
