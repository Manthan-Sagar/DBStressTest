"""Bridge dbcheck disposable PG16 to official Shlink 5.2.1 container (no source checkout)."""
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
APP = HERE.parents[3] / "dbcheck-blind-shlink"
STATE = APP / ".dbcheck"
IMAGE = "shlinkio/shlink@sha256:541d6ac3d3465e82588b716a48b3aa0d43ae5fec7c8b01ec78e8b185bef651f1"
APP_CONTAINER = "dbcheck-blind-shlink-app"
MIGRATE_CONTAINER = "dbcheck-blind-shlink-migrate"


def _guard_env() -> dict[str, str]:
    env = os.environ.copy()
    if env.get("PGHOST") != "127.0.0.1" or not env.get("PGDATABASE", "").startswith(
        ("dbcheck_tpl_", "dbcheck_tmp_")
    ):
        raise RuntimeError("Expected local disposable dbcheck database")
    return env


def _api_key() -> str:
    STATE.mkdir(parents=True, exist_ok=True)
    key_file = STATE / "api_key.txt"
    if not key_file.is_file():
        key_file.write_text("shlink_" + secrets.token_hex(16), encoding="utf-8")
    return key_file.read_text(encoding="utf-8").strip()


def stop_container(name: str = APP_CONTAINER) -> None:
    if name not in {APP_CONTAINER, MIGRATE_CONTAINER}:
        raise ValueError("Unknown Shlink fixture container")
    res = subprocess.run(
        ["docker", "inspect", "--type", "container", "--format", "{{json .Config.Labels}}", name],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if res.returncode != 0:
        if "No such container" in res.stderr or "No such object" in res.stderr:
            return
        raise RuntimeError(res.stderr.strip())
    labels = json.loads(res.stdout) or {}
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "blind-shlink":
        raise RuntimeError(f"Unmanaged container named {name}")
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


def _shlink_env(env: dict[str, str]) -> dict[str, str]:
    return {
        "DEFAULT_DOMAIN": "s.local",
        "IS_HTTPS_ENABLED": "false",
        "TIMEZONE": "UTC",
        "DB_DRIVER": "postgres",
        "DB_HOST": "host.docker.internal",
        "DB_PORT": env["PGPORT"],
        "DB_USER": env["PGUSER"],
        "DB_PASSWORD": env["PGPASSWORD"],
        "DB_NAME": env["PGDATABASE"],
        "INITIAL_API_KEY": _api_key(),
        "GEOLITE_LICENSE_KEY": "",
        "ANONYMIZE_REMOTE_ADDR": "true",
        "TRACK_ORPHAN_VISITS": "false",
        "AUTO_RESOLVE_TITLES": "false",
        "WEB_WORKER_NUM": "1",
        "TASK_WORKER_NUM": "1",
        "MATOMO_ENABLED": "false",
    }


def _migrate(env: dict[str, str]) -> int:
    stop_container(MIGRATE_CONTAINER)
    cenv = _shlink_env(env)
    cmd = [
        "docker", "run", "--rm", "--name", MIGRATE_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=blind-shlink",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.extend([
        "--entrypoint", "/bin/sh", IMAGE, "-c",
        "php bin/cli db:create && php bin/cli db:migrate",
    ])
    proc_env = os.environ.copy()
    proc_env.update(cenv)
    try:
        return subprocess.call(cmd, env=proc_env)
    finally:
        stop_container(MIGRATE_CONTAINER)


def _serve(env: dict[str, str]) -> int:
    port = env.pop("PORT", "8080")
    stop_container(APP_CONTAINER)
    cenv = _shlink_env(env)
    cenv["PORT"] = "8080"
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true", "--label", "dbcheck.fixture=blind-shlink",
        "-p", f"127.0.0.1:{port}:8080",
    ]
    for k in cenv:
        cmd.extend(["-e", k])
    cmd.append(IMAGE)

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
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_shlink_audit", "dbcheck_tmp_shlink_smoke"):
        raise RuntimeError(f"Unsupported seed DB {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    api_key = _api_key()
    import hashlib
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    with psycopg.connect(env["DATABASE_URL"]) as db:
        # Shlink 5.x stores SHA-256 hash or raw key depending on version; insert hashed key and verify via HTTP.
        db.execute(
            "INSERT INTO api_keys (id, key, name, enabled) VALUES (1, %s, 'blind-bench', true) ON CONFLICT DO NOTHING",
            (key_hash,),
        )
        # Seed 5 tags.
        tags = [(1, "alpha"), (2, "beta"), (3, "gamma"), (4, "delta"), (5, "eps")]
        for tid, tname in tags:
            db.execute("INSERT INTO tags (id, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tid, tname))
        # Seed n short URLs; newest 200 share one tied timestamp.
        db.execute(
            """
            INSERT INTO short_urls (
                id, original_url, long_url_hash, short_code, date_created,
                title, title_was_auto_resolved, crawlable, forward_query, author_api_key_id
            )
            SELECT
                i,
                'https://example.invalid/item/' || i,
                decode(md5('https://example.invalid/item/' || i), 'hex'),
                'code' || lpad(i::text, 5, '0'),
                CASE
                    WHEN i > %s - 200 THEN '2026-06-01 12:00:00'::timestamp
                    ELSE '2026-01-01 00:00:00'::timestamp + (i * interval '1 second')
                END,
                'Item ' || i,
                false,
                false,
                true,
                1
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (n, n),
        )
        # Overlapping tags: i%2==0 -> alpha, i%3==0 -> beta, i%5==0 -> gamma, i%7==0 -> delta, i%11==0 -> eps.
        db.execute(
            """
            INSERT INTO short_urls_in_tags (short_url_id, tag_id)
            SELECT s.id, t.tag_id
            FROM short_urls s
            CROSS JOIN LATERAL (
                VALUES
                    (1, (s.id % 2 = 0)),
                    (2, (s.id % 3 = 0)),
                    (3, (s.id % 5 = 0)),
                    (4, (s.id % 7 = 0)),
                    (5, (s.id % 11 = 0))
            ) AS t(tag_id, hit)
            WHERE t.hit
            """
        )
        # 500 synthetic visits across short_url_id=1..50 (heavy on id=1).
        db.execute(
            """
            INSERT INTO visits (
                id, referer, date, remote_addr, user_agent, visited_url,
                type, potential_bot, redirect_url, short_url_id
            )
            SELECT
                v,
                'https://ref.invalid/',
                '2026-06-01 12:00:00'::timestamp + (v * interval '1 second'),
                '127.0.0.1',
                'BenchAgent/1.0',
                'http://s.local/code00001',
                'valid_short_url',
                false,
                'https://example.invalid/item/1',
                CASE WHEN v <= 250 THEN 1 ELSE ((v - 250) % 50) + 1 END
            FROM generate_series(1, 500) AS v
            ORDER BY v
            """
        )
        db.execute(
            """
            INSERT INTO short_url_visits_counts (id, potential_bot, count, slot_id, short_url_id)
            VALUES (1, false, 250, 1, 1)
            """
        )
        for tbl in ("api_keys", "tags", "short_urls", "visits", "short_url_visits_counts"):
            db.execute(f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), COALESCE((SELECT max(id) FROM {tbl}), 1))")
        db.commit()
        print("SHLINK_SEEDED", n)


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
