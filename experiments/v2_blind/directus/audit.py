"""Independent HTTP+SQL audit for Directus 12.8.0 blind benchmark."""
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
APP = HERE.parents[3] / "dbcheck-v2-directus"
TARGET = HERE / "target.py"
PORT = 18204


def _req(method: str, path: str, tok: str, data: dict | None = None):
    b = json.dumps(data).encode() if data is not None else None
    h = {"Authorization": f"Bearer {tok}"}
    if data is not None:
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=b, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main() -> int:
    pg, _ = ensure_postgres(PostgresConfig())
    dbname = "dbcheck_tmp_directus_audit"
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
    tok = json.loads((APP / ".dbcheck" / "secrets.json").read_text(encoding="utf-8"))["adminToken"]
    proc = subprocess.Popen([sys.executable, str(TARGET), "serve"], env=env)
    try:
        for _ in range(90):
            time.sleep(0.5)
            try:
                s, _ = _req("GET", "/server/ping", tok)
                if s == 200:
                    break
            except Exception:
                pass
        else:
            raise RuntimeError("Directus did not start")

        obs: dict = {}
        # 1. Test v2 OpenAPI file discovery against Directus /server/specs/oas.
        s_oa, b_oa = _req("GET", "/server/specs/oas", tok)
        oa_file = APP / ".dbcheck" / "openapi.json"
        oa_file.parent.mkdir(parents=True, exist_ok=True)
        oa_file.write_text(b_oa, encoding="utf-8")
        routes_file = discover_routes(APP, openapi_file=str(oa_file)) if s_oa == 200 else []
        obs["openapiStatus"] = s_oa
        obs["openapiFileRouteCount"] = len(routes_file)

        # 2. Check REST & GraphQL pagination + M2M filter_count vs SQL.
        with psycopg.connect(dsn) as db:
            sql_total = db.execute("SELECT count(*) FROM articles").fetchone()[0]
            sql_ordered = [r[0] for r in db.execute(
                "SELECT id FROM articles ORDER BY published_at DESC, id ASC"
            ).fetchall()]
            sql_m2m = [r[0] for r in db.execute(
                "SELECT DISTINCT a.id FROM articles a JOIN articles_tags at ON at.articles_id = a.id "
                "JOIN tags t ON t.id = at.tags_id WHERE t.slug IN ('tag-1','tag-2') ORDER BY a.id ASC"
            ).fetchall()]

        def walk_rest(base: str, pages: int = 8, size: int = 25):
            ids = []
            meta = None
            for p in range(1, pages + 1):
                s, b = _req("GET", f"{base}&page={p}&limit={size}", tok)
                if s != 200:
                    raise RuntimeError(f"{base}: HTTP {s} {b[:200]}")
                d = json.loads(b)
                ids.extend(x["id"] for x in d["data"])
                meta = d.get("meta")
            return ids, meta

        all_ids, all_meta = walk_rest("/items/articles?meta=total_count&sort=-published_at,id")
        m2m_ids, m2m_meta = walk_rest("/items/articles?filter[tags][tags_id][slug][_in]=tag-1,tag-2&meta=filter_count&sort=id")
        obs["restTiedPages"] = {
            "count": len(all_ids), "distinct": len(set(all_ids)),
            "exactMatch": all_ids == sql_ordered[:len(all_ids)],
            "apiTotal": all_meta.get("total_count") if all_meta else None,
            "sqlTotal": sql_total,
        }
        obs["restM2mFilter"] = {
            "count": len(m2m_ids), "distinct": len(set(m2m_ids)),
            "exactMatch": m2m_ids == sql_m2m[:len(m2m_ids)],
            "apiFilterCount": m2m_meta.get("filter_count") if m2m_meta else None,
            "sqlDistinctTotal": len(sql_m2m),
        }

        # 3. Check tied sort WITHOUT tie-breaker on Directus.
        notie_ids, _ = walk_rest("/items/articles?sort=-published_at")
        obs["restTiedNoTiebreaker"] = {
            "count": len(notie_ids), "distinct": len(set(notie_ids)),
            "exactMatchAscId": notie_ids == sql_ordered[:len(notie_ids)],
        }

        # 4. Concurrent duplicate tag slug burst.
        def create_tag(_i: int):
            return _req("POST", "/items/tags", tok, {"slug": "audit-race-tag"})[0]

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            statuses = sorted(ex.map(create_tag, range(8)))
        with psycopg.connect(dsn) as db:
            rows = db.execute("SELECT count(*) FROM tags WHERE slug = 'audit-race-tag'").fetchone()[0]
        obs["dupTagSlugBurst"] = {"statuses": statuses, "rows": rows}

        # 5. Directus GraphQL with variables check.
        gql_ids = []
        for p in range(1, 5):
            s, b = _req("POST", "/graphql", tok, {
                "query": 'query($p: Int, $l: Int) { articles(page: $p, limit: $l, sort: ["-published_at", "id"]) { id } }',
                "variables": {"p": p, "l": 25},
            })
            if s != 200:
                raise RuntimeError(f"gql HTTP {s} {b[:200]}")
            gql_ids.extend(x["id"] for x in json.loads(b)["data"]["articles"])
        obs["graphqlTiedPages"] = {
            "count": len(gql_ids), "distinct": len(set(gql_ids)),
            "idTypes": sorted({type(x).__name__ for x in gql_ids}),
            "exactMatch": [str(x) for x in gql_ids] == [str(x) for x in sql_ordered[:len(gql_ids)]],
        }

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
