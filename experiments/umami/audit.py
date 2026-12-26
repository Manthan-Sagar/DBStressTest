"""Independent SQL vs HTTP timezone/ingestion audit for Umami v3.5.1."""
from datetime import datetime, timezone
import json
import os
import subprocess
import sys
import time

import httpx
import psycopg
from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import apply_migrations, create_managed_db, drop_managed_db
from prepare import APP, HERE, WEBSITE_ID

AUDIT_DB = "dbcheck_tmp_umami_audit"


def _ms(iso_ts: str) -> int:
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp() * 1000)


def _sec(iso_ts: str) -> int:
    return int(datetime.fromisoformat(iso_ts.replace("Z", "+00:00")).timestamp())


def _sql_pageviews(db: psycopg.Connection, start_iso: str, end_iso: str, unit: str, tz: str) -> list[dict]:
    fmt = {
        "day": 'YYYY-MM-DD"T"HH24:00:00"Z"',
        "hour": 'YYYY-MM-DD"T"HH24:00:00"Z"',
    }[unit]
    rows = db.execute(
        f"""
        SELECT to_char(date_trunc(%s, created_at AT TIME ZONE %s), '{fmt}') AS x,
               COUNT(*)::int AS y
        FROM website_event
        WHERE website_id = %s::uuid
          AND created_at BETWEEN %s::timestamptz AND %s::timestamptz
          AND event_type NOT IN (2, 5)
        GROUP BY 1
        ORDER BY 1
        """,
        (unit, tz, WEBSITE_ID, start_iso, end_iso),
    ).fetchall()
    return [{"x": r[0], "y": r[1]} for r in rows]


def _sql_sessions(db: psycopg.Connection, start_iso: str, end_iso: str, unit: str, tz: str) -> list[dict]:
    fmt = {
        "day": 'YYYY-MM-DD"T"HH24:00:00"Z"',
        "hour": 'YYYY-MM-DD"T"HH24:00:00"Z"',
    }[unit]
    rows = db.execute(
        f"""
        SELECT to_char(date_trunc(%s, created_at AT TIME ZONE %s), '{fmt}') AS x,
               COUNT(DISTINCT session_id)::int AS y
        FROM website_event
        WHERE website_id = %s::uuid
          AND created_at BETWEEN %s::timestamptz AND %s::timestamptz
          AND event_type NOT IN (2, 5)
        GROUP BY 1
        ORDER BY 1
        """,
        (unit, tz, WEBSITE_ID, start_iso, end_iso),
    ).fetchall()
    return [{"x": r[0], "y": r[1]} for r in rows]


def _run_seed(pg_cfg, dbname: str, cmd: str, scale_rows: int) -> None:
    dsn = build_dsn(pg_cfg, dbname)
    env = os.environ.copy()
    env.update(
        DATABASE_URL=dsn,
        POSTGRES_URL=dsn,
        PGHOST=pg_cfg.host,
        PGPORT=str(pg_cfg.port),
        PGDATABASE=dbname,
        PGUSER=pg_cfg.user,
        PGPASSWORD=pg_cfg.password,
        DBCHECK_TEMPLATE="scale",
        DBCHECK_SCALE_ROWS=str(scale_rows),
    )
    subprocess.run(cmd, shell=True, cwd=str(APP), env=env, check=True)


def _check_windows(db: psycopg.Connection, client: httpx.Client | None) -> dict:
    windows = [
        ("ist_jun_utc", "2026-06-14T00:00:00Z", "2026-06-16T23:59:59Z", "day", "UTC"),
        ("ist_jun_kolkata", "2026-06-14T00:00:00Z", "2026-06-16T23:59:59Z", "day", "Asia/Kolkata"),
        ("dst_spring_utc", "2026-03-07T00:00:00Z", "2026-03-09T23:59:59Z", "day", "UTC"),
        ("dst_spring_ny", "2026-03-07T00:00:00Z", "2026-03-09T23:59:59Z", "day", "America/New_York"),
        ("dst_spring_ny_hour", "2026-03-08T04:00:00Z", "2026-03-08T09:00:00Z", "hour", "America/New_York"),
        ("dst_fall_utc", "2026-10-31T00:00:00Z", "2026-11-02T23:59:59Z", "day", "UTC"),
        ("dst_fall_ny", "2026-10-31T00:00:00Z", "2026-11-02T23:59:59Z", "day", "America/New_York"),
        ("dst_fall_ny_hour", "2026-11-01T03:00:00Z", "2026-11-01T08:00:00Z", "hour", "America/New_York"),
    ]
    out = {}
    for name, s_iso, e_iso, unit, tz in windows:
        sql_pv = _sql_pageviews(db, s_iso, e_iso, unit, tz)
        sql_sess = _sql_sessions(db, s_iso, e_iso, unit, tz)
        entry: dict[str, object] = {
            "start": s_iso,
            "end": e_iso,
            "unit": unit,
            "timezone": tz,
            "sqlPageviews": sql_pv,
            "sqlSessions": sql_sess,
        }
        if client is not None:
            resp = client.get(
                f"/api/websites/{WEBSITE_ID}/pageviews",
                params={"startAt": _ms(s_iso), "endAt": _ms(e_iso), "unit": unit, "timezone": tz},
            )
            resp.raise_for_status()
            data = resp.json()
            entry["apiPageviews"] = data["pageviews"]
            entry["apiSessions"] = data["sessions"]
            entry["pageviewsMatch"] = data["pageviews"] == sql_pv
            entry["sessionsMatch"] = data["sessions"] == sql_sess
        out[name] = entry
    return out


def main() -> None:
    sql_only = "--sql-only" in sys.argv
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf8"))
    flows_data = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf8"))
    headers = flows_data["flows"][0]["steps"][0]["headers"]
    pg_cfg, pg_version = ensure_postgres(cfg.postgres)

    drop_managed_db(pg_cfg, AUDIT_DB)
    create_managed_db(pg_cfg, AUDIT_DB, role="tmp")
    try:
        apply_migrations(
            pg_cfg,
            AUDIT_DB,
            APP,
            command=cfg.migrations.command,
            timeout_ms=cfg.migrations.timeout_ms,
        )
        _run_seed(pg_cfg, AUDIT_DB, cfg.seed.custom_seed_command, 2000)

        with psycopg.connect(build_dsn(pg_cfg, AUDIT_DB), autocommit=True) as db:
            results: dict[str, object] = {
                "mode": "sql_only" if sql_only else "live_http",
                "pgVersion": pg_version,
                "websiteId": WEBSITE_ID,
                "totalSessionsInDb": db.execute("SELECT COUNT(*) FROM session").fetchone()[0],
                "totalEventsInDb": db.execute("SELECT COUNT(*) FROM website_event").fetchone()[0],
            }

            if sql_only:
                results["windows"] = _check_windows(db, None)
            else:
                with (
                    start_app(cfg.app, pg_cfg, AUDIT_DB, APP) as server,
                    httpx.Client(base_url=server.base_url, headers=headers, timeout=60.0, trust_env=False) as client,
                ):
                    hb = httpx.get(server.base_url + "/api/heartbeat", timeout=30.0, trust_env=False)
                    unauth = httpx.get(
                        server.base_url + f"/api/websites/{WEBSITE_ID}/pageviews",
                        params={"startAt": _ms("2026-06-14T00:00:00Z"), "endAt": _ms("2026-06-16T23:59:59Z"), "unit": "day", "timezone": "UTC"},
                        timeout=60.0,
                        trust_env=False,
                    )
                    results["heartbeatStatus"] = hb.status_code
                    results["unauthStatus"] = unauth.status_code
                    results["windows"] = _check_windows(db, client)

                    # Live ingestion reconciliation via POST /api/send around IST midnight.
                    send_events = [
                        ("2026-06-20T18:29:59Z", "/live-jun20-ist", None, "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0"),
                        ("2026-06-20T18:30:00Z", "/live-jun21-ist", None, "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Safari/605.1"),
                        ("2026-06-20T18:30:00Z", "/live-jun21-custom", "signup", "Mozilla/5.0 (X11; Linux x86_64) Firefox/130.0"),
                    ]
                    before_count = db.execute("SELECT COUNT(*) FROM website_event").fetchone()[0]
                    statuses = []
                    for iso_ts, path, ev_name, ua in send_events:
                        payload: dict[str, object] = {
                            "website": WEBSITE_ID,
                            "hostname": "example.invalid",
                            "url": path,
                            "title": "Live Test",
                            "timestamp": _sec(iso_ts),
                        }
                        if ev_name:
                            payload["name"] = ev_name
                        r = httpx.post(
                            server.base_url + "/api/send",
                            json={"type": "event", "payload": payload},
                            headers={"User-Agent": ua},
                            timeout=60.0,
                            trust_env=False,
                        )
                        statuses.append(r.status_code)

                    # Allow up to 10s for ingestion to settle.
                    deadline = time.monotonic() + 10.0
                    after_count = before_count
                    while time.monotonic() < deadline:
                        after_count = db.execute("SELECT COUNT(*) FROM website_event").fetchone()[0]
                        if after_count >= before_count + len(send_events):
                            break
                        time.sleep(0.25)

                    live_utc_sql = _sql_pageviews(db, "2026-06-20T00:00:00Z", "2026-06-21T23:59:59Z", "day", "UTC")
                    live_ist_sql = _sql_pageviews(db, "2026-06-20T00:00:00Z", "2026-06-21T23:59:59Z", "day", "Asia/Kolkata")
                    live_utc_api = client.get(
                        f"/api/websites/{WEBSITE_ID}/pageviews",
                        params={"startAt": _ms("2026-06-20T00:00:00Z"), "endAt": _ms("2026-06-21T23:59:59Z"), "unit": "day", "timezone": "UTC"},
                    ).raise_for_status().json()["pageviews"]
                    live_ist_api = client.get(
                        f"/api/websites/{WEBSITE_ID}/pageviews",
                        params={"startAt": _ms("2026-06-20T00:00:00Z"), "endAt": _ms("2026-06-21T23:59:59Z"), "unit": "day", "timezone": "Asia/Kolkata"},
                    ).raise_for_status().json()["pageviews"]
                    results["liveIngestion"] = {
                        "sendStatuses": statuses,
                        "eventsAdded": after_count - before_count,
                        "expectedAdded": len(send_events),
                        "utcSql": live_utc_sql,
                        "utcApi": live_utc_api,
                        "utcMatch": live_utc_sql == live_utc_api,
                        "istSql": live_ist_sql,
                        "istApi": live_ist_api,
                        "istMatch": live_ist_sql == live_ist_api,
                    }

                    # Check tied-timestamp events pagination (page=1..4, pageSize=30).
                    collected: list[str] = []
                    counts = set()
                    for page in range(1, 5):
                        ev_resp = client.get(
                            f"/api/websites/{WEBSITE_ID}/events",
                            params={
                                "startAt": _ms("2026-06-15T12:00:00Z"),
                                "endAt": _ms("2026-06-15T12:00:00Z"),
                                "page": page,
                                "pageSize": 30,
                            },
                        ).raise_for_status().json()
                        counts.add(ev_resp["count"])
                        collected.extend(row["id"] for row in ev_resp["data"])
                    sql_tied_total = db.execute(
                        "SELECT COUNT(*) FROM website_event WHERE website_id = %s::uuid AND created_at = '2026-06-15T12:00:00Z' AND event_type != 5",
                        (WEBSITE_ID,),
                    ).fetchone()[0]
                    results["tiedEventsPagination"] = {
                        "sqlTotal": sql_tied_total,
                        "apiCountsSeen": sorted(counts),
                        "returned": len(collected),
                        "distinct": len(set(collected)),
                        "duplicates": len(collected) - len(set(collected)),
                    }

                    # Check metrics offset/limit shape.
                    metrics_resp = client.get(
                        f"/api/websites/{WEBSITE_ID}/metrics",
                        params={"type": "path", "startAt": _ms("2026-06-01T00:00:00Z"), "endAt": _ms("2026-06-16T23:59:59Z"), "limit": 5, "offset": 0},
                    ).raise_for_status().json()
                    results["metricsSample"] = {
                        "isList": isinstance(metrics_resp, list),
                        "length": len(metrics_resp) if isinstance(metrics_resp, list) else None,
                    }

            out_dir = HERE / ".dbcheck"
            out_dir.mkdir(exist_ok=True)
            (out_dir / "audit.json").write_text(json.dumps(results, indent=2), encoding="utf8")
            (HERE / "observations.json").write_text(json.dumps(results, indent=2), encoding="utf8")
            print(json.dumps(results, indent=2))
    finally:
        drop_managed_db(pg_cfg, AUDIT_DB)


if __name__ == "__main__":
    main()
