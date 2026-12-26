"""Bridge dbcheck disposable PG16 to official Directus 12.8.0 container (no source checkout)."""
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
APP = HERE.parents[3] / "dbcheck-v2-directus"
STATE = APP / ".dbcheck"
IMAGE = "directus/directus@sha256:6bb943bdbcbce928bde9e58c7c66c93e939f2178b4731eba3e6ca2d1aeae5365"
APP_CONTAINER = "dbcheck-v2-directus-app"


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
            "secret": secrets.token_hex(32),
            "adminEmail": "admin@example.com",
            "adminPassword": "BenchPass!2026_" + secrets.token_hex(6),
            "adminToken": "dir_tok_" + secrets.token_hex(20),
        }), encoding="utf-8")
    return json.loads(path.read_text(encoding="utf-8"))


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
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "v2-directus":
        raise RuntimeError(f"Unmanaged container named {APP_CONTAINER}")
    subprocess.run(["docker", "rm", "-f", APP_CONTAINER], capture_output=True, check=False)


def _directus_env(env: dict[str, str]) -> dict[str, str]:
    sec = _secrets()
    return {
        "SECRET": sec["secret"],
        "DB_CLIENT": "pg",
        "DB_HOST": "host.docker.internal",
        "DB_PORT": env["PGPORT"],
        "DB_DATABASE": env["PGDATABASE"],
        "DB_USER": env["PGUSER"],
        "DB_PASSWORD": env["PGPASSWORD"],
        "ADMIN_EMAIL": sec["adminEmail"],
        "ADMIN_PASSWORD": sec["adminPassword"],
        "ADMIN_TOKEN": sec["adminToken"],
        "TELEMETRY": "false",
        "WEBSOCKETS_ENABLED": "false",
        "CACHE_ENABLED": "false",
        "LOG_LEVEL": "warn",
    }


def _serve(env: dict[str, str]) -> int:
    port = env.pop("PORT", "8055")
    stop_container()
    cenv = _directus_env(env)
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-directus",
        "-p", f"127.0.0.1:{port}:8055",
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


def _migrate(env: dict[str, str]) -> int:
    import time
    import urllib.error
    import urllib.request
    stop_container()
    cenv = _directus_env(env)
    tok = _secrets()["adminToken"]
    cmd = [
        "docker", "run", "--rm", "-d", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-directus",
        "-p", "127.0.0.1:18087:8055",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.append(IMAGE)
    proc_env = os.environ.copy()
    proc_env.update(cenv)
    subprocess.check_call(cmd, env=proc_env, stdout=subprocess.DEVNULL)

    def _req(method: str, path: str, data: dict | None = None):
        b = json.dumps(data).encode() if data is not None else None
        h = {"Authorization": f"Bearer {tok}"}
        if data is not None:
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:18087{path}", data=b, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    try:
        for _ in range(90):
            time.sleep(1)
            try:
                s, _ = _req("GET", "/server/ping")
                if s == 200:
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("Directus migrate healthcheck timed out")

        collections = [
            {
                "collection": "authors",
                "meta": {"icon": "person"},
                "schema": {},
                "fields": [
                    {"field": "id", "type": "integer", "schema": {"is_primary_key": True, "has_auto_increment": True}},
                    {"field": "name", "type": "string", "schema": {"is_nullable": False}},
                ],
            },
            {
                "collection": "tags",
                "meta": {"icon": "label"},
                "schema": {},
                "fields": [
                    {"field": "id", "type": "integer", "schema": {"is_primary_key": True, "has_auto_increment": True}},
                    {"field": "slug", "type": "string", "schema": {"is_nullable": False, "is_unique": True}},
                ],
            },
            {
                "collection": "articles",
                "meta": {"icon": "article"},
                "schema": {},
                "fields": [
                    {"field": "id", "type": "integer", "schema": {"is_primary_key": True, "has_auto_increment": True}},
                    {"field": "title", "type": "string", "schema": {"is_nullable": False}},
                    {"field": "status", "type": "string", "schema": {"is_nullable": False, "default_value": "published"}},
                    {"field": "published_at", "type": "timestamp", "schema": {"is_nullable": False}},
                    {"field": "author_id", "type": "integer", "schema": {"is_nullable": True}},
                ],
            },
            {
                "collection": "articles_tags",
                "meta": {"hidden": True},
                "schema": {},
                "fields": [
                    {"field": "id", "type": "integer", "schema": {"is_primary_key": True, "has_auto_increment": True}},
                    {"field": "articles_id", "type": "integer", "schema": {"is_nullable": True}},
                    {"field": "tags_id", "type": "integer", "schema": {"is_nullable": True}},
                ],
            },
        ]
        for col in collections:
            s, b = _req("POST", "/collections", col)
            if s not in (200, 204):
                raise RuntimeError(f"Create collection {col['collection']} failed: {s} {b[:300]}")

        rels = [
            {"collection": "articles", "field": "author_id", "related_collection": "authors"},
            {
                "collection": "articles_tags", "field": "articles_id", "related_collection": "articles",
                "meta": {"one_field": "tags", "junction_field": "tags_id"},
            },
            {
                "collection": "articles_tags", "field": "tags_id", "related_collection": "tags",
                "meta": {"junction_field": "articles_id"},
            },
        ]
        for rel in rels:
            s, b = _req("POST", "/relations", rel)
            if s not in (200, 204):
                raise RuntimeError(f"Create relation {rel} failed: {s} {b[:300]}")
        # Add alias M2M field so ?filter[tags][tags_id][slug] and ?fields=tags.tags_id.slug work.
        s, b = _req("POST", "/fields/articles", {"field": "tags", "type": "alias", "meta": {"special": ["m2m"], "interface": "list-m2m"}})
        if s not in (200, 204):
            # Relation meta may already exist; ignore duplicate-field error only.
            if "already exists" not in b.lower():
                raise RuntimeError(f"Create alias tags field failed: {s} {b[:300]}")
        return 0
    finally:
        stop_container()


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_directus_audit", "dbcheck_tmp_directus_smoke"):
        raise RuntimeError(f"Unsupported seed DB {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    with psycopg.connect(env["DATABASE_URL"]) as db:
        db.execute("TRUNCATE articles_tags, tags, articles, authors RESTART IDENTITY CASCADE")
        db.execute("INSERT INTO authors (name) SELECT 'Author ' || g FROM generate_series(1, 50) g")
        db.execute("INSERT INTO tags (slug) SELECT 'tag-' || g FROM generate_series(1, 10) g")
        db.execute(
            """
            INSERT INTO articles (title, status, published_at, author_id)
            SELECT
                'Article ' || g,
                CASE WHEN g %% 4 = 0 THEN 'draft' ELSE 'published' END,
                CASE WHEN g <= 150 THEN TIMESTAMPTZ '2026-01-01 00:00:00+00'
                     ELSE TIMESTAMPTZ '2025-12-01 00:00:00+00' + (g * interval '1 minute')
                END,
                ((g - 1) %% 50) + 1
            FROM generate_series(1, %s) g
            """,
            (n,),
        )
        # Seed duplicate tag assignments on first 200 articles? Keep realistic unique pairs first!
        db.execute(
            """
            INSERT INTO articles_tags (articles_id, tags_id)
            SELECT a.id, ((a.id + k) % 10) + 1
            FROM articles a
            CROSS JOIN generate_series(1, 2) k(k)
            """
        )
        db.execute("ANALYZE")
        db.commit()


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "cleanup":
        stop_container()
        return 0
    env = _guard_env()
    if action == "migrate":
        return _migrate(env)
    if action == "serve":
        return _serve(env)
    if action == "seed":
        _seed(env)
        return 0
    raise SystemExit("usage: target.py migrate|serve|seed|cleanup")


if __name__ == "__main__":
    raise SystemExit(main())
