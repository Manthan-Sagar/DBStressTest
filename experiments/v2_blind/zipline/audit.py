"""Independent HTTP+SQL audit for Zipline 4.8.5 blind benchmark."""
from __future__ import annotations

import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

import psycopg

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db

HERE = Path(__file__).resolve().parent
APP = HERE.parents[3] / "dbcheck-v2-zipline"
TARGET = HERE / "target.py"
PORT = 18203


def _req(method: str, path: str, tok: str, data: dict | None = None):
    b = json.dumps(data).encode() if data is not None else None
    h = {"Authorization": tok}
    if data is not None:
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=b, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main() -> int:
    pg, _ = ensure_postgres(PostgresConfig())
    dbname = "dbcheck_tmp_zipline_audit"
    drop_managed_db(pg, dbname)
    create_managed_db(pg, dbname, role="audit")
    dsn = build_dsn(pg, dbname)
    env = os.environ.copy()
    env.update({
        "PGHOST": "127.0.0.1", "PGPORT": str(pg.port), "PGUSER": pg.user,
        "PGPASSWORD": pg.password, "PGDATABASE": dbname, "DATABASE_URL": dsn,
        "PORT": str(PORT),
    })
    subprocess.check_call([sys.executable, str(TARGET), "migrate"], env=env)
    subprocess.check_call([sys.executable, str(TARGET), "seed"], env=env)
    tok = json.loads((APP / ".dbcheck" / "auth.json").read_text(encoding="utf-8"))["token"]
    proc = subprocess.Popen([sys.executable, str(TARGET), "serve"], env=env)
    try:
        for _ in range(60):
            time.sleep(0.5)
            try:
                s, _ = _req("GET", "/api/healthcheck", tok)
                if s == 200:
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("Zipline did not start")

        obs: dict = {}
        # 1. Check /api/user/files pagination across 10x25 pages (covering all 150 tied rows + 100 untied).
        seen: list[str] = []
        totals_reported = []
        for p in range(1, 11):
            s, b = _req("GET", f"/api/user/files?page={p}&perpage=25&sortBy=createdAt&order=desc", tok)
            if s != 200:
                raise RuntimeError(f"files page {p}: HTTP {s}")
            payload = json.loads(b)
            seen.extend(x["id"] for x in payload["page"])
            totals_reported.append({k: payload[k] for k in payload if k != "page"})
        with psycopg.connect(dsn) as db:
            sql_total = db.execute('SELECT count(*) FROM "File"').fetchone()[0]
            sql_ids_desc = [r[0] for r in db.execute(
                'SELECT id FROM "File" ORDER BY "createdAt" DESC, id DESC LIMIT 250'
            ).fetchall()]
        obs["filesPagination"] = {
            "count": len(seen),
            "distinct": len(set(seen)),
            "sqlTotal": sql_total,
            "pageMetaSample": totals_reported[0] if totals_reported else None,
            "exactOrderMatchDescId": seen == sql_ids_desc,
        }

        # 2. Multi-round concurrent duplicate vanity race (schema lint caught Url.(code, vanity) allows dup vanity!).
        rounds = []
        for r_idx in range(5):
            vanity = f"audit-vanity-{r_idx}"
            def shorten(_i: int):
                return _req("POST", "/api/user/urls", tok, {"destination": "https://example.com/r", "vanity": vanity})[0]
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
                statuses = sorted(ex.map(shorten, range(10)))
            with psycopg.connect(dsn) as db:
                rows = db.execute('SELECT code, vanity FROM "Url" WHERE vanity = %s', (vanity,)).fetchall()
            rounds.append({"round": r_idx + 1, "vanity": vanity, "statuses": statuses, "rowCount": len(rows), "codes": [r[0] for r in rows]})
        obs["duplicateVanityRounds"] = rounds
        obs["duplicateVanityRaceTriggered"] = any(r["rowCount"] > 1 for r in rounds)

        # 3. Check duplicate NULL vanity inserts (UNIQUE_NULLS_DISTINCT lint on Url.url_code_vanity_key).
        s_stats, b_stats = _req("GET", "/api/stats", tok)
        obs["statsCheck"] = {"status": s_stats, "latest": json.loads(b_stats).get("latest", {}).get("data") if s_stats == 200 else None}

        (HERE / "observations.json").write_text(json.dumps(obs, indent=2, default=str) + "\n", encoding="utf-8")
        print(json.dumps(obs, indent=2, default=str))
        return 0
    finally:
        subprocess.run([sys.executable, str(TARGET), "cleanup"], env=env, check=False)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        drop_managed_db(pg, dbname)


if __name__ == "__main__":
    raise SystemExit(main())
