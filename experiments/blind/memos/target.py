"""Bridge dbcheck disposable PG16 to official Memos container (no source checkout)."""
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
APP = HERE.parents[3] / "dbcheck-blind-memos"
STATE = APP / ".dbcheck"
IMAGE = "neosmemo/memos@sha256:544d36b5f2a0747addb16e320bd601fddf626e29d71ddcbd371c3443c2636274"
APP_CONTAINER = "dbcheck-blind-memos-app"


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
            "instanceSecret": secrets.token_hex(32),
            "pat": "memos_pat_" + secrets.token_hex(16),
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
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "blind-memos":
        raise RuntimeError(f"Unmanaged container named {APP_CONTAINER}")
    subprocess.run(["docker", "rm", "-f", APP_CONTAINER], capture_output=True, check=False)


def _memos_env(env: dict[str, str]) -> dict[str, str]:
    dsn = (
        f"postgres://{env['PGUSER']}:{env['PGPASSWORD']}"
        f"@host.docker.internal:{env['PGPORT']}/{env['PGDATABASE']}?sslmode=disable"
    )
    return {
        "MEMOS_DRIVER": "postgres",
        "MEMOS_DSN": dsn,
        "MEMOS_PORT": "5230",
        "MEMOS_MODE": "prod",
        "MEMOS_INSTANCE_URL": "http://127.0.0.1:5230",
        "MEMOS_SECRET": _secrets()["instanceSecret"],
    }


def _serve(env: dict[str, str]) -> int:
    port = env.pop("PORT", "5230")
    stop_container()
    cenv = _memos_env(env)
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=blind-memos",
        "-p", f"127.0.0.1:{port}:5230",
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


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_memos_audit", "dbcheck_tmp_memos_smoke"):
        raise RuntimeError(f"Unsupported seed DB {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    with psycopg.connect(env["DATABASE_URL"]) as db:
        # Public memos do not require auth for listing; seed one host user + n PUBLIC memos.
        db.execute(
            """
            INSERT INTO "user" (
                id, created_ts, updated_ts, row_status, username, role,
                email, nickname, password_hash, avatar_url, description
            ) VALUES (
                1, 1767225600, 1767225600, 'NORMAL', 'bench', 'HOST',
                'bench@example.invalid', 'Bench', '!disabled!', '', ''
            )
            """
        )
        # Newest 150 memos share one tied created_ts.
        db.execute(
            """
            INSERT INTO memo (
                id, uid, creator_id, created_ts, updated_ts, row_status,
                content, visibility, pinned, payload
            )
            SELECT
                i,
                'memo-' || lpad(i::text, 5, '0'),
                1,
                CASE WHEN i > %s - 150 THEN 1780315200 ELSE 1767225600 + i END,
                CASE WHEN i > %s - 150 THEN 1780315200 ELSE 1767225600 + i END,
                'NORMAL',
                'Synthetic memo ' || i ||
                    CASE WHEN i %% 2 = 0 THEN ' #alpha' ELSE '' END ||
                    CASE WHEN i %% 3 = 0 THEN ' #beta' ELSE '' END,
                'PUBLIC',
                false,
                '{}'::jsonb
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (n, n, n),
        )
        db.execute("SELECT setval(pg_get_serial_sequence('\"user\"', 'id'), 1)")
        db.execute("SELECT setval(pg_get_serial_sequence('memo', 'id'), %s)", (n,))
        db.commit()
        print("MEMOS_SEEDED", n)


def main() -> int:
    action = sys.argv[1]
    if action == "stop":
        stop_container()
        return 0
    env = _guard_env()
    if action == "serve":
        return _serve(env)
    if action == "seed":
        _seed(env)
        return 0
    if action == "migrate":
        # Memos initializes its latest schema automatically on first boot.
        import time, httpx
        env = env.copy()
        env["PORT"] = "55230"
        proc = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve"], env=env)
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                try:
                    if httpx.get("http://127.0.0.1:55230/healthz", timeout=2, trust_env=False).status_code == 200:
                        return 0
                except httpx.HTTPError:
                    time.sleep(0.5)
            return 1
        finally:
            stop_container()
            proc.wait(timeout=15)
    raise ValueError(f"Unknown action: {action}")


if __name__ == "__main__":
    raise SystemExit(main())
