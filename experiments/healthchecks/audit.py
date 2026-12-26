"""Independent SQL/HTTP smoke test and workload audit for Healthchecks v5.1."""
import concurrent.futures
import json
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
from dbcheck.runtime.template_db import (
    apply_migrations,
    create_managed_db,
    drop_managed_db,
    freeze_template,
)
from dbcheck.seed.custom import run_custom_seed

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-healthchecks"
NAME = "dbcheck_tmp_healthchecks_audit"
TPL_EMPTY = "dbcheck_tpl_empty"
TPL_SCALE = "dbcheck_tpl_scale"
TARGET_CHECK_UUID = "00000000-0000-4000-8000-000000000001"
HISTORY_CHECK_UUID = "00000000-0000-4000-8000-000000000002"


def ensure_scale_template(pg_cfg, cfg: DbcheckConfig) -> int:
    with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (TPL_SCALE,)
        ).fetchone()
    if exists and "--reseed" not in sys.argv:
        with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
            conn.execute(f"ALTER DATABASE {TPL_SCALE} WITH IS_TEMPLATE false ALLOW_CONNECTIONS true")
        try:
            with psycopg.connect(build_dsn(pg_cfg, TPL_SCALE), autocommit=True) as db:
                return int(db.execute("SELECT COUNT(*) FROM api_check").fetchone()[0])
        finally:
            freeze_template(pg_cfg, TPL_SCALE)

    drop_managed_db(pg_cfg, TPL_EMPTY)
    create_managed_db(pg_cfg, TPL_EMPTY, role="tpl_empty")
    apply_migrations(
        pg_cfg,
        TPL_EMPTY,
        APP,
        sql_dir=cfg.migrations.sql_dir,
        command=cfg.migrations.command,
        timeout_ms=cfg.migrations.timeout_ms,
    )
    freeze_template(pg_cfg, TPL_EMPTY)

    drop_managed_db(pg_cfg, TPL_SCALE)
    create_managed_db(pg_cfg, TPL_SCALE, role="tpl_scale", template=TPL_EMPTY)
    run_custom_seed(
        pg_cfg,
        TPL_SCALE,
        APP,
        cfg.seed.custom_seed_command,
        "scale",
        cfg.seed.scale_rows_per_root_table,
        cfg.seed.prng_seed,
    )
    freeze_template(pg_cfg, TPL_SCALE)
    with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
        conn.execute(f"ALTER DATABASE {TPL_SCALE} WITH IS_TEMPLATE false ALLOW_CONNECTIONS true")
    try:
        with psycopg.connect(build_dsn(pg_cfg, TPL_SCALE), autocommit=True) as db:
            return int(db.execute("SELECT COUNT(*) FROM api_check").fetchone()[0])
    finally:
        freeze_template(pg_cfg, TPL_SCALE)


def trace_get(client: httpx.Client, observer: psycopg.Connection, container: str, path: str) -> dict:
    token = uuid.uuid4().hex
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}start'; END $$")
    resp = client.get(path)
    resp.raise_for_status()
    data = resp.json()
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}end'; END $$")

    raw = subprocess.run(
        ["docker", "logs", "--tail", "3000", container],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    combined = raw.stdout + "\n" + raw.stderr
    assert token + "start" in combined and token + "end" in combined
    segment = combined.split(token + "start")[-1].split(token + "end")[0]
    sql_verbs = re.findall(
        r"LOG:\s+(?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH)\b",
        segment,
        re.I,
    )
    temp_files = [int(n) for n in re.findall(r"temporary file:.*?size (\d+)", segment)]
    plans = []
    decoder = json.JSONDecoder()
    for match in re.finditer(r"plan:\s*", segment):
        plan = decoder.raw_decode(segment, match.end())[0]
        qtext = plan.get("Query Text", "")
        if "api_check" not in qtext and "api_ping" not in qtext:
            continue
        scan_nodes = []
        stack = [plan["Plan"]]
        while stack:
            node = stack.pop()
            if node.get("Relation Name") or node.get("Node Type") in ("Sort", "Limit"):
                scan_nodes.append(
                    {
                        "nodeType": node.get("Node Type"),
                        "relation": node.get("Relation Name"),
                        "indexName": node.get("Index Name"),
                        "actualRows": node.get("Actual Rows"),
                        "rowsRemovedByFilter": node.get("Rows Removed by Filter", 0),
                        "sharedHitBlocks": node.get("Shared Hit Blocks", 0),
                        "sharedReadBlocks": node.get("Shared Read Blocks", 0),
                        "tempWrittenBlocks": node.get("Temp Written Blocks", 0),
                        "actualTotalTimeMs": node.get("Actual Total Time"),
                    }
                )
            stack.extend(node.get("Plans", []))
        plans.append({"query": re.sub(r"\s+", " ", qtext).strip()[:200], "nodes": scan_nodes})
    key = next((k for k in ("checks", "pings", "flips", "channels") if k in data), None)
    return {
        "status": resp.status_code,
        "returned": len(data[key]) if key else None,
        "statementCount": len(sql_verbs),
        "statements": sql_verbs,
        "tempFileBytes": temp_files,
        "plans": plans,
    }


def reset_target(db: psycopg.Connection, check_id: int) -> None:
    db.execute("DELETE FROM api_ping WHERE owner_id = %s", (check_id,))
    db.execute("DELETE FROM api_flip WHERE owner_id = %s", (check_id,))
    db.execute(
        """
        UPDATE api_check
        SET n_pings = 0, status = 'new', last_ping = NULL, last_start = NULL,
            last_start_rid = NULL, last_duration = NULL, alert_after = NULL
        WHERE id = %s
        """,
        (check_id,),
    )


def main() -> int:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf-8"))
    flows = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf-8"))
    by_id = {f["id"]: f for f in flows["flows"]}
    headers = by_id["checks_list_explain"]["steps"][0]["headers"]

    pg, pg_version = ensure_postgres(cfg.postgres)
    ensure_scale_template(pg, cfg)

    create_managed_db(pg, NAME, template=TPL_SCALE)
    try:
        with psycopg.connect(build_dsn(pg), autocommit=True) as observer:
            for setting in (
                "log_statement='all'",
                "log_temp_files=0",
                "log_parameter_max_length=0",
                "auto_explain.log_min_duration='0ms'",
            ):
                observer.execute(f"ALTER DATABASE {NAME} SET {setting}")

            with start_app(cfg.app, pg, NAME, APP) as server, psycopg.connect(
                build_dsn(pg, NAME), autocommit=True
            ) as db, httpx.Client(
                base_url=server.base_url, headers=headers, timeout=30, trust_env=False
            ) as client, httpx.Client(
                base_url=server.base_url, timeout=30, trust_env=False
            ) as ping_client:
                health = ping_client.get("/health")
                health.raise_for_status()
                unauth_status = ping_client.get("/api/v3/checks/").status_code

                counts = {
                    "users": int(db.execute("SELECT COUNT(*) FROM auth_user").fetchone()[0]),
                    "projects": int(db.execute("SELECT COUNT(*) FROM accounts_project").fetchone()[0]),
                    "checks": int(db.execute("SELECT COUNT(*) FROM api_check").fetchone()[0]),
                    "pings": int(db.execute("SELECT COUNT(*) FROM api_ping").fetchone()[0]),
                    "channels": int(db.execute("SELECT COUNT(*) FROM api_channel").fetchone()[0]),
                    "notifications": int(db.execute("SELECT COUNT(*) FROM api_notification").fetchone()[0]),
                }
                indexes = [
                    r[0]
                    for r in db.execute(
                        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND tablename IN ('api_check', 'api_ping', 'api_flip', 'accounts_project') ORDER BY tablename, indexname"
                    ).fetchall()
                ]
                target_id = int(
                    db.execute("SELECT id FROM api_check WHERE code = %s", (TARGET_CHECK_UUID,)).fetchone()[0]
                )
                ping_limit = int(
                    db.execute(
                        "SELECT p.ping_log_limit FROM accounts_profile p JOIN accounts_project pr ON pr.owner_id = p.user_id JOIN api_check c ON c.project_id = pr.id WHERE c.id = %s",
                        (target_id,),
                    ).fetchone()[0]
                )

                # Warm up connection & read endpoints.
                client.get("/api/v3/checks/").raise_for_status()
                endpoints = {
                    path: trace_get(client, observer, pg.container_name, path)
                    for path in (
                        "/api/v3/checks/",
                        "/api/v3/checks/?tag=local",
                        f"/api/v3/checks/{HISTORY_CHECK_UUID}/pings/",
                        f"/api/v3/checks/{HISTORY_CHECK_UUID}/flips/",
                        "/api/v3/channels/",
                    )
                }

                # Parallel success pings (20 concurrent) within retention.
                reset_target(db, target_id)
                def send_ping(_: int) -> int:
                    r = ping_client.post(f"/ping/{TARGET_CHECK_UUID}")
                    return r.status_code

                with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
                    statuses = list(pool.map(send_ping, range(20)))
                n_pings, status_after = db.execute(
                    "SELECT n_pings, status FROM api_check WHERE id = %s", (target_id,)
                ).fetchone()
                stored_seq = [
                    r[0]
                    for r in db.execute(
                        "SELECT n FROM api_ping WHERE owner_id = %s ORDER BY n ASC", (target_id,)
                    ).fetchall()
                ]
                api_pings = client.get(f"/api/v3/checks/{TARGET_CHECK_UUID}/pings/").raise_for_status().json()["pings"]
                flips_after_burst = int(
                    db.execute("SELECT COUNT(*) FROM api_flip WHERE owner_id = %s", (target_id,)).fetchone()[0]
                )
                parallel_result = {
                    "sent": 20,
                    "accepted200": sum(1 for s in statuses if s == 200),
                    "statuses": statuses,
                    "checkNPings": int(n_pings),
                    "checkStatus": status_after,
                    "storedPingCount": len(stored_seq),
                    "exactSequence1To20": stored_seq == list(range(1, 21)),
                    "apiPingsReturned": len(api_pings),
                    "flipsCreated": flips_after_burst,
                }

                # Retention boundary test: send 115 pings (prune runs on ping #100 with ping_log_limit=100).
                reset_target(db, target_id)
                with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                    ret_statuses = list(pool.map(send_ping, range(115)))
                ret_n_pings = int(
                    db.execute("SELECT n_pings FROM api_check WHERE id = %s", (target_id,)).fetchone()[0]
                )
                ret_stored_seq = [
                    r[0]
                    for r in db.execute(
                        "SELECT n FROM api_ping WHERE owner_id = %s ORDER BY n ASC", (target_id,)
                    ).fetchall()
                ]
                ret_api_pings = client.get(
                    f"/api/v3/checks/{TARGET_CHECK_UUID}/pings/"
                ).raise_for_status().json()["pings"]
                retention_result = {
                    "pingLogLimit": ping_limit,
                    "sent": 115,
                    "accepted200": sum(1 for s in ret_statuses if s == 200),
                    "checkNPings": ret_n_pings,
                    "storedPingCount": len(ret_stored_seq),
                    "storedMinN": ret_stored_seq[0] if ret_stored_seq else None,
                    "storedMaxN": ret_stored_seq[-1] if ret_stored_seq else None,
                    "apiPingsReturned": len(ret_api_pings),
                }
                reset_target(db, target_id)

                result = {
                    "target": "healthchecks/healthchecks v5.1",
                    "commit": "484ecda4c6e0ff5779ee417811d58ccfb72c9803",
                    "pgVersion": pg_version,
                    "port": pg.port,
                    "health": health.text,
                    "unauthStatus": unauth_status,
                    "counts": counts,
                    "indexes": indexes,
                    "endpoints": endpoints,
                    "parallelSuccessPings": parallel_result,
                    "retentionBoundary": retention_result,
                    "notificationsAfterPings": int(
                        db.execute("SELECT COUNT(*) FROM api_notification").fetchone()[0]
                    ),
                }

        (HERE / "observations.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 0
    finally:
        drop_managed_db(pg, NAME)


if __name__ == "__main__":
    raise SystemExit(main())
