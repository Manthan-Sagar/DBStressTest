"""Independent SQL/HTTP smoke test and workload audit for Gotify v3.2.0."""
import concurrent.futures
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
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
APP = HERE.parents[2] / "dbcheck-gotify"
NAME = "dbcheck_tmp_gotify_audit"
TPL_EMPTY = "dbcheck_tpl_empty"
TPL_SCALE = "dbcheck_tpl_scale"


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
                return int(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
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
            return int(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0])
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
        ["docker", "logs", "--tail", "2500", container],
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
        if "messages" not in qtext:
            continue
        root = plan["Plan"]
        scan_nodes = []
        stack = [root]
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
    items = data.get("messages", data if isinstance(data, list) else [])
    return {
        "status": resp.status_code,
        "returned": len(items),
        "statementCount": len(sql_verbs),
        "statements": sql_verbs,
        "tempFileBytes": temp_files,
        "plans": plans,
    }


def walk_hwm_with_writes(
    client: httpx.Client,
    app_client: httpx.Client,
    db: psycopg.Connection,
    hwm: int,
    new_count: int = 25,
) -> dict:
    expected = [
        r[0]
        for r in db.execute(
            """
            SELECT m.id FROM messages m
            JOIN applications a ON a.id = m.application_id
            WHERE a.user_id = 1 AND m.id <= %s
            ORDER BY m.id DESC
            """,
            (hwm,),
        ).fetchall()
    ]
    written_ids: list[int] = []
    writer_errors: list[str] = []
    started = threading.Event()

    def writer() -> None:
        started.wait()
        for i in range(new_count):
            try:
                r = app_client.post(
                    "/message",
                    json={"title": "audit-hwm-write", "message": f"live message {i}", "priority": 2},
                )
                r.raise_for_status()
                written_ids.append(int(r.json()["id"]))
            except Exception as exc:
                writer_errors.append(str(exc))

    wt = threading.Thread(target=writer)
    wt.start()

    seen: list[int] = []
    pages = 0
    cursor = hwm + 1
    next_url: str | None = f"/message?limit=200&since={cursor}"
    while next_url:
        if pages == 1:
            started.set()
        resp = client.get(next_url)
        resp.raise_for_status()
        payload = resp.json()
        msgs = payload["messages"]
        seen.extend(int(m["id"]) for m in msgs)
        pages += 1
        nxt = payload["paging"].get("next") or ""
        next_url = nxt if nxt else None
        if pages > 500:
            raise RuntimeError("Exceeded pagination safety bound")
    started.set()
    wt.join(timeout=30)
    assert not writer_errors, f"Writer errors: {writer_errors}"

    # Verify newly written rows exist strictly above HWM.
    sql_new = [
        r[0]
        for r in db.execute(
            "SELECT id FROM messages WHERE title = 'audit-hwm-write' ORDER BY id ASC"
        ).fetchall()
    ]
    leaked = [mid for mid in seen if mid > hwm]
    db.execute("DELETE FROM messages WHERE title = 'audit-hwm-write'")
    return {
        "hwm": hwm,
        "expectedCount": len(expected),
        "walkedCount": len(seen),
        "distinctCount": len(set(seen)),
        "pagesFetched": pages,
        "exactOrderAndSetMatch": seen == expected,
        "leakedAboveHwm": leaked,
        "concurrentWritesSent": new_count,
        "concurrentWritesPersisted": len(sql_new),
        "allWritesAboveHwm": all(mid > hwm for mid in written_ids) and sorted(written_ids) == sql_new,
    }


def main() -> int:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf-8"))
    flows = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf-8"))
    by_id = {f["id"]: f for f in flows["flows"]}
    client_headers = by_id["messages_all_dual_limit"]["steps"][0]["headers"]
    app_headers = by_id["create_message_burst"]["steps"][0]["headers"]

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
                base_url=server.base_url, headers=client_headers, timeout=30, trust_env=False
            ) as client, httpx.Client(
                base_url=server.base_url, headers=app_headers, timeout=30, trust_env=False
            ) as app_client:
                health = httpx.get(server.base_url + "/health", timeout=5, trust_env=False)
                health.raise_for_status()

                counts = {
                    t: int(db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])
                    for t in ("users", "applications", "clients", "messages")
                }
                counts["user1Messages"] = int(
                    db.execute(
                        "SELECT COUNT(*) FROM messages m JOIN applications a ON a.id = m.application_id WHERE a.user_id = 1"
                    ).fetchone()[0]
                )
                counts["app1Messages"] = int(
                    db.execute("SELECT COUNT(*) FROM messages WHERE application_id = 1").fetchone()[0]
                )
                indexes = [
                    r[0]
                    for r in db.execute(
                        "SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' ORDER BY tablename, indexname"
                    ).fetchall()
                ]
                hwm = int(
                    db.execute(
                        "SELECT MAX(m.id) FROM messages m JOIN applications a ON a.id = m.application_id WHERE a.user_id = 1"
                    ).fetchone()[0]
                )

                # Warm up auth/connection pool.
                client.get("/message?limit=5").raise_for_status()
                client.get("/application/1/message?limit=5").raise_for_status()

                dual_limit = {
                    "/message": {
                        str(lim): trace_get(client, observer, pg.container_name, f"/message?limit={lim}")
                        for lim in (5, 50)
                    },
                    "/application/1/message": {
                        str(lim): trace_get(
                            client, observer, pg.container_name, f"/application/1/message?limit={lim}"
                        )
                        for lim in (5, 50)
                    },
                }

                apps_resp = client.get("/application")
                apps_resp.raise_for_status()
                clients_resp = client.get("/client")
                clients_resp.raise_for_status()

                # Compare naive offset values passed to cursor param `since` vs real cursor traversal.
                naive_since = {}
                for offset in (0, 10, 20):
                    r = client.get(f"/message?limit=10&since={offset}").raise_for_status().json()
                    naive_since[str(offset)] = [int(m["id"]) for m in r["messages"]]
                p0 = client.get("/message?limit=10&since=0").raise_for_status().json()
                p1 = client.get(p0["paging"]["next"]).raise_for_status().json()
                p2 = client.get(p1["paging"]["next"]).raise_for_status().json()
                cursor_pages = {
                    "page0": [int(m["id"]) for m in p0["messages"]],
                    "page1": [int(m["id"]) for m in p1["messages"]],
                    "page2": [int(m["id"]) for m in p2["messages"]],
                }

                hwm_walk = walk_hwm_with_writes(client, app_client, db, hwm, new_count=25)

                # Concurrent POST /message burst smoke check.
                db.execute("DELETE FROM messages WHERE title = 'audit-burst-probe'")
                def send_one(_: int) -> tuple[int, int]:
                    r = app_client.post(
                        "/message",
                        json={"title": "audit-burst-probe", "message": "concurrent burst", "priority": 2},
                    )
                    return r.status_code, int(r.json()["id"]) if r.status_code == 200 else -1

                with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                    burst_results = list(pool.map(send_one, range(10)))
                burst_sql = int(
                    db.execute("SELECT COUNT(*) FROM messages WHERE title = 'audit-burst-probe'").fetchone()[0]
                )
                db.execute("DELETE FROM messages WHERE title = 'audit-burst-probe'")

                # Verify unauthenticated request is rejected (401).
                unauth_status = httpx.get(server.base_url + "/message", timeout=5, trust_env=False).status_code

                result = {
                    "target": "gotify/server v3.2.0",
                    "commit": "f9b1bc6572545ab1aaec99c5d928d7708711233b",
                    "pgVersion": pg_version,
                    "port": pg.port,
                    "health": health.json(),
                    "unauthStatus": unauth_status,
                    "counts": counts,
                    "indexes": indexes,
                    "applicationsReturned": len(apps_resp.json()),
                    "clientsReturned": len(clients_resp.json()),
                    "dualLimit": dual_limit,
                    "naiveSinceVsCursor": {
                        "naiveSince": naive_since,
                        "cursorPages": cursor_pages,
                    },
                    "hwmWalkWithConcurrentWrites": hwm_walk,
                    "concurrentBurst": {
                        "sent": 10,
                        "statuses": [s for s, _ in burst_results],
                        "distinctReturnedIds": len({mid for _, mid in burst_results if mid > 0}),
                        "sqlCount": burst_sql,
                    },
                }

        (HERE / "observations.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 0
    finally:
        drop_managed_db(pg, NAME)


if __name__ == "__main__":
    raise SystemExit(main())
