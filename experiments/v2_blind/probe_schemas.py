"""Boot target apps serially against disposable PG16 and dump live schema + lints (no source reads)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

from dbcheck.config.schema import PostgresConfig
from dbcheck.introspect.pg_catalog import introspect_schema
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db

APPS = {
    "gatus": (18080, "/api/v1/endpoints/statuses", 45),
    "wakapi": (18081, "/api/health", 60),
    "zipline": (18082, "/api/healthcheck", 90),
    "directus": (18083, "/server/ping", 120),
}


def probe(name: str) -> None:
    port, wait_path, timeout_s = APPS[name]
    pg, _ = ensure_postgres(PostgresConfig())
    dbname = f"dbcheck_tmp_{name}_smoke"
    drop_managed_db(pg, dbname)
    create_managed_db(pg, dbname, role="smoke")
    dsn = build_dsn(pg, dbname)
    env = os.environ.copy()
    env.update({
        "PGHOST": "127.0.0.1", "PGPORT": str(pg.port), "PGUSER": pg.user, "PGPASSWORD": pg.password,
        "PGDATABASE": dbname, "DATABASE_URL": dsn, "PORT": str(port),
    })
    p = subprocess.Popen(
        [sys.executable, f"experiments/v2_blind/{name}/target.py", "serve"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
    )
    ok = False
    try:
        for _ in range(timeout_s):
            if p.poll() is not None:
                break
            time.sleep(1)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{wait_path}", timeout=2) as r:
                    if r.status < 500:
                        ok = True
                        body = r.read(300).decode("utf-8", "replace")
                        print(f"=== {name} UP status={r.status} body={body!r} ===", flush=True)
                        break
            except Exception:
                pass
        if not ok:
            print(f"=== {name} FAILED TO BOOT (rc={p.poll()}) ===", flush=True)
            logs = subprocess.run(
                ["docker", "logs", "--tail", "40", f"dbcheck-v2-{name}-app"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
            )
            print(logs.stdout + logs.stderr, flush=True)
        else:
            schema = introspect_schema(dsn)
            from dbcheck.introspect.init_brief import render_init_brief
            out_dir = Path("experiments/v2_blind") / name
            out_dir.mkdir(parents=True, exist_ok=True)
            brief = render_init_brief(schema, [])
            (out_dir / "init_brief.md").write_text(brief, encoding="utf-8")
            print(f"tables ({len(schema.tables)}):", sorted(schema.tables.keys()), flush=True)
            print(f"lints ({len(schema.lints)}):", schema.lints[:15], flush=True)
    finally:
        subprocess.run([sys.executable, f"experiments/v2_blind/{name}/target.py", "cleanup"], env=env, check=False)
        p.terminate()
        try:
            out, _ = p.communicate(timeout=5)
            if not ok and out:
                print(out[-1000:], flush=True)
        except Exception:
            p.kill()
        drop_managed_db(pg, dbname)


if __name__ == "__main__":
    for app in sys.argv[1:]:
        probe(app)
