"""Bridge dbcheck disposable PG16 to official Fider container (no source checkout)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys

import psycopg

HERE = Path(__file__).resolve().parent
APP = HERE.parents[3] / "dbcheck-blind-fider"
STATE = APP / ".dbcheck"
IMAGE = "getfider/fider@sha256:54146ff76bf4fad6cbbecff5cfb114fa42c20de685aa4a944078fd091c5f116f"
APP_CONTAINER = "dbcheck-blind-fider-app"
MIGRATE_CONTAINER = "dbcheck-blind-fider-migrate"


def _guard_env() -> dict[str, str]:
    env = os.environ.copy()
    if env.get("PGHOST") != "127.0.0.1" or not env.get("PGDATABASE", "").startswith(
        ("dbcheck_tpl_", "dbcheck_tmp_")
    ):
        raise RuntimeError("Expected local disposable dbcheck database")
    return env


def _secrets() -> dict[str, str]:
    STATE.mkdir(parents=True, exist_ok=True)
    path = STATE / "secrets.json"
    if not path.is_file():
        path.write_text(json.dumps({
            "jwtSecret": secrets.token_hex(32),
            "apiKey": secrets.token_hex(32),
        }), encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))


def stop_container(name: str = APP_CONTAINER) -> None:
    if name not in {APP_CONTAINER, MIGRATE_CONTAINER}:
        raise ValueError("Unknown Fider fixture container")
    res = subprocess.run(
        ["docker", "inspect", "--type", "container", "--format", "{{json .Config.Labels}}", name],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if res.returncode != 0:
        if "No such container" in res.stderr or "No such object" in res.stderr:
            return
        raise RuntimeError(res.stderr.strip())
    labels = json.loads(res.stdout) or {}
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "blind-fider":
        raise RuntimeError(f"Unmanaged container named {name}")
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


def _fider_env(env: dict[str, str], port: str = "3000") -> dict[str, str]:
    sec = _secrets()
    db_url = (
        f"postgres://{env['PGUSER']}:{env['PGPASSWORD']}"
        f"@host.docker.internal:{env['PGPORT']}/{env['PGDATABASE']}?sslmode=disable"
    )
    return {
        "DATABASE_URL": db_url,
        "JWT_SECRET": sec["jwtSecret"],
        "BASE_URL": f"http://127.0.0.1:{port}",
        "PORT": "3000",
        "EMAIL_NOREPLY": "noreply@example.invalid",
        "EMAIL_SMTP_HOST": "127.0.0.1",
        "EMAIL_SMTP_PORT": "9",
        "GO_ENV": "production",
        "LOG_LEVEL": "WARN",
        "TELEMETRY_ENABLED": "false",
    }


def _migrate(env: dict[str, str]) -> int:
    stop_container(MIGRATE_CONTAINER)
    cenv = _fider_env(env)
    cmd = [
        "docker", "run", "--rm", "--name", MIGRATE_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=blind-fider",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.extend([IMAGE, "./fider", "migrate"])
    proc_env = os.environ.copy()
    proc_env.update(cenv)
    try:
        return subprocess.call(cmd, env=proc_env)
    finally:
        stop_container(MIGRATE_CONTAINER)


def _serve(env: dict[str, str]) -> int:
    port = env.pop("PORT", "3000")
    stop_container(APP_CONTAINER)
    cenv = _fider_env(env, port=port)
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=blind-fider",
        "-p", f"127.0.0.1:{port}:3000",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.extend([IMAGE, "./fider"])

    def _cleanup(*_args: object) -> None:
        stop_container(APP_CONTAINER)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    signal.signal(signal.SIGINT, _cleanup)
    proc_env = os.environ.copy()
    proc_env.update(cenv)
    proc = subprocess.Popen(cmd, env=proc_env)
    try:
        return proc.wait()
    finally:
        stop_container(APP_CONTAINER)


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_fider_audit", "dbcheck_tmp_fider_smoke"):
        raise RuntimeError(f"Unsupported seed DB {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    api_key = _secrets()["apiKey"]
    with psycopg.connect(env["DATABASE_URL"]) as db:
        db.execute(
            """
            INSERT INTO tenants (
                id, name, subdomain, created_at, cname, invitation, welcome_message, welcome_header,
                status, is_private, custom_css,
                logo_bkey, locale, is_email_auth_allowed, is_feed_enabled,
                prevent_indexing, allowed_schemes, is_moderation_enabled, is_pro,
                description_template, is_signup_disabled
            ) VALUES (
                1, 'Blind Bench', 'local', '2026-01-01T00:00:00Z', '', '', '', '',
                1, false, '',
                '', 'en', true, true, true, 'http,https', false, false, '', true
            )
            """
        )
        # Seed 10 users (user 1 is admin role=3 with api_key; users 2..10 for X-Fider-UserID).
        db.execute(
            """
            INSERT INTO users (
                id, name, email, created_at, tenant_id, role, status,
                api_key, api_key_date, avatar_type, avatar_bkey, is_trusted, security_stamp
            )
            SELECT
                i,
                'User ' || i,
                'user' || i || '@example.invalid',
                '2026-01-01T00:00:00Z',
                1,
                CASE WHEN i = 1 THEN 3 ELSE 1 END,
                1,
                CASE WHEN i = 1 THEN %s ELSE NULL END,
                CASE WHEN i = 1 THEN '2026-01-01T00:00:00Z'::timestamptz ELSE NULL END,
                1, '', true, 'stamp-' || i
            FROM generate_series(1, 10) AS i
            """,
            (api_key,),
        )
        for tid, tname in ((1, "Alpha"), (2, "Beta"), (3, "Gamma"), (4, "Delta"), (5, "Eps")):
            db.execute(
                """
                INSERT INTO tags (id, tenant_id, name, slug, color, is_public, created_at)
                VALUES (%s, 1, %s, %s, '0077cc', true, '2026-01-01T00:00:00Z')
                """,
                (tid, tname, tname.lower()),
            )
        # Seed n posts (status=0 open, is_approved=true). Newest 100 share tied created_at.
        db.execute(
            """
            INSERT INTO posts (
                id, title, description, tenant_id, created_at, user_id,
                number, status, slug, is_approved
            )
            SELECT
                i,
                'Feedback post ' || i,
                'Synthetic post description ' || i,
                1,
                CASE
                    WHEN i > %s - 100 THEN '2026-06-01T12:00:00Z'::timestamptz
                    ELSE '2026-01-01T00:00:00Z'::timestamptz + (i * interval '1 second')
                END,
                ((i - 1) %% 10) + 1,
                i,
                0,
                'feedback-post-' || i,
                true
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (n, n),
        )
        db.execute(
            """
            INSERT INTO post_tags (tag_id, post_id, created_at, created_by_id, tenant_id)
            SELECT t.tag_id, p.id, '2026-01-01T00:00:00Z', 1, 1
            FROM posts p
            CROSS JOIN LATERAL (
                VALUES
                    (1, (p.id % 2 = 0)),
                    (2, (p.id % 3 = 0)),
                    (3, (p.id % 5 = 0)),
                    (4, (p.id % 7 = 0)),
                    (5, (p.id % 11 = 0))
            ) AS t(tag_id, hit)
            WHERE t.hit
            """
        )
        # Seed initial author votes for posts 3..n (leave posts 1 and 2 clean for vote concurrency tests).
        db.execute(
            """
            INSERT INTO post_votes (user_id, post_id, created_at, tenant_id)
            SELECT p.user_id, p.id, '2026-01-01T00:00:00Z', 1
            FROM posts p WHERE p.id >= 3
            """
        )
        for tbl in ("tenants", "users", "tags", "posts"):
            db.execute(f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), COALESCE((SELECT max(id) FROM {tbl}), 1))")
        db.commit()
        print("FIDER_SEEDED", n)


def main() -> int:
    action = sys.argv[1]
    if action == "stop":
        stop_container(APP_CONTAINER)
        stop_container(MIGRATE_CONTAINER)
        return 0
    env = _guard_env()
    if action == "migrate":
        return _migrate(env)
    if action == "serve":
        return _serve(env)
    if action == "seed":
        _seed(env)
        return 0
    raise ValueError(f"Unknown action: {action}")


if __name__ == "__main__":
    raise SystemExit(main())
