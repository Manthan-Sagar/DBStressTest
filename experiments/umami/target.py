"""Bridge dbcheck's disposable PostgreSQL settings to unmodified Umami v3.5.1."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import uuid

import psycopg

ROOT = Path.cwd()
HOST = os.environ["PGHOST"]
DBNAME = os.environ["PGDATABASE"]
if HOST != "127.0.0.1" or not DBNAME.startswith(("dbcheck_tpl_", "dbcheck_tmp_")):
    raise RuntimeError("Expected a disposable local dbcheck database")

USER_ID = "00000000-0000-4000-8000-000000000001"
WEBSITE_ID = "11111111-1111-4111-8111-111111111111"
API_KEY_ID = "22222222-2222-4222-8222-222222222222"

STATE_DIR = ROOT / ".dbcheck"
SECRET_FILE = STATE_DIR / "app_secret"
STATE_DIR.mkdir(parents=True, exist_ok=True)
if not SECRET_FILE.exists():
    SECRET_FILE.write_text(secrets.token_urlsafe(48), encoding="utf8")

# Synthetic boundary events: (iso_utc, count, event_type, url_path, event_name).
BOUNDARY_EVENTS = [
    # Asia/Kolkata (+05:30) boundary around 2026-06-15.
    ("2026-06-14T18:29:59Z", 1, 1, "/ist-jun14", None),
    ("2026-06-14T18:30:00Z", 2, 1, "/ist-jun15-early", None),
    ("2026-06-14T23:59:59Z", 1, 1, "/ist-jun15-pre-utc", None),
    ("2026-06-15T00:00:00Z", 3, 1, "/ist-jun15-utc", None),
    ("2026-06-15T18:29:59Z", 1, 1, "/ist-jun15-late", None),
    ("2026-06-15T18:30:00Z", 2, 1, "/ist-jun16-early", None),
    # Non-pageview events in the same window (excluded by getPageviewStats).
    ("2026-06-15T01:00:00Z", 1, 2, "/custom-evt", "synthetic_click"),
    ("2026-06-15T02:00:00Z", 1, 5, "/perf-evt", None),
    # America/New_York DST spring-forward boundary (2026-03-08 02:00 EST -> 03:00 EDT).
    ("2026-03-08T04:59:59Z", 1, 1, "/ny-mar07", None),
    ("2026-03-08T05:00:00Z", 2, 1, "/ny-mar08-start", None),
    ("2026-03-08T06:59:59Z", 1, 1, "/ny-mar08-est-end", None),
    ("2026-03-08T07:00:00Z", 3, 1, "/ny-mar08-edt-start", None),
    # America/New_York DST fall-back boundary (2026-11-01 02:00 EDT -> 01:00 EST).
    ("2026-11-01T03:59:59Z", 1, 1, "/ny-oct31", None),
    ("2026-11-01T04:00:00Z", 2, 1, "/ny-nov01-start", None),
    ("2026-11-01T05:30:00Z", 1, 1, "/ny-nov01-edt-0130", None),
    ("2026-11-01T06:30:00Z", 2, 1, "/ny-nov01-est-0130", None),
]


def _read_api_key() -> str:
    token = os.environ.get("FIXTURE_TOKEN")
    if token:
        return token
    flows = json.loads((ROOT / "dbcheck.flows.json").read_text(encoding="utf8"))
    auth = flows["flows"][0]["steps"][0]["headers"]["Authorization"]
    return auth.removeprefix("Bearer ")


def migrate() -> None:
    dsn = os.environ["DATABASE_URL"]
    migrations_dir = ROOT / "prisma" / "migrations"
    files = sorted(migrations_dir.glob("*/migration.sql"))
    if not files:
        raise RuntimeError(f"No migration.sql files found under {migrations_dir}")
    applied = 0
    with psycopg.connect(dsn, autocommit=False) as db:
        for path in files:
            sql = path.read_text(encoding="utf8")
            if not sql.strip():
                continue
            with db.cursor() as cur:
                cur.execute(sql)
            db.commit()
            applied += 1
    print(f"Applied {applied} Umami PostgreSQL migrations")


def seed() -> None:
    dsn = os.environ["DATABASE_URL"]
    template = os.environ.get("DBCHECK_TEMPLATE", "scale")
    scale = int(os.environ.get("DBCHECK_SCALE_ROWS", "2000"))
    if template == "boundary":
        scale = 40
    if scale < 40:
        raise ValueError("Use at least 40 scale rows")

    token = _read_api_key()
    key_hash = hashlib.sha512(token.encode("utf8")).hexdigest()
    key_prefix = token[:14]
    ns = uuid.UUID("33333333-3333-4333-8333-333333333333")
    base_dt = datetime(2026, 6, 1, 0, 0, 0, tzinfo=timezone.utc)
    tied_dt = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)

    with psycopg.connect(dsn, autocommit=False) as db:
        with db.cursor() as cur:
            cur.execute(
                """
                INSERT INTO "user" (user_id, username, password, role, created_at, updated_at)
                VALUES (%s, 'admin-local', %s, 'admin', %s, %s)
                """,
                (USER_ID, "!" + "x" * 59, base_dt, base_dt),
            )
            cur.execute(
                """
                INSERT INTO api_key (api_key_id, user_id, name, key_hash, key_prefix, created_at)
                VALUES (%s, %s, 'local', %s, %s, %s)
                """,
                (API_KEY_ID, USER_ID, key_hash, key_prefix, base_dt),
            )
            cur.execute(
                """
                INSERT INTO website (website_id, name, domain, user_id, created_by, created_at, updated_at)
                VALUES (%s, 'Local Benchmark Site', 'example.invalid', %s, %s, %s, %s)
                """,
                (WEBSITE_ID, USER_ID, USER_ID, base_dt, base_dt),
            )

            sessions: list[tuple] = []
            events: list[tuple] = []

            idx = 0
            for iso_ts, count, ev_type, url_path, ev_name in BOUNDARY_EVENTS:
                dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
                for j in range(count):
                    sid = str(uuid.uuid5(ns, f"bs-{idx}-{j}"))
                    vid = str(uuid.uuid5(ns, f"bv-{idx}-{j}"))
                    eid = str(uuid.uuid5(ns, f"be-{idx}-{j}"))
                    sessions.append((sid, WEBSITE_ID, "chrome", "windows", "desktop", "1920x1080", "en-US", "US", dt))
                    events.append((eid, WEBSITE_ID, sid, vid, dt, url_path, f"Boundary {idx}-{j}", "example.invalid", ev_type, ev_name))
                idx += 1

            # 120 tied-timestamp pageviews for events pagination determinism check.
            for j in range(120):
                sid = str(uuid.uuid5(ns, f"ts-{j}"))
                vid = str(uuid.uuid5(ns, f"tv-{j}"))
                eid = str(uuid.uuid5(ns, f"te-{j}"))
                sessions.append((sid, WEBSITE_ID, "firefox", "linux", "desktop", "1440x900", "en-US", "US", tied_dt))
                events.append((eid, WEBSITE_ID, sid, vid, tied_dt, f"/tied/{j % 10}", f"Tied {j}", "example.invalid", 1, None))

            # Bulk scale rows strictly before 2026-06-14 so boundary windows stay isolated.
            bulk_sessions = scale
            for i in range(bulk_sessions):
                dt = base_dt + timedelta(seconds=(i * 480) % (12 * 86400))
                sid = str(uuid.uuid5(ns, f"ss-{i}"))
                vid = str(uuid.uuid5(ns, f"sv-{i}"))
                sessions.append((sid, WEBSITE_ID, "chrome" if i % 2 == 0 else "safari", "windows", "desktop" if i % 3 else "mobile", "1920x1080", "en-US", "US", dt))
                for k in range(2):
                    ev_dt = dt + timedelta(seconds=k * 15)
                    eid = str(uuid.uuid5(ns, f"se-{i}-{k}"))
                    events.append((eid, WEBSITE_ID, sid, vid, ev_dt, f"/page/{(i + k) % 25}", f"Page {i}-{k}", "example.invalid", 1, None))

            cur.executemany(
                """
                INSERT INTO session (session_id, website_id, browser, os, device, screen, language, country, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                sessions,
            )
            cur.executemany(
                """
                INSERT INTO website_event (event_id, website_id, session_id, visit_id, created_at, url_path, page_title, hostname, event_type, event_name)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                events,
            )
        db.commit()

    with psycopg.connect(dsn, autocommit=True) as db:
        db.execute("ANALYZE")
    print(f"Fixture: sessions={len(sessions)} events={len(events)} website_id={WEBSITE_ID}")


def serve() -> None:
    env = os.environ.copy()
    port = env["PORT"]
    env.update(
        DATABASE_URL=env["DATABASE_URL"],
        APP_SECRET=SECRET_FILE.read_text(encoding="utf8").strip(),
        DISABLE_BOT_CHECK="1",
        DISABLE_TELEMETRY="1",
        DISABLE_UPDATES="1",
        NEXT_TELEMETRY_DISABLED="1",
        HOSTNAME="127.0.0.1",
        PORT=port,
    )
    # Remove unused optional backends so Umami runs strictly on PostgreSQL.
    for key in ("CLICKHOUSE_URL", "REDIS_URL", "KAFKA_BROKER", "CLOUD_MODE", "DATABASE_REPLICA_URL"):
        env.pop(key, None)

    next_bin = ROOT / "node_modules" / "next" / "dist" / "bin" / "next"
    if not next_bin.is_file():
        raise RuntimeError(f"Missing Next.js binary at {next_bin}; install dependencies first")
    sys.exit(subprocess.call(["node", str(next_bin), "dev", "-H", "127.0.0.1", "-p", port], env=env))


action = sys.argv[1]
if action == "migrate":
    migrate()
elif action == "seed":
    seed()
elif action == "serve":
    serve()
else:
    raise SystemExit(f"Unknown action: {action}")
