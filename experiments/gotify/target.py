"""Start Gotify v3.2.0 only on the disposable dbcheck database and loopback port."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

import httpx
import psycopg

BIN = Path.cwd() / ".dbcheck" / "gotify-windows-amd64.exe"
DATA_DIR = Path.cwd() / ".dbcheck"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _gotify_env(base_env: dict[str, str], port: int, default_pass: str | None = None) -> dict[str, str]:
    pg_conn = (
        f"host={base_env['PGHOST']} port={base_env['PGPORT']} "
        f"user={base_env['PGUSER']} dbname={base_env['PGDATABASE']} "
        f"password={base_env['PGPASSWORD']} sslmode=disable"
    )
    env = base_env.copy()
    env.update(
        GOTIFY_CONFIG_FILE=str(DATA_DIR / "no-config.env"),
        GOTIFY_DATABASE_DIALECT="postgres",
        GOTIFY_DATABASE_CONNECTION=pg_conn,
        GOTIFY_SERVER_LISTENADDR="127.0.0.1",
        GOTIFY_SERVER_PORT=str(port),
        GOTIFY_SERVER_SSL_ENABLED="false",
        GOTIFY_UPLOADEDIMAGESDIR=str(DATA_DIR / "images"),
        GOTIFY_PLUGINSDIR="",
        GOTIFY_REGISTRATION="false",
        GOTIFY_MCP_ENABLED="false",
        GOTIFY_OIDC_ENABLED="false",
        GOTIFY_LOCALAUTH_ENABLED="true",
        GOTIFY_PASSSTRENGTH="4",
        GOTIFY_DEFAULTUSER_NAME="admin",
        NOCOLOR="1",
    )
    if default_pass is not None:
        env["GOTIFY_DEFAULTUSER_PASS"] = default_pass
    return env


def _migrate(base_env: dict[str, str]) -> int:
    if not BIN.is_file():
        raise RuntimeError(f"Missing Gotify binary: {BIN}")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    env = _gotify_env(base_env, port, default_pass=secrets.token_hex(16))
    proc = subprocess.Popen(
        [str(BIN), "serve"],
        cwd=str(Path.cwd()),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    deadline = time.monotonic() + 30.0
    health_url = f"http://127.0.0.1:{port}/health"
    try:
        with httpx.Client(timeout=1.5, trust_env=False) as client:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    out = proc.stdout.read() if proc.stdout else ""
                    raise RuntimeError(f"Gotify exited early ({proc.returncode}) during migrate:\n{out[-1500:]}")
                try:
                    resp = client.get(health_url)
                    if resp.status_code == 200:
                        return 0
                except httpx.HTTPError:
                    pass
                time.sleep(0.15)
        raise RuntimeError(f"Gotify did not become healthy at {health_url} during migrate")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


def _seed(base_env: dict[str, str]) -> None:
    if base_env["PGDATABASE"] != "dbcheck_tpl_scale":
        raise RuntimeError("Only the scale template is supported")
    flows = json.loads((Path.cwd() / "dbcheck.flows.json").read_text(encoding="utf-8"))
    by_id = {f["id"]: f for f in flows["flows"]}
    client_token = by_id["messages_all_dual_limit"]["steps"][0]["headers"]["X-Gotify-Key"]
    app_token = by_id["create_message_burst"]["steps"][0]["headers"]["X-Gotify-Key"]
    n = int(base_env["DBCHECK_SCALE_ROWS"])
    if n < 100:
        raise ValueError("Use at least 100 users")

    dsn = base_env["DATABASE_URL"]
    now = datetime.now(timezone.utc)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with psycopg.connect(dsn) as db:
        admin_row = db.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()
        if not admin_row or admin_row[0] != 1:
            raise RuntimeError(f"Expected migrated admin user with id=1, got {admin_row}")
        user_count = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if user_count != 1:
            raise RuntimeError(f"Expected exactly 1 migrated user before seed, got {user_count}")

        db.execute(
            """
            INSERT INTO users (name, pass, admin, created_at)
            SELECT 'user-' || i, %s, false, %s
            FROM generate_series(2, %s) AS i
            ORDER BY i
            """,
            (b"!synthetic-disabled", start, n),
        )

        # Query applications.sort_key type once so bytea vs text both work cleanly.
        sk_type = db.execute(
            """
            SELECT data_type FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'applications' AND column_name = 'sort_key'
            """
        ).fetchone()[0]
        sk = (lambda s: s.encode("ascii")) if sk_type == "bytea" else (lambda s: s)

        app1_id = db.execute(
            """
            INSERT INTO applications (token, user_id, name, description, internal, image,
                                      default_priority, created_at, last_used, sort_key)
            VALUES (%s, 1, 'Primary Monitor', 'Synthetic primary app', false, '', 2, %s, %s, %s)
            RETURNING id
            """,
            (app_token, start, now, sk("a0")),
        ).fetchone()[0]
        if app1_id != 1:
            raise RuntimeError(f"Expected first seeded application id=1, got {app1_id}")

        app2_id = db.execute(
            """
            INSERT INTO applications (token, user_id, name, description, internal, image,
                                      default_priority, created_at, last_used, sort_key)
            VALUES (%s, 1, 'Secondary Alerts', 'Synthetic secondary app', false, '', 1, %s, %s, %s)
            RETURNING id
            """,
            ("locala2_" + secrets.token_hex(16), start, now, sk("a1")),
        ).fetchone()[0]

        db.execute(
            """
            INSERT INTO clients (token, user_id, name, created_at, last_used, expires_after_inactivity_seconds)
            VALUES (%s, 1, 'Local Reader', %s, %s, 0)
            """,
            (client_token, start, now),
        )

        if sk_type == "bytea":
            db.execute(
                """
                INSERT INTO applications (token, user_id, name, description, internal, image,
                                          default_priority, created_at, last_used, sort_key)
                SELECT 'synth_app_' || u.id, u.id, 'App ' || u.id, 'Synthetic app', false, '', 0, %s, %s, 'a0'::bytea
                FROM users u WHERE u.id >= 2 ORDER BY u.id
                """,
                (start, now),
            )
        else:
            db.execute(
                """
                INSERT INTO applications (token, user_id, name, description, internal, image,
                                          default_priority, created_at, last_used, sort_key)
                SELECT 'synth_app_' || u.id, u.id, 'App ' || u.id, 'Synthetic app', false, '', 0, %s, %s, 'a0'
                FROM users u WHERE u.id >= 2 ORDER BY u.id
                """,
                (start, now),
            )

        # User 1 owns IDs 1..(n*10), interleaved 3:1 between app 1 and app 2.
        # Other users own IDs (n*10+1)..(n*30), placing 40k newer rows ahead of user 1.
        u1_messages = n * 10
        total_messages = n * 30
        db.execute(
            """
            INSERT INTO messages (application_id, message, title, priority, date)
            SELECT
                CASE
                    WHEN i <= %s THEN CASE WHEN i %% 4 = 0 THEN %s ELSE %s END
                    ELSE %s + ((i - %s - 1) %% (%s - 1))
                END,
                repeat('Synthetic notification message body. ', 6),
                'Alert ' || i,
                i %% 5,
                %s + i * interval '1 second'
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (u1_messages, app2_id, app1_id, app2_id + 1, u1_messages, n, start, total_messages),
        )
        counts = {
            tbl: db.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
            for tbl in ("users", "applications", "clients", "messages")
        }
        print("Fixture:", json.dumps(counts))


def main() -> int:
    env = os.environ.copy()
    if env.get("PGHOST") != "127.0.0.1" or not env.get("PGDATABASE", "").startswith(
        ("dbcheck_tpl_", "dbcheck_tmp_")
    ):
        raise RuntimeError("Expected a disposable local database")
    action = sys.argv[1]
    if action == "migrate":
        return _migrate(env)
    if action == "serve":
        port = int(env.pop("PORT", "8080"))
        if not BIN.is_file():
            raise RuntimeError(f"Missing Gotify binary: {BIN}")
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        return subprocess.call([str(BIN), "serve"], env=_gotify_env(env, port))
    if action == "seed":
        _seed(env)
        return 0
    raise ValueError(f"Unknown action: {action}")


if __name__ == "__main__":
    raise SystemExit(main())
