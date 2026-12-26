"""Bridge dbcheck disposable PG16 to official Wakapi container (no source checkout)."""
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
APP = HERE.parents[3] / "dbcheck-v2-wakapi"
STATE = APP / ".dbcheck"
IMAGE = "ghcr.io/muety/wakapi@sha256:aae8ad1fcc0c369ed38d3ba0bcac66169b02c6b0773712249a297b36b9729a9c"
APP_CONTAINER = "dbcheck-v2-wakapi-app"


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
            "salt": secrets.token_hex(24),
            "password": "BenchPass!2026_" + secrets.token_hex(6),
            "apiKey": str(secrets.token_hex(16)),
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
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "v2-wakapi":
        raise RuntimeError(f"Unmanaged container named {APP_CONTAINER}")
    subprocess.run(["docker", "rm", "-f", APP_CONTAINER], capture_output=True, check=False)


def _wakapi_env(env: dict[str, str]) -> dict[str, str]:
    sec = _secrets()
    return {
        "ENVIRONMENT": "prod",
        "WAKAPI_DB_TYPE": "postgres",
        "WAKAPI_DB_HOST": "host.docker.internal",
        "WAKAPI_DB_PORT": env["PGPORT"],
        "WAKAPI_DB_USER": env["PGUSER"],
        "WAKAPI_DB_PASSWORD": env["PGPASSWORD"],
        "WAKAPI_DB_NAME": env["PGDATABASE"],
        "WAKAPI_PASSWORD_SALT": sec["salt"],
        "WAKAPI_LISTEN_IPV4": "0.0.0.0",
        "WAKAPI_PORT": "3000",
        "WAKAPI_INSECURE_COOKIES": "true",
        "WAKAPI_ALLOW_SIGNUP": "true",
        "WAKAPI_PUBLIC_URL": "http://127.0.0.1:3000",
    }


def _serve(env: dict[str, str]) -> int:
    port = env.pop("PORT", "3000")
    stop_container()
    cenv = _wakapi_env(env)
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-wakapi",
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
    import urllib.request
    stop_container()
    cenv = _wakapi_env(env)
    cmd = [
        "docker", "run", "--rm", "-d", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-wakapi",
        "-p", "127.0.0.1:18086:3000",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.append(IMAGE)
    proc_env = os.environ.copy()
    proc_env.update(cenv)
    subprocess.check_call(cmd, env=proc_env, stdout=subprocess.DEVNULL)
    try:
        for _ in range(60):
            time.sleep(0.5)
            try:
                with urllib.request.urlopen("http://127.0.0.1:18086/api/health", timeout=2) as r:
                    if r.status == 200:
                        return 0
            except Exception:
                pass
        raise RuntimeError("Wakapi migrate healthcheck timed out")
    finally:
        stop_container()


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_wakapi_audit", "dbcheck_tmp_wakapi_smoke", "dbcheck_tmp_eval_a", "dbcheck_tmp_eval_b1", "dbcheck_tmp_eval_b2"):
        raise RuntimeError(f"Unsupported seed DB {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    api_key = _secrets()["apiKey"]
    with psycopg.connect(env["DATABASE_URL"]) as db:
        db.execute("TRUNCATE summary_items, summaries, durations, heartbeats, language_mappings, aliases, project_labels, api_keys, leaderboard_items, users RESTART IDENTITY CASCADE")
        db.execute(
            """
            INSERT INTO users (id, api_key, email, password, created_at, last_logged_in_at, is_admin, has_data, start_of_week, heartbeats_timeout_sec, auth_type)
            VALUES ('bench', %s, 'bench@example.invalid', '!disabled!', NOW(), NOW(), false, true, 1, 600, 'local')
            """,
            (api_key,),
        )
        db.execute(
            "INSERT INTO api_keys (api_key, user_id, read_only, label) VALUES (%s, 'bench', false, 'bench-key')",
            (api_key,),
        )
        # Seed 2000 heartbeats across the past 3 days, 10 projects, 5 languages, with 150 tied timestamps.
        db.execute(
            """
            INSERT INTO heartbeats (
                user_id, entity, type, category, project, branch, language, is_write,
                editor, operating_system, machine, user_agent, time, hash, created_at
            )
            SELECT
                'bench',
                '/repo/proj-' || (((g - 1) %% 10) + 1) || '/file-' || g || '.go',
                'file',
                'coding',
                'proj-' || (((g - 1) %% 10) + 1),
                'main',
                (ARRAY['Go','Python','TypeScript','SQL','Rust'])[((g - 1) %% 5) + 1],
                (g %% 4 = 0),
                (ARRAY['vscode','neovim','goland'])[((g - 1) %% 3) + 1],
                (ARRAY['Linux','Windows'])[((g - 1) %% 2) + 1],
                'bench-host',
                'wakatime/v1.0',
                CASE WHEN g <= 150 THEN date_trunc('hour', NOW()) - interval '2 hours'
                     ELSE date_trunc('hour', NOW()) - ((g %% 2880) * interval '1 minute')
                END,
                substr(md5('hb-' || g), 1, 17),
                NOW()
            FROM generate_series(1, %s) g
            """,
            (n,),
        )
        db.execute(
            """
            INSERT INTO language_mappings (user_id, extension, language)
            SELECT 'bench', 'x' || g, 'Lang' || g
            FROM generate_series(1, 5) g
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
