"""Start listmonk only on the disposable dbcheck database and loopback port."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import psycopg

API_USER = "dbcheck-api"

env = os.environ.copy()
if env.get("PGHOST") != "127.0.0.1" or not env.get("PGDATABASE", "").startswith(
    ("dbcheck_tpl_", "dbcheck_tmp_")
):
    raise RuntimeError("Expected a disposable local database")

port = env.pop("PORT", "9000")
env.update(
    LISTMONK_app__address=f"127.0.0.1:{port}",
    LISTMONK_db__host=env["PGHOST"],
    LISTMONK_db__port=env["PGPORT"],
    LISTMONK_db__user=env["PGUSER"],
    LISTMONK_db__password=env["PGPASSWORD"],
    LISTMONK_db__database=env["PGDATABASE"],
    LISTMONK_db__ssl_mode="disable",
)

action = sys.argv[1]
binary = str(Path.cwd() / ".dbcheck" / "listmonk.exe")
base_cmd = [binary, "--config", "config.toml.sample"]

if action == "migrate":
    sys.exit(subprocess.call(base_cmd + ["--install", "--yes", "--idempotent"], env=env))
if action == "serve":
    sys.exit(subprocess.call(base_cmd + ["--passive"], env=env))
if action != "seed" or env["PGDATABASE"] != "dbcheck_tpl_scale":
    raise RuntimeError("Only the scale template is supported")

flows_data = json.loads(Path("dbcheck.flows.json").read_text(encoding="utf8"))
auth_header = flows_data["flows"][0]["steps"][0]["headers"]["Authorization"]
prefix, creds = auth_header.split(" ", 1)
if prefix != "token" or ":" not in creds:
    raise RuntimeError("Expected 'token <user>:<secret>' Authorization header")
api_user, raw_token = creds.split(":", 1)
if api_user != API_USER:
    raise RuntimeError(f"Expected API user {API_USER!r}")

n = int(env["DBCHECK_SCALE_ROWS"])
if n < 100 or n % 2 != 0:
    raise ValueError("DBCHECK_SCALE_ROWS must be an even integer >= 100")

perms_doc = json.loads(Path("permissions.json").read_text(encoding="utf8"))
all_perms = [p for group in perms_doc for p in group["permissions"]]
token_hash = hashlib.sha256(raw_token.encode("utf8")).hexdigest()
total_subs = n * 5
dsn = env["DATABASE_URL"]

with psycopg.connect(dsn) as db:
    # Disable outbound email, update checks, bounces, and external messengers.
    db.execute(
        """
        UPDATE settings SET value = (
            SELECT COALESCE(jsonb_agg(
                elem || jsonb_build_object('enabled', false, 'host', '127.0.0.1', 'port', 9)
            ), '[]'::jsonb)
            FROM jsonb_array_elements(value) AS elem
        ) WHERE key = 'smtp'
        """
    )
    db.execute(
        """
        UPDATE settings SET value = (
            SELECT COALESCE(jsonb_agg(
                elem || jsonb_build_object('enabled', false, 'host', '127.0.0.1', 'port', 9)
            ), '[]'::jsonb)
            FROM jsonb_array_elements(value) AS elem
        ) WHERE key = 'bounce.mailboxes'
        """
    )
    for key, val in (
        ("app.check_updates", "false"),
        ("app.send_optin_confirmation", "false"),
        ("app.notify_emails", "[]"),
        ("app.root_url", json.dumps(f"http://127.0.0.1:{port}")),
        ("bounce.enabled", "false"),
        ("bounce.webhooks_enabled", "false"),
        ("bounce.ses_enabled", "false"),
        ("bounce.sendgrid_enabled", "false"),
        ("messengers", "[]"),
    ):
        db.execute("UPDATE settings SET value = %s::jsonb WHERE key = %s", (val, key))

    # Create Super Admin role (id=1) and synthetic API user for HTTP probes.
    role_id = db.execute(
        """
        INSERT INTO roles (name, type, permissions, created_at, updated_at)
        VALUES ('Super Admin', 'user', %s, NOW(), NOW())
        RETURNING id
        """,
        (all_perms,),
    ).fetchone()[0]
    if role_id != 1:
        raise RuntimeError(f"Expected Super Admin role id=1, got {role_id}")
    db.execute(
        """
        INSERT INTO users (username, password_login, password, email, name, type, user_role_id, status)
        VALUES (%s, false, %s, %s, %s, 'api', %s, 'enabled')
        """,
        (api_user, token_hash, f"{api_user}@example.invalid", api_user, role_id),
    )

    # Lists 1 and 2 are created by listmonk --install. Add dedicated synthetic lists 3, 4, 5.
    list_rows = [
        ("Overlap Alpha", "private", "single", "active", ["synthetic", "overlap"]),
        ("Overlap Beta", "private", "single", "active", ["synthetic", "overlap"]),
        ("Solo List", "private", "single", "active", ["synthetic", "control"]),
    ]
    list_ids = []
    for name, ltype, optin, status, tags in list_rows:
        lid = db.execute(
            """
            INSERT INTO lists (uuid, name, type, optin, status, tags, description)
            VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, 'Synthetic benchmark list')
            RETURNING id
            """,
            (name, ltype, optin, status, tags),
        ).fetchone()[0]
        list_ids.append(lid)
    if list_ids != [3, 4, 5]:
        raise RuntimeError(f"Expected synthetic list IDs [3, 4, 5], got {list_ids}")

    # Insert n*5 synthetic subscribers; newest 200 share created_at to model a batch import.
    db.execute(
        """
        INSERT INTO subscribers (uuid, email, name, attribs, status, created_at, updated_at)
        SELECT gen_random_uuid(),
               'sub-' || lpad(i::text, 6, '0') || '@example.invalid',
               'Subscriber ' || i,
               jsonb_build_object('batch', CASE WHEN i > %s THEN 'import' ELSE 'steady' END, 'n', i),
               'enabled',
               CASE WHEN i > %s THEN '2026-06-01T00:00:00Z'::timestamptz
                    ELSE '2026-01-01T00:00:00Z'::timestamptz + i * interval '1 second' END,
               '2026-06-01T00:00:00Z'::timestamptz
        FROM generate_series(1, %s) AS i
        ORDER BY i
        """,
        (total_subs - 200, total_subs - 200, total_subs),
    )

    # Map synthetic subscriber sequence i -> inserted subscriber id via email pattern.
    # List 3 (Overlap Alpha): last n subscribers (i in 4n+1 .. 5n).
    db.execute(
        """
        INSERT INTO subscriber_lists (subscriber_id, list_id, status)
        SELECT id, 3, 'confirmed'
        FROM subscribers
        WHERE email LIKE 'sub-%%@example.invalid'
          AND substring(email from 5 for 6)::int > %s
        ORDER BY id
        """,
        (4 * n,),
    )
    # List 4 (Overlap Beta): even half of list 3 (n/2 overlapping) + n/2 disjoint earlier rows.
    db.execute(
        """
        INSERT INTO subscriber_lists (subscriber_id, list_id, status)
        SELECT id, 4, 'confirmed'
        FROM subscribers
        WHERE email LIKE 'sub-%%@example.invalid'
          AND (
              (substring(email from 5 for 6)::int > %s AND substring(email from 5 for 6)::int %% 2 = 0)
              OR substring(email from 5 for 6)::int BETWEEN %s AND %s
          )
        ORDER BY id
        """,
        (4 * n, 3 * n + 1, 3 * n + n // 2),
    )
    # List 5 (Solo List): first n subscribers (disjoint from 3 and 4, strictly unique created_at).
    db.execute(
        """
        INSERT INTO subscriber_lists (subscriber_id, list_id, status)
        SELECT id, 5, 'confirmed'
        FROM subscribers
        WHERE email LIKE 'sub-%%@example.invalid'
          AND substring(email from 5 for 6)::int <= %s
        ORDER BY id
        """,
        (n,),
    )

    db.execute("REFRESH MATERIALIZED VIEW mat_dashboard_counts")
    db.execute("REFRESH MATERIALIZED VIEW mat_dashboard_charts")
    db.execute("REFRESH MATERIALIZED VIEW mat_list_subscriber_stats")
