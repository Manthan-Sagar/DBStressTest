"""Bridge dbcheck disposable PG16 to official PostgREST container (no source checkout)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys

import psycopg

HERE = Path(__file__).resolve().parent
APP = HERE.parents[3] / "dbcheck-v2-postgrest"
IMAGE = "postgrest/postgrest@sha256:69ce4e101755c94fd8381ba9a1fc69793a1853fb53dc3482a0771da98205dcaa"
APP_CONTAINER = "dbcheck-v2-postgrest-app"


def _guard_env() -> dict[str, str]:
    env = os.environ.copy()
    if env.get("PGHOST") != "127.0.0.1" or not env.get("PGDATABASE", "").startswith(
        ("dbcheck_tpl_", "dbcheck_tmp_")
    ):
        raise RuntimeError("Expected local disposable dbcheck database")
    return env


def stop_container() -> None:
    res = subprocess.run(
        ["docker", "inspect", "--type", "container", "--format", "{{json .Config.Labels}}", APP_CONTAINER],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if res.returncode != 0:
        if "No such container" in res.stderr or "No such object" in res.stderr:
            return
        raise RuntimeError(res.stderr.strip())
    labels = json.loads(res.stdout) or {}
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "v2-postgrest":
        raise RuntimeError(f"Unmanaged container named {APP_CONTAINER}")
    subprocess.run(["docker", "rm", "-f", APP_CONTAINER], capture_output=True, check=False)


def _migrate(env: dict[str, str]) -> int:
    # Standard PostgREST tutorial-style blog schema in public (so dbcheck introspects tables).
    with psycopg.connect(env["DATABASE_URL"]) as db:
        db.execute("""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'web_anon') THEN
                    CREATE ROLE web_anon NOLOGIN;
                END IF;
            END $$;
            CREATE TABLE IF NOT EXISTS authors (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                name text NOT NULL,
                email text UNIQUE
            );
            CREATE TABLE IF NOT EXISTS articles (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                author_id bigint NOT NULL REFERENCES authors(id) ON DELETE CASCADE,
                title text NOT NULL,
                status text NOT NULL DEFAULT 'published',
                published_at timestamptz NOT NULL DEFAULT now()
            );
            CREATE TABLE IF NOT EXISTS tags (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                slug text NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS article_tags (
                article_id bigint NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
                tag_id bigint NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
                PRIMARY KEY (article_id, tag_id)
            );
            CREATE TABLE IF NOT EXISTS comments (
                id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                article_id bigint NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
                body text NOT NULL,
                created_at timestamptz NOT NULL DEFAULT now()
            );
            GRANT USAGE ON SCHEMA public TO web_anon;
            GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO web_anon;
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO web_anon;
        """)
        db.commit()
    return 0


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_postgrest_audit", "dbcheck_tmp_postgrest_smoke"):
        raise RuntimeError(f"Unsupported seed DB {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    with psycopg.connect(env["DATABASE_URL"]) as db:
        db.execute("TRUNCATE comments, article_tags, tags, articles, authors RESTART IDENTITY CASCADE")
        db.execute(
            "INSERT INTO authors (name, email) "
            "SELECT 'Author ' || g, CASE WHEN g % 5 = 0 THEN NULL ELSE 'a' || g || '@example.invalid' END "
            "FROM generate_series(1, 50) g"
        )
        db.execute(
            "INSERT INTO tags (slug) SELECT 'tag-' || g FROM generate_series(1, 10) g"
        )
        # First 150 articles share one tied published_at to stress pagination determinism.
        db.execute(
            """
            INSERT INTO articles (author_id, title, status, published_at)
            SELECT
                ((g - 1) %% 50) + 1,
                'Article ' || g,
                CASE WHEN g %% 4 = 0 THEN 'draft' ELSE 'published' END,
                CASE WHEN g <= 150 THEN TIMESTAMPTZ '2026-01-01 00:00:00+00'
                     ELSE TIMESTAMPTZ '2025-12-01 00:00:00+00' + (g * interval '1 minute')
                END
            FROM generate_series(1, %s) g
            """,
            (n,),
        )
        db.execute(
            """
            INSERT INTO article_tags (article_id, tag_id)
            SELECT a.id, t.id
            FROM articles a
            CROSS JOIN generate_series(1, 2) k(k)
            JOIN tags t ON t.id = ((a.id + k) % 10) + 1
            ON CONFLICT DO NOTHING
            """
        )
        db.execute(
            """
            INSERT INTO comments (article_id, body)
            SELECT ((g - 1) %% %s) + 1, 'Comment ' || g
            FROM generate_series(1, %s) g
            """,
            (n, n * 2),
        )
        db.execute("ANALYZE")
        db.commit()


def _serve(env: dict[str, str]) -> int:
    port = env.pop("PORT", "3000")
    stop_container()
    db_uri = (
        f"postgres://{env['PGUSER']}:{env['PGPASSWORD']}"
        f"@host.docker.internal:{env['PGPORT']}/{env['PGDATABASE']}"
    )
    cenv = {
        "PGRST_DB_URI": db_uri,
        "PGRST_DB_SCHEMAS": "public",
        "PGRST_DB_ANON_ROLE": "web_anon",
        "PGRST_OPENAPI_MODE": "follow-privileges",
        "PGRST_SERVER_PORT": "3000",
        "PGRST_DB_MAX_ROWS": "200",
        "PGRST_LOG_LEVEL": "warn",
    }
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-postgrest",
        "-p", f"127.0.0.1:{port}:3000",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.append(IMAGE)

    def _cleanup(*_args: object) -> None:
        stop_container()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    signal.signal(signal.SIGINT, _cleanup)
    proc_env = os.environ.copy()
    proc_env.update(cenv)
    proc = subprocess.Popen(cmd, env=proc_env)
    try:
        return proc.wait()
    finally:
        stop_container()


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "cleanup":
        stop_container()
        return 0
    env = _guard_env()
    if action == "migrate":
        return _migrate(env)
    if action == "seed":
        _seed(env)
        return 0
    if action == "serve":
        return _serve(env)
    raise SystemExit("usage: target.py migrate|seed|serve|cleanup")


if __name__ == "__main__":
    raise SystemExit(main())
