"""Independent HTTP + SQL audits for blind apps (Shlink, Memos, Fider)."""
from __future__ import annotations

import concurrent.futures
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import uuid

import httpx
import psycopg

from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import apply_migrations, create_managed_db, drop_managed_db

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent


def _trace(client: httpx.Client, obs: psycopg.Connection, pg_name: str, path: str, headers=None):
    since = datetime.now(timezone.utc).isoformat()
    tok = uuid.uuid4().hex
    obs.execute(f"DO $$ BEGIN RAISE LOG '{tok}s'; END $$")
    r = client.get(path, headers=headers or {})
    r.raise_for_status()
    data = r.json()
    obs.execute(f"DO $$ BEGIN RAISE LOG '{tok}e'; END $$")
    raw = subprocess.run(["docker", "logs", "--since", since, pg_name], check=True, capture_output=True, encoding="utf-8", errors="replace")
    txt = raw.stdout + "\n" + raw.stderr
    assert tok + "s" in txt and tok + "e" in txt
    seg = txt.split(tok + "s")[-1].split(tok + "e")[0]
    verbs = re.findall(r"LOG:\s+(?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH)\b", seg, re.I)
    return data, len(verbs)


def _prep_db(pg, name: str, app: Path, cfg: DbcheckConfig) -> str:
    dbn = f"dbcheck_tmp_{name}_audit"
    drop_managed_db(pg, dbn)
    create_managed_db(pg, dbn, role="tmp")
    apply_migrations(pg, dbn, app, command=cfg.migrations.command, timeout_ms=cfg.migrations.timeout_ms)
    env = os.environ.copy()
    env.update(PGHOST=pg.host, PGPORT=str(pg.port), PGDATABASE="dbcheck_tpl_scale", PGUSER=pg.user, PGPASSWORD=pg.password, DATABASE_URL=build_dsn(pg, dbn), DBCHECK_SCALE_ROWS="2000")
    sys.path.insert(0, str(HERE / name))
    import importlib
    mod = importlib.import_module("target")
    importlib.reload(mod)
    mod._seed(env)
    return dbn, mod


def audit_shlink() -> dict:
    app = ROOT.parent / "dbcheck-blind-shlink"
    cfg = DbcheckConfig.model_validate_json((app / "dbcheck.config.json").read_text())
    api_key = (app / ".dbcheck" / "api_key.txt").read_text().strip()
    hdr = {"X-Api-Key": api_key, "Accept": "application/json"}
    pg, ver = ensure_postgres(cfg.postgres)
    dbn, mod = _prep_db(pg, "shlink", app, cfg)
    try:
        with psycopg.connect(build_dsn(pg), autocommit=True) as obs:
            obs.execute(f"ALTER DATABASE {dbn} SET log_statement='all'")
            with start_app(cfg.app, pg, dbn, app) as srv, psycopg.connect(build_dsn(pg, dbn), autocommit=True) as db, httpx.Client(base_url=srv.base_url, headers=hdr, timeout=30, trust_env=False) as c:
                c.get("/rest/v3/short-urls?itemsPerPage=5").raise_for_status()
                counts = {}
                for k, path in [
                    ("all_5", "/rest/v3/short-urls?itemsPerPage=5"),
                    ("all_20", "/rest/v3/short-urls?itemsPerPage=20"),
                    ("all_50", "/rest/v3/short-urls?itemsPerPage=50"),
                    ("any_5", "/rest/v3/short-urls?tags[]=alpha&tags[]=beta&tagsMode=any&itemsPerPage=5"),
                    ("any_50", "/rest/v3/short-urls?tags[]=alpha&tags[]=beta&tagsMode=any&itemsPerPage=50"),
                    ("visits_5", "/rest/v3/short-urls/code00001/visits?itemsPerPage=5"),
                    ("visits_50", "/rest/v3/short-urls/code00001/visits?itemsPerPage=50"),
                ]:
                    data, n = _trace(c, obs, pg.container_name, path)
                    items = data.get("shortUrls", data.get("visits", {})).get("data", [])
                    counts[k] = {"returned": len(items), "statements": n}
                obs.execute(f"ALTER DATABASE {dbn} RESET log_statement")

                sql_any = db.execute("SELECT count(DISTINCT short_url_id) FROM short_urls_in_tags WHERE tag_id IN (1, 2)").fetchone()[0]
                sql_all = db.execute("SELECT count(*) FROM (SELECT short_url_id FROM short_urls_in_tags WHERE tag_id IN (1, 2) GROUP BY short_url_id HAVING count(DISTINCT tag_id)=2) t").fetchone()[0]
                r_any = [c.get(f"/rest/v3/short-urls?tags[]=alpha&tags[]=beta&tagsMode=any&page={p}&itemsPerPage=25").json() for p in range(1, 5)]
                r_all = [c.get(f"/rest/v3/short-urls?tags[]=alpha&tags[]=beta&tagsMode=all&page={p}&itemsPerPage=25").json() for p in range(1, 5)]
                any_codes = [x["shortCode"] for pg_d in r_any for x in pg_d["shortUrls"]["data"]]
                all_codes = [x["shortCode"] for pg_d in r_all for x in pg_d["shortUrls"]["data"]]
                api_any_total = r_any[0]["shortUrls"]["pagination"]["totalItems"]
                api_all_total = r_all[0]["shortUrls"]["pagination"]["totalItems"]

                # Tied timestamp full walk (first 250 items).
                tied_codes = [x["shortCode"] for p in range(1, 11) for x in c.get(f"/rest/v3/short-urls?orderBy=dateCreated-DESC&page={p}&itemsPerPage=25").json()["shortUrls"]["data"]]

                # Concurrent customSlug race (6 simultaneous).
                bar = threading.Barrier(6)
                def mk(_i):
                    with httpx.Client(base_url=srv.base_url, headers=hdr, timeout=30, trust_env=False) as cc:
                        bar.wait()
                        return cc.post("/rest/v3/short-urls", json={"longUrl": "https://example.invalid/x", "customSlug": "auditrace1"}).status_code
                with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                    slug_sc = sorted(list(pool.map(mk, range(6))))
                slug_rows = db.execute("SELECT count(*) FROM short_urls WHERE short_code='auditrace1'").fetchone()[0]

                # Concurrent redirects/visits on code00002 (initially 0 visits in visits? check before).
                v_before = db.execute("SELECT count(*) FROM visits WHERE short_url_id=2").fetchone()[0]
                c_before = db.execute("SELECT COALESCE(sum(count),0) FROM short_url_visits_counts WHERE short_url_id=2").fetchone()[0]
                bar2 = threading.Barrier(10)
                def hit(_i):
                    with httpx.Client(base_url=srv.base_url, timeout=30, follow_redirects=False, trust_env=False) as cc:
                        bar2.wait()
                        return cc.get("/code00002").status_code
                with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                    hit_sc = list(pool.map(hit, range(10)))
                import time; time.sleep(2)
                v_after = db.execute("SELECT count(*) FROM visits WHERE short_url_id=2").fetchone()[0]
                c_after = db.execute("SELECT COALESCE(sum(count),0) FROM short_url_visits_counts WHERE short_url_id=2").fetchone()[0]

                return {
                    "pgVersion": ver, "sqlCounts": counts,
                    "tagsAny": {"sqlTotal": sql_any, "apiTotal": api_any_total, "returned": len(any_codes), "distinct": len(set(any_codes))},
                    "tagsAll": {"sqlTotal": sql_all, "apiTotal": api_all_total, "returned": len(all_codes), "distinct": len(set(all_codes))},
                    "tiedWalk250": {"returned": len(tied_codes), "distinct": len(set(tied_codes)), "duplicates": len(tied_codes) - len(set(tied_codes))},
                    "customSlugRace": {"statuses": slug_sc, "storedRows": slug_rows},
                    "concurrentRedirects": {"statuses": hit_sc, "visitRowsAdded": v_after - v_before, "counterAdded": c_after - c_before},
                }
    finally:
        mod.stop_container()
        drop_managed_db(pg, dbn)


def audit_memos() -> dict:
    app = ROOT.parent / "dbcheck-blind-memos"
    cfg = DbcheckConfig.model_validate_json((app / "dbcheck.config.json").read_text())
    pg, ver = ensure_postgres(cfg.postgres)
    dbn, mod = _prep_db(pg, "memos", app, cfg)
    try:
        with psycopg.connect(build_dsn(pg), autocommit=True) as obs:
            obs.execute(f"ALTER DATABASE {dbn} SET log_statement='all'")
            with start_app(cfg.app, pg, dbn, app) as srv, psycopg.connect(build_dsn(pg, dbn), autocommit=True) as db, httpx.Client(base_url=srv.base_url, timeout=30, trust_env=False) as c:
                c.get('/api/memos?pageSize=5').raise_for_status()
                _, q5 = _trace(c, obs, pg.container_name, '/api/memos?filter=visibility=="PUBLIC"&pageSize=5')
                _, q50 = _trace(c, obs, pg.container_name, '/api/memos?filter=visibility=="PUBLIC"&pageSize=50')
                obs.execute(f"ALTER DATABASE {dbn} RESET log_statement")

                seen = []
                tok = ""
                pages = 0
                while pages < 10:
                    params = {"pageSize": 25, "filter": 'visibility=="PUBLIC"'}
                    if tok:
                        params["pageToken"] = tok
                    data = c.get("/api/memos", params=params).raise_for_status().json()
                    batch = [m["name"] for m in data.get("memos", [])]
                    seen.extend(batch)
                    pages += 1
                    tok = data.get("nextPageToken") or ""
                    if not tok:
                        break
                # Check SQL total & distinct public memos
                sql_total = db.execute("SELECT count(*) FROM memo WHERE visibility='PUBLIC' AND row_status='NORMAL'").fetchone()[0]
                return {
                    "pgVersion": ver, "sqlCounts": {"q5": q5, "q50": q50},
                    "cursorWalk250": {"pages": pages, "returned": len(seen), "distinct": len(set(seen)), "duplicates": len(seen) - len(set(seen)), "sqlTotal": sql_total},
                }
    finally:
        mod.stop_container()
        drop_managed_db(pg, dbn)


def audit_fider() -> dict:
    app = ROOT.parent / "dbcheck-blind-fider"
    cfg = DbcheckConfig.model_validate_json((app / "dbcheck.config.json").read_text())
    sec = json.loads((app / ".dbcheck" / "secrets.json").read_text())
    hdr = {"Authorization": f"Bearer {sec['apiKey']}", "Accept": "application/json"}
    pg, ver = ensure_postgres(cfg.postgres)
    dbn, mod = _prep_db(pg, "fider", app, cfg)
    try:
        with psycopg.connect(build_dsn(pg), autocommit=True) as obs:
            obs.execute(f"ALTER DATABASE {dbn} SET log_statement='all'")
            with start_app(cfg.app, pg, dbn, app) as srv, psycopg.connect(build_dsn(pg, dbn), autocommit=True) as db, httpx.Client(base_url=srv.base_url, headers=hdr, timeout=30, trust_env=False) as c:
                c.get("/api/v1/posts?limit=5").raise_for_status()
                _, q5 = _trace(c, obs, pg.container_name, "/api/v1/posts?limit=5")
                _, q50 = _trace(c, obs, pg.container_name, "/api/v1/posts?limit=50")
                _, qt5 = _trace(c, obs, pg.container_name, "/api/v1/posts?tags=alpha,beta&limit=5")
                _, qt50 = _trace(c, obs, pg.container_name, "/api/v1/posts?tags=alpha,beta&limit=50")
                obs.execute(f"ALTER DATABASE {dbn} RESET log_statement")

                # Check posts tied timestamps with limit=200
                tied = c.get("/api/v1/posts?view=recent&limit=200").raise_for_status().json()
                tied_ids = [p["number"] for p in tied]

                # Concurrent same-user votes (8) on post 1
                db.execute("DELETE FROM post_votes WHERE post_id=1")
                b1 = threading.Barrier(8)
                def v1(_i):
                    with httpx.Client(base_url=srv.base_url, headers=hdr, timeout=30, trust_env=False) as cc:
                        b1.wait()
                        return cc.post("/api/v1/posts/1/votes").status_code
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    v1_sc = list(pool.map(v1, range(8)))
                v1_rows = db.execute("SELECT count(*) FROM post_votes WHERE post_id=1").fetchone()[0]

                # Concurrent same-user toggle (8) on post 2 (5 rounds)
                toggle_anomalies = 0
                toggle_counts = []
                for _ in range(5):
                    db.execute("DELETE FROM post_votes WHERE post_id=2")
                    b2 = threading.Barrier(8)
                    def tg(_i):
                        with httpx.Client(base_url=srv.base_url, headers=hdr, timeout=30, trust_env=False) as cc:
                            b2.wait()
                            r = cc.post("/api/v1/posts/2/votes/toggle")
                            return r.status_code, (r.json().get("voted") if r.status_code == 200 else None)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                        t_res = list(pool.map(tg, range(8)))
                    rows = db.execute("SELECT count(*) FROM post_votes WHERE post_id=2").fetchone()[0]
                    toggle_counts.append({"rows": rows, "ok": sum(1 for s, _ in t_res if s == 200), "statuses": sorted({s for s, _ in t_res})})
                    if rows not in (0, 1):
                        toggle_anomalies += 1

                # Concurrent multi-user votes (8 distinct users via X-Fider-UserID) on post 2
                db.execute("DELETE FROM post_votes WHERE post_id=2")
                b3 = threading.Barrier(8)
                def vm(uid):
                    with httpx.Client(base_url=srv.base_url, headers={**hdr, "X-Fider-UserID": str(uid)}, timeout=30, trust_env=False) as cc:
                        b3.wait()
                        return cc.post("/api/v1/posts/2/votes").status_code
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    vm_sc = list(pool.map(vm, range(2, 10)))
                vm_rows = db.execute("SELECT count(*) FROM post_votes WHERE post_id=2").fetchone()[0]

                return {
                    "pgVersion": ver, "sqlCounts": {"posts_5": q5, "posts_50": q50, "tags_5": qt5, "tags_50": qt50},
                    "recentLimit200": {"returned": len(tied_ids), "distinct": len(set(tied_ids))},
                    "voteSameUser": {"statuses": v1_sc, "rows": v1_rows},
                    "voteToggle5Rounds": {"anomalies": toggle_anomalies, "rounds": toggle_counts},
                    "voteMultiUser": {"statuses": vm_sc, "rows": vm_rows},
                }
    finally:
        mod.stop_container()
        drop_managed_db(pg, dbn)


if __name__ == "__main__":
    target_name = sys.argv[1]
    res = {"shlink": audit_shlink, "memos": audit_memos, "fider": audit_fider}[target_name]()
    out = HERE / target_name / "observations.json"
    out.write_text(json.dumps(res, indent=2, default=str) + "\n", encoding="utf-8")
    print(json.dumps(res, indent=2, default=str))
