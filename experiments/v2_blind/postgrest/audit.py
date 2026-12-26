"""Independent HTTP+SQL audit for PostgREST blind benchmark."""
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
from dbcheck.introspect.routes import discover_routes
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db

HERE = Path(__file__).resolve().parent
APP = HERE.parents[3] / "dbcheck-v2-postgrest"
TARGET = HERE / "target.py"
PORT = 18201


def _req(method: str, path: str, data: dict | None = None, headers: dict | None = None):
    b = json.dumps(data).encode() if data is not None else None
    h = {"Content-Type": "application/json"} if data is not None else {}
    if headers:
        h.update(headers)
    r = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=b, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode("utf-8", "replace")


def main() -> int:
    pg, _ = ensure_postgres(PostgresConfig())
    dbname = "dbcheck_tmp_postgrest_audit"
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
    proc = subprocess.Popen([sys.executable, str(TARGET), "serve"], env=env)
    try:
        for _ in range(45):
            time.sleep(0.5)
            try:
                s, _, _ = _req("GET", "/articles?limit=1")
                if s == 200:
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("PostgREST did not start")

        obs: dict = {}
        # 1. Test v2 live openapiUrl route discovery against PostgREST root (Swagger 2.0 JSON).
        s_oa, _, b_oa = _req("GET", "/", headers={"Accept": "application/openapi+json"})
        oa_file = APP / ".dbcheck" / "openapi.json"
        oa_file.parent.mkdir(parents=True, exist_ok=True)
        oa_file.write_text(b_oa, encoding="utf-8")
        routes_url = discover_routes(APP, openapi_url=f"http://127.0.0.1:{PORT}/")
        routes_file = discover_routes(APP, openapi_file=str(oa_file))
        obs["openapiStatus"] = s_oa
        obs["openapiUrlRouteCount"] = len(routes_url)
        obs["openapiFileRouteCount"] = len(routes_file)
        obs["openapiSample"] = [f"{r.method} {r.path}" for r in routes_file[:8]]

        # 2. Tied pagination without vs with secondary tie-breaker.
        with psycopg.connect(dsn) as db:
            sql_ordered = [r[0] for r in db.execute(
                "SELECT id FROM articles ORDER BY published_at DESC, id ASC"
            ).fetchall()]
            sql_tag = [r[0] for r in db.execute(
                "SELECT DISTINCT a.id FROM articles a JOIN article_tags at ON at.article_id = a.id "
                "JOIN tags t ON t.id = at.tag_id WHERE t.slug IN ('tag-1','tag-2') ORDER BY a.id ASC"
            ).fetchall()]
            sql_total = db.execute("SELECT count(*) FROM articles").fetchone()[0]

        def walk(path_tmpl: str, pages: int = 8, size: int = 25):
            ids: list[int] = []
            for p in range(pages):
                s, _, b = _req("GET", path_tmpl.format(limit=size, offset=p * size))
                if s != 200:
                    raise RuntimeError(f"{path_tmpl}: HTTP {s}")
                ids.extend(x["id"] for x in json.loads(b))
            return ids

        tie_ok = walk("/articles?select=id&order=published_at.desc,id.asc&limit={limit}&offset={offset}")
        tie_bad = walk("/articles?select=id&order=published_at.desc&limit={limit}&offset={offset}")
        tag_ids = walk("/articles?select=id,tags!inner(slug)&tags.slug=in.(tag-1,tag-2)&order=id.asc&limit={limit}&offset={offset}")
        s_cr, h_cr, _ = _req("GET", "/articles?select=id&limit=1", headers={"Prefer": "count=exact"})
        obs["tiedWithTiebreaker"] = {"count": len(tie_ok), "distinct": len(set(tie_ok)), "exactMatch": tie_ok == sql_ordered[:len(tie_ok)]}
        obs["tiedWithoutTiebreaker"] = {"count": len(tie_bad), "distinct": len(set(tie_bad)), "exactMatch": tie_bad == sql_ordered[:len(tie_bad)]}
        obs["tagInnerFilter"] = {"count": len(tag_ids), "distinct": len(set(tag_ids)), "exactMatch": tag_ids == sql_tag[:len(tag_ids)]}
        obs["contentRangeHeader"] = {"status": s_cr, "value": h_cr.get("content-range"), "sqlTotal": sql_total}

        # 3. Correlated seq scan timing with embedded comments vs without comments.
        t0 = time.perf_counter()
        s1, _, _ = _req("GET", "/articles?select=id,title,authors(name),tags(slug),comments(id)&order=published_at.desc,id.asc&limit=50")
        t_with = round((time.perf_counter() - t0) * 1000, 1)
        t1 = time.perf_counter()
        s2, _, _ = _req("GET", "/articles?select=id,title,authors(name),tags(slug)&order=published_at.desc,id.asc&limit=50")
        t_without = round((time.perf_counter() - t1) * 1000, 1)
        obs["embedLatencyMs"] = {"withComments": t_with, "statusWith": s1, "withoutComments": t_without, "statusWithout": s2}

        # 4. Concurrent NULL email inserts (live proof of UNIQUE_NULLS_DISTINCT) vs non-null email.
        def post_author(payload: dict):
            return _req("POST", "/authors", payload)[0]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            non_null_statuses = sorted(ex.map(post_author, [{"name": "AuditNonNull", "email": "audit-dup@example.invalid"}] * 8))
            null_statuses = sorted(ex.map(post_author, [{"name": "AuditNull", "email": None}] * 6))
        with psycopg.connect(dsn) as db:
            non_null_rows = db.execute("SELECT count(*) FROM authors WHERE email = 'audit-dup@example.invalid'").fetchone()[0]
            null_rows = db.execute("SELECT count(*) FROM authors WHERE name = 'AuditNull' AND email IS NULL").fetchone()[0]
        obs["dupEmailRace"] = {"statuses": non_null_statuses, "rows": non_null_rows}
        obs["nullEmailInsert"] = {"statuses": null_statuses, "rows": null_rows}

        (HERE / "observations.json").write_text(json.dumps(obs, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(obs, indent=2))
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
