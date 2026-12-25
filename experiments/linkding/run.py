"""Run from the dbcheck root with Linkding v1.47.0 checked out alongside it."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

from dbcheck.config.schema import DbcheckConfig, FlowsFile
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db
from dbcheck.suites.s2_scale_explain import run_s2_scale_explain

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
APP = ROOT.parent / "dbcheck-linkding"
PY = APP / ".venv/Scripts/python.exe"
TARGET = HERE / "target.py"
OUT = HERE / ".dbcheck"
OUT.mkdir(exist_ok=True)
DB = "dbcheck_tmp_linkding"
TOKEN = secrets.token_hex(20)
if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip() != "24b5ad6cc9bde497b5d1b1e86aed5a2fb7d25c2f":
    raise RuntimeError("Expected Linkding v1.47.0")
cfg = DbcheckConfig.model_validate({
    "postgres": {"containerName": "dbcheck-linkding-pg16", "port": 55433},
    "app": {"startCommand": f'"{PY}" "{TARGET}" serve', "startupTimeoutMs": 30000},
    "migrations": {"command": f'"{PY}" "{TARGET}" migrate', "timeoutMs": 120000},
})
paths = ["/api/bookmarks/", "/api/bookmarks/archived/", "/api/bookmarks/shared/", "/api/tags/"]
flows = FlowsFile.model_validate({"schemaHash": "pending", "flows": [
    {"id": f"list{i}", "steps": [{"id": "list", "method": "GET", "path": path,
     "headers": {"Authorization": "Token " + TOKEN},
     "attack": {"mode": "dual_limit", "smallLimit": 5, "largeLimit": 50}}]}
    for i, path in enumerate(paths)
]})


def stock():
    import re
    config = APP / "dbcheck.config.json"
    spec = APP / "dbcheck.flows.json"
    if config.exists() or spec.exists():
        raise RuntimeError("Use a clean Linkding checkout")
    config.write_text(cfg.model_dump_json(by_alias=True))
    cmd = [sys.executable, "-m", "dbcheck.cli"]
    try:
        subprocess.run(cmd + ["init", "--repo", str(APP)], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf8")
        flows.schema_hash = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]
        spec.write_text(flows.model_dump_json(by_alias=True))
        result = subprocess.run(cmd + ["run", "--repo", str(APP), "--suites", "s2", "--json"],
                                text=True, capture_output=True)
        print(result.returncode, result.stdout[-500:], result.stderr[-700:])
    finally:
        config.unlink()
        spec.unlink(missing_ok=True)


def pages(url, dsn, owner):
    import httpx
    import psycopg

    with psycopg.connect(dsn) as conn, httpx.Client(
        base_url=url, headers={"Authorization": "Token " + TOKEN}, trust_env=False
    ) as client:
        expected = {r[0] for r in conn.execute(
            "SELECT id FROM bookmarks_bookmark WHERE owner_id=%s AND NOT is_archived "
            "AND date_added=(SELECT max(date_added) FROM bookmarks_bookmark "
            "WHERE owner_id=%s AND NOT is_archived)", (owner, owner)
        )}
        result = []
        for size in (10, 20, 50):
            seen = []
            for offset in range(0, len(expected), size):
                response = client.get("/api/bookmarks/", params={"limit": size, "offset": offset})
                response.raise_for_status()
                seen.extend(r["id"] for r in response.json()["results"])
            seen = seen[:len(expected)]
            result.append({"size": size, "expected": len(expected), "distinct": len(set(seen)),
                           "missing": sorted(expected - set(seen)), "ids": seen})
        return result


def experiment():
    pg, version = ensure_postgres(cfg.postgres)
    env = dict(os.environ, PGHOST=pg.host, PGPORT=str(pg.port), PGDATABASE=DB,
               PGUSER=pg.user, PGPASSWORD=pg.password, FIXTURE_TOKEN=TOKEN)
    def target(action):
        subprocess.run([PY, TARGET, action], cwd=APP, env=env, check=True)
    create_managed_db(pg, DB)
    try:
        target("migrate")
        target("seed")
        with start_app(cfg.app, pg, DB, APP) as server:
            findings, metrics = asyncio.run(run_s2_scale_explain(
                server.base_url, build_dsn(pg, DB), pg, DB, flows.flows, cfg.thresholds, []
            ))
            report = {"postgres": version, "findings": [f.model_dump() for f in findings],
                      "metrics": {k: v.model_dump() for k, v in metrics.items()}}
            (OUT / "s2.json").write_text(json.dumps(report, indent=2))
            print([(f.endpoint, f.evidence) for f in findings], flush=True)
            env.update(AUDIT_PATHS=json.dumps(paths), AUDIT_OUT=str(OUT / "django.json"))
            target("audit")
            owner = json.loads((OUT / "django.json").read_text())["owner"]
            checks = [pages(server.base_url, build_dsn(pg, DB), owner) for _ in range(2)]
            (OUT / "pages.json").write_text(json.dumps(checks, indent=2))
            print([(c["size"], c["expected"], c["distinct"]) for c in checks[0]])
    finally:
        drop_managed_db(pg, DB)


if __name__ == "__main__":
    stock() if "--stock" in sys.argv else experiment()
