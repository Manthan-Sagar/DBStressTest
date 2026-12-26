"""Create a minimal blind git folder, run migrate/boot, and print live table columns."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import psycopg

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db

ROOT = Path(__file__).resolve().parents[2]
PINS = {
    "shlink": "shlink 5.2.1 d7db35353ebc99b2f61de69234d737544024387b\n",
    "fider": "fider sha256:54146ff76bf4fad6cbbecff5cfb114fa42c20de685aa4a944078fd091c5f116f\n",
    "memos": "memos sha256:544d36b5f2a0747addb16e320bd601fddf626e29d71ddcbd371c3443c2636274\n",
}


def ensure_blind_repo(name: str) -> Path:
    app = ROOT.parent / f"dbcheck-blind-{name}"
    app.mkdir(exist_ok=True)
    if not (app / ".git").exists():
        (app / "version.txt").write_text(PINS[name], encoding="utf-8")
        subprocess.run(["git", "-C", str(app), "init", "-q"], check=True)
        subprocess.run(["git", "-C", str(app), "add", "version.txt"], check=True)
        subprocess.run(
            ["git", "-C", str(app), "-c", "user.name=bench", "-c", "user.email=bench@local", "commit", "-qm", f"pin {name}"],
            check=True,
        )
    return app


def main() -> int:
    name = sys.argv[1]
    ensure_blind_repo(name)
    pg, ver = ensure_postgres(PostgresConfig(containerName="dbcheck-pg16", port=55432))
    print(f"PG {ver}", flush=True)
    dbn = f"dbcheck_tmp_{name}_init"
    drop_managed_db(pg, dbn)
    create_managed_db(pg, dbn, role="init")
    target = ROOT / "experiments" / "blind" / name / "target.py"
    try:
        env = os.environ.copy()
        env.update(
            PGHOST=pg.host, PGPORT=str(pg.port), PGDATABASE=dbn,
            PGUSER=pg.user, PGPASSWORD=pg.password, DATABASE_URL=build_dsn(pg, dbn),
        )
        if name == "memos":
            # Memos migrates on boot; wait briefly for /healthz or /api/v1/instance/profile then stop.
            import time, httpx
            env["PORT"] = "55230"
            proc = subprocess.Popen([sys.executable, str(target), "serve"], env=env)
            try:
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    try:
                        r = httpx.get("http://127.0.0.1:55230/healthz", timeout=2, trust_env=False)
                        if r.status_code == 200:
                            print("MEMOS_HEALTH 200", flush=True)
                            break
                    except httpx.HTTPError:
                        time.sleep(0.5)
            finally:
                subprocess.run([sys.executable, str(target), "stop"], check=False)
                proc.wait(timeout=15)
        else:
            rc = subprocess.call([sys.executable, str(target), "migrate"], env=env)
            print(f"MIGRATE_RC {rc}", flush=True)
        with psycopg.connect(build_dsn(pg, dbn)) as conn:
            tbls = conn.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema='public' ORDER BY table_name"
            ).fetchall()
            for (tbl,) in tbls:
                if tbl.startswith("_dbcheck"):
                    continue
                cols = conn.execute(
                    "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
                    "WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position",
                    (tbl,),
                ).fetchall()
                print(f"{tbl}: {[(c[0], c[1], c[2]) for c in cols]}", flush=True)
    finally:
        drop_managed_db(pg, dbn)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
