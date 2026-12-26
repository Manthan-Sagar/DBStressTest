"""Bridge dbcheck disposable PG16 to official Gatus container (no source checkout)."""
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
APP = HERE.parents[3] / "dbcheck-v2-gatus"
STATE = APP / ".dbcheck"
IMAGE = "twinproduction/gatus@sha256:380c038daf304e29296a0a943b4e5da7b9e678bb28b6a2bef68df5bda44bbf05"
APP_CONTAINER = "dbcheck-v2-gatus-app"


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
            "pushToken": "gatus_push_" + secrets.token_hex(12),
            "externalToken": "gatus_ext_" + secrets.token_hex(12),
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
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "v2-gatus":
        raise RuntimeError(f"Unmanaged container named {APP_CONTAINER}")
    subprocess.run(["docker", "rm", "-f", APP_CONTAINER], capture_output=True, check=False)


def _write_config(env: dict[str, str]) -> Path:
    STATE.mkdir(parents=True, exist_ok=True)
    sec = _secrets()
    dsn = (
        f"postgres://{env['PGUSER']}:{env['PGPASSWORD']}"
        f"@host.docker.internal:{env['PGPORT']}/{env['PGDATABASE']}?sslmode=disable"
    )
    cfg = f"""storage:
  type: postgres
  path: "{dsn}"
  maximum-number-of-results: 200
  maximum-number-of-events: 200

metrics: false
alerting: {{}}

endpoints:
  - name: self-health
    group: core
    url: "http://127.0.0.1:8080/health"
    interval: 24h
    conditions:
      - "[STATUS] == 200"

external-endpoints:
  - name: api-push
    group: core
    token: "{sec['pushToken']}"
    heartbeat:
      interval: 10m
  - name: worker-push
    group: core
    token: "{sec['pushToken']}"
    heartbeat:
      interval: 10m
"""
    cfg_path = STATE / "config.yaml"
    cfg_path.write_text(cfg, encoding="utf-8")
    return cfg_path


def _serve(env: dict[str, str]) -> int:
    port = env.pop("PORT", "8080")
    stop_container()
    cfg_path = _write_config(env)
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-gatus",
        "-p", f"127.0.0.1:{port}:8080",
        "-e", "GATUS_CONFIG_PATH=/config/config.yaml",
        "-e", "GATUS_LOG_LEVEL=WARN",
        "-v", f"{cfg_path.as_posix()}:/config/config.yaml:ro",
        IMAGE,
    ]

    def _cleanup(*_args: object) -> None:
        stop_container()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    signal.signal(signal.SIGINT, _cleanup)
    proc = subprocess.Popen(cmd)
    try:
        return proc.wait()
    finally:
        stop_container()


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_gatus_audit", "dbcheck_tmp_gatus_smoke"):
        raise RuntimeError(f"Unsupported seed DB {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    with psycopg.connect(env["DATABASE_URL"]) as db:
        # Ensure configured external endpoints exist (Gatus also upserts them on boot).
        db.execute(
            """
            INSERT INTO endpoints (endpoint_key, endpoint_name, endpoint_group)
            VALUES
              ('core_api-push', 'api-push', 'core'),
              ('core_worker-push', 'worker-push', 'core')
            ON CONFLICT (endpoint_key) DO NOTHING
            """
        )
        # Seed additional endpoints and historical results for scale read/explain checks.
        db.execute(
            """
            INSERT INTO endpoints (endpoint_key, endpoint_name, endpoint_group)
            SELECT 'svc_svc-' || lpad(g::text, 2, '0'), 'svc-' || lpad(g::text, 2, '0'), 'svc'
            FROM generate_series(1, 18) g
            ON CONFLICT (endpoint_key) DO NOTHING
            """
        )
        ep_ids = [r[0] for r in db.execute(
            "SELECT endpoint_id FROM endpoints WHERE endpoint_group = 'svc' ORDER BY endpoint_id"
        ).fetchall()]
        for idx, ep_id in enumerate(ep_ids):
            db.execute(
                """
                INSERT INTO endpoint_results (
                    endpoint_id, success, errors, connected, status, dns_rcode,
                    certificate_expiration, domain_expiration, hostname, ip,
                    duration, timestamp
                )
                SELECT
                    %s, (g %% 10 <> 0), '', true, CASE WHEN g %% 10 = 0 THEN 500 ELSE 200 END, '',
                    0, 0, 'svc.local', '127.0.0.1', 25000000 + g * 1000,
                    NOW() - ((g + %s) * interval '1 minute')
                FROM generate_series(1, %s) g
                """,
                (ep_id, idx, max(n // len(ep_ids), 20)),
            )
            db.execute(
                """
                INSERT INTO endpoint_events (endpoint_id, event_type, event_timestamp)
                SELECT %s, CASE WHEN g %% 2 = 0 THEN 'HEALTHY' ELSE 'UNHEALTHY' END,
                       NOW() - (g * interval '10 minute')
                FROM generate_series(1, 10) g
                """,
                (ep_id,),
            )
        db.execute(
            """
            INSERT INTO endpoint_result_conditions (endpoint_result_id, condition, success)
            SELECT endpoint_result_id, '[STATUS] == 200', success
            FROM endpoint_results
            """
        )
        db.execute("ANALYZE")
        db.commit()


def _migrate(env: dict[str, str]) -> int:
    # Gatus creates its PostgreSQL schema automatically on first server start.
    # Start it briefly until /api/v1/endpoints/statuses responds 200, then stop cleanly.
    import time
    import urllib.request
    stop_container()
    cfg_path = _write_config(env)
    cmd = [
        "docker", "run", "--rm", "-d", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=v2-gatus",
        "-p", "127.0.0.1:18089:8080",
        "-e", "GATUS_CONFIG_PATH=/config/config.yaml",
        "-e", "GATUS_LOG_LEVEL=WARN",
        "-v", f"{cfg_path.as_posix()}:/config/config.yaml:ro",
        IMAGE,
    ]
    subprocess.check_call(cmd, stdout=subprocess.DEVNULL)
    try:
        for _ in range(45):
            time.sleep(0.5)
            try:
                with urllib.request.urlopen("http://127.0.0.1:18089/api/v1/endpoints/statuses", timeout=2) as r:
                    if r.status == 200:
                        return 0
            except Exception:
                pass
        raise RuntimeError("Gatus migrate healthcheck timed out")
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
    if action == "serve":
        return _serve(env)
    if action == "seed":
        _seed(env)
        return 0
    raise SystemExit("usage: target.py migrate|serve|seed|cleanup")


if __name__ == "__main__":
    raise SystemExit(main())
