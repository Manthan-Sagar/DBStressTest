"""Build PLANKA's fixture and check authentication without touching card endpoints."""
import json
from pathlib import Path
import sys

import httpx
import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent))
from audit import APP, TPL_SCALE, ensure_scale_template
import target
from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db


def main():
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_bytes())
    flows = json.loads((APP / "dbcheck.flows.json").read_bytes())
    headers = flows["flows"][0]["steps"][0]["headers"]
    pg, version = ensure_postgres(cfg.postgres)
    print("PostgreSQL", version, flush=True)
    ensure_scale_template(pg, cfg)
    name = "dbcheck_tmp_planka_smoke"
    drop_managed_db(pg, name)
    create_managed_db(pg, name, template=TPL_SCALE)
    try:
        with psycopg.connect(build_dsn(pg, name)) as conn:
            counts = conn.execute(
                "SELECT count(*),count(*) FILTER (WHERE board_id=100) FROM card"
            ).fetchone()
            print("Total and primary cards", counts, flush=True)
            assert counts == (3000, 2000), "Unexpected fixture size"
        with start_app(cfg.app, pg, name, APP) as app, httpx.Client(
            base_url=app.base_url, trust_env=False, timeout=20
        ) as client:
            bootstrap = client.get("/api/bootstrap")
            bootstrap.raise_for_status()
            unauth = client.get("/api/users/me")
            auth = client.get("/api/users/me", headers=headers)
            print("Bootstrap, anonymous, authenticated", bootstrap.status_code,
                  unauth.status_code, auth.status_code)
            assert unauth.status_code in (401, 403)
            auth.raise_for_status()
            assert str(auth.json()["item"]["id"]) == "1"
    finally:
        target.stop_server()
        drop_managed_db(pg, name)


if __name__ == "__main__":
    main()
