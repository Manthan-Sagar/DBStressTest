"""Bridge dbcheck disposable PG16 to official Zipline v4 container (no source checkout)."""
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
APP = HERE.parents[3] / "dbcheck-v2-zipline"
STATE = APP / ".dbcheck"
IMAGE = "ghcr.io/diced/zipline@sha256:e2628430fa0af22771d87697e6c0801400b573756590b33e59f851e239e3adb5"
APP_CONTAINER = "dbcheck-v2-zipline-app"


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
            "coreSecret": secrets.token_hex(32),
            "adminPass": "BenchPass!2026_" + secrets.token_hex(6),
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
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "v2-zipline":
        raise RuntimeError(f"Unmanaged container named {APP_CONTAINER}")
    subprocess.run(["docker", "rm", "-f", APP_CONTAINER], capture_output=True, check=False)


def _zipline_env(env: dict[str, str]) -> dict[str, str]:
    sec = _secrets()
    dsn = (
        f"postgres://{env['PGUSER']}:{env['PGPASSWORD']}"
        f"@host.docker.internal:{env['PGPORT']}/{env['PGDATABASE']}"
    )
    return {
        "CORE_SECRET": sec["coreSecret"],
        "CORE_PORT": "3000",
        "CORE_HOSTNAME": "0.0.0.0",
        "CORE_HTTPS_ENABLED": "false",
        "CORE_RETURN_HTTPS_URLS": "false",
        "DATABASE_URL": dsn,
        "DATASOURCE_TYPE": "local",
        "DATASOURCE_LOCAL_DIRECTORY": "/zipline/uploads",
        "CORE_LOGGER_LEVEL": "warn",
    }


def _serve(env: dict[str, str]) -> int:
    port = env.pop("PORT", "3000")
    stop_container()
    cenv = _zipline_env(env)
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-zipline",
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


def _migrate(env: dict[str, str]) -> int:
    import time
    import urllib.error
    import urllib.request
    stop_container()
    cenv = _zipline_env(env)
    cmd = [
        "docker", "run", "--rm", "-d", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-zipline",
        "-p", "127.0.0.1:18088:3000",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.append(IMAGE)
    proc_env = os.environ.copy()
    proc_env.update(cenv)
    subprocess.check_call(cmd, env=proc_env, stdout=subprocess.DEVNULL)

    def _req(method: str, path: str, data: dict | None = None, hdrs: dict[str, str] | None = None):
        b = json.dumps(data).encode() if data is not None else None
        h = {"Content-Type": "application/json"} if data is not None else {}
        if hdrs:
            h.update(hdrs)
        req = urllib.request.Request(f"http://127.0.0.1:18088{path}", data=b, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode("utf-8", "replace")

    try:
        for _ in range(60):
            time.sleep(0.5)
            try:
                s, _, _ = _req("GET", "/api/healthcheck")
                if s == 200:
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("Zipline migrate healthcheck timed out")
        saved_row = STATE / "admin_row.json"
        if saved_row.is_file() and (STATE / "auth.json").is_file():
            # Restore deterministic benchadmin row & token across fresh migrate runs.
            row = json.loads(saved_row.read_text(encoding="utf-8"))
            with psycopg.connect(env["DATABASE_URL"]) as db:
                db.execute('DELETE FROM "User"')
                db.execute(
                    'INSERT INTO "User" (id, "createdAt", "updatedAt", username, password, token, role) '
                    'VALUES (%s, NOW(), NOW(), %s, %s, %s, %s::"Role")',
                    (row["id"], row["username"], row["password"], row["token"], row["role"]),
                )
                db.execute('UPDATE "Zipline" SET "firstSetup" = false')
                db.commit()
            return 0
        sec = _secrets()
        s, h, b = _req("POST", "/api/setup", {"username": "benchadmin", "password": sec["adminPass"]})
        if s != 200:
            raise RuntimeError(f"Zipline setup failed: {s} {b[:300]}")
        setup_data = json.loads(b)
        admin_id = setup_data["user"]["id"]
        cookie = h.get("set-cookie", "").split(";", 1)[0]
        if not cookie:
            s, h, b = _req("POST", "/api/auth/login", {"username": "benchadmin", "password": sec["adminPass"]})
            if s != 200:
                raise RuntimeError(f"Zipline login failed: {s} {b[:300]}")
            cookie = h.get("set-cookie", "").split(";", 1)[0]
        s, _, b = _req("GET", "/api/user/token", hdrs={"Cookie": cookie})
        if s != 200:
            raise RuntimeError(f"Zipline token fetch failed: {s} {b[:300]}")
        tok = json.loads(b)["token"]
        with psycopg.connect(env["DATABASE_URL"]) as db:
            urow = db.execute(
                'SELECT id, username, password, token, role::text FROM "User" WHERE id = %s',
                (admin_id,),
            ).fetchone()
            if urow:
                (STATE / "admin_row.json").write_text(json.dumps({
                    "id": urow[0], "username": urow[1], "password": urow[2],
                    "token": urow[3], "role": urow[4],
                }), encoding="utf-8")
        (STATE / "auth.json").write_text(json.dumps({"adminId": admin_id, "token": tok}), encoding="utf-8")
        return 0
    finally:
        stop_container()


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_zipline_audit", "dbcheck_tmp_zipline_smoke"):
        raise RuntimeError(f"Unsupported seed DB {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    with psycopg.connect(env["DATABASE_URL"]) as db:
        row = db.execute('SELECT id FROM "User" WHERE username = %s', ("benchadmin",)).fetchone()
        if not row:
            raise RuntimeError("Missing benchadmin user; migrate must run first")
        admin_id = row[0]
        db.execute('DELETE FROM "_FileToTag"; DELETE FROM "Thumbnail"; DELETE FROM "File"; DELETE FROM "Tag"; DELETE FROM "Folder"; DELETE FROM "Url";')
        db.execute(
            """
            INSERT INTO "Folder" (id, "createdAt", "updatedAt", name, public, "userId")
            SELECT 'fld_' || lpad(g::text, 3, '0'), NOW(), NOW(), 'Folder ' || g, (g %% 2 = 0), %s
            FROM generate_series(1, 10) g
            """,
            (admin_id,),
        )
        db.execute(
            """
            INSERT INTO "Tag" (id, "createdAt", "updatedAt", name, color, "userId")
            SELECT 'tag_' || lpad(g::text, 2, '0'), NOW(), NOW(), 'tag-' || g, '#3366ff', %s
            FROM generate_series(1, 10) g
            """,
            (admin_id,),
        )
        # First 150 files share one tied createdAt to stress pagination determinism.
        db.execute(
            """
            INSERT INTO "File" (
                id, "createdAt", "updatedAt", name, "originalName", size, type,
                views, favorite, anonymous, "userId", "folderId"
            )
            SELECT
                'file_' || lpad(g::text, 6, '0'),
                CASE WHEN g <= 150 THEN TIMESTAMPTZ '2026-01-01 00:00:00+00'
                     ELSE TIMESTAMPTZ '2025-12-01 00:00:00+00' + (g * interval '1 minute')
                END,
                NOW(),
                'file_' || lpad(g::text, 6, '0') || '.txt',
                'orig_' || g || '.txt',
                1024 + g,
                CASE WHEN g %% 3 = 0 THEN 'image/png' ELSE 'text/plain' END,
                g %% 20,
                (g %% 10 = 0),
                false,
                %s,
                'fld_' || lpad((((g - 1) %% 10) + 1)::text, 3, '0')
            FROM generate_series(1, %s) g
            """,
            (admin_id, n),
        )
        db.execute(
            """
            INSERT INTO "_FileToTag" ("A", "B")
            SELECT f.id, 'tag_' || lpad((((substring(f.id from 6)::int + k) % 10) + 1)::text, 2, '0')
            FROM "File" f
            CROSS JOIN generate_series(1, 2) k(k)
            ON CONFLICT DO NOTHING
            """
        )
        db.execute(
            """
            INSERT INTO "Url" (id, "createdAt", "updatedAt", code, vanity, destination, views, enabled, "userId")
            SELECT
                'url_' || lpad(g::text, 5, '0'),
                CASE WHEN g <= 50 THEN TIMESTAMPTZ '2026-01-01 00:00:00+00'
                     ELSE TIMESTAMPTZ '2025-12-01 00:00:00+00' + (g * interval '1 minute')
                END,
                NOW(),
                'c' || lpad(g::text, 5, '0'),
                CASE WHEN g %% 5 = 0 THEN NULL ELSE 'vanity-' || g END,
                'https://example.com/' || g,
                g %% 10,
                true,
                %s
            FROM generate_series(1, 500) g
            """,
            (admin_id,),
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
