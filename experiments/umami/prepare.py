"""Prepare the local Umami v3.5.1 checkout. Upstream code is never patched."""
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-umami"
REV = "4ec811d74d063710dc8f1785b629e8f02fe2c92b"
PG_CONTAINER = "dbcheck-umami-pg16"
PG_PORT = 55442
WEBSITE_ID = "11111111-1111-4111-8111-111111111111"

# 2026-06-14T00:00:00Z .. 2026-06-16T23:59:59Z (<= 30d so unit=day is honored).
IST_START = 1781395200000
IST_END = 1781654399999
# 2026-06-01T00:00:00Z .. 2026-06-16T23:59:59Z (covers bulk scale + tied + IST boundary).
JUNE_START = 1780272000000
JUNE_END = 1781654399999


def _init_via_pg_catalog(settings: dict) -> str:
    """Run init without rglobbing node_modules (routes.py/django_routes.py lack pruning)."""
    from dbcheck.config.schema import DbcheckConfig
    from dbcheck.introspect.init_brief import render_init_brief
    from dbcheck.introspect.pg_catalog import introspect_schema
    from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
    from dbcheck.runtime.template_db import apply_migrations, create_managed_db, drop_managed_db

    cfg = DbcheckConfig.model_validate(settings)
    pg_cfg, _ = ensure_postgres(cfg.postgres)
    tmp_db = "dbcheck_tmp_init"
    try:
        drop_managed_db(pg_cfg, tmp_db)
        create_managed_db(pg_cfg, tmp_db, role="init")
        apply_migrations(
            pg_cfg,
            tmp_db,
            APP,
            command=cfg.migrations.command,
            timeout_ms=cfg.migrations.timeout_ms,
        )
        schema = introspect_schema(build_dsn(pg_cfg, tmp_db))
        brief = render_init_brief(schema, [])
        (APP / "dbcheck.init.md").write_text(brief, encoding="utf8")
        print(
            f"Initialized via pg_catalog: dbcheck.config.json, dbcheck.init.md "
            f"(schemaHash={schema.schema_hash}, tables={len(schema.tables)}, routes=0 [skipped rglob over node_modules])"
        )
        return schema.schema_hash
    finally:
        drop_managed_db(pg_cfg, tmp_db)


def prepare() -> None:
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip()
    if head != REV:
        raise RuntimeError(f"Expected Umami v3.5.1 ({REV}), got {head}")

    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    if flows.exists():
        raise RuntimeError("Existing dbcheck.flows.json found; reuse it")

    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": PG_CONTAINER, "port": PG_PORT},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 120000,
            "healthPath": "/api/heartbeat",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 120000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2), encoding="utf8")
    try:
        if (APP / "node_modules").is_dir():
            digest = _init_via_pg_catalog(settings)
        else:
            subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)], check=True)
            brief = (APP / "dbcheck.init.md").read_text(encoding="utf8")
            digest = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]
        token = "umami_" + secrets.token_hex(16)
        headers = {"Authorization": "Bearer " + token}

        flow_list = [
            {
                "id": "pageviews_utc",
                "steps": [
                    {
                        "id": "pv_utc",
                        "method": "GET",
                        "path": f"/api/websites/{WEBSITE_ID}/pageviews?startAt={IST_START}&endAt={IST_END}&unit=day&timezone=UTC",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "pageviews_ist",
                "steps": [
                    {
                        "id": "pv_ist",
                        "method": "GET",
                        "path": f"/api/websites/{WEBSITE_ID}/pageviews?startAt={IST_START}&endAt={IST_END}&unit=day&timezone=Asia/Kolkata",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "stats_ist",
                "steps": [
                    {
                        "id": "stats",
                        "method": "GET",
                        "path": f"/api/websites/{WEBSITE_ID}/stats?startAt={IST_START}&endAt={IST_END}&timezone=Asia/Kolkata",
                        "headers": headers,
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "events_dual_limit",
                "steps": [
                    {
                        "id": "events",
                        "method": "GET",
                        "path": f"/api/websites/{WEBSITE_ID}/events?startAt={JUNE_START}&endAt={JUNE_END}",
                        "headers": headers,
                        "attack": {"mode": "dual_limit", "limitParam": "pageSize", "smallLimit": 5, "largeLimit": 50},
                    }
                ],
            },
            {
                "id": "metrics_path_dual_limit",
                "steps": [
                    {
                        "id": "metrics",
                        "method": "GET",
                        "path": f"/api/websites/{WEBSITE_ID}/metrics?type=path&startAt={JUNE_START}&endAt={JUNE_END}",
                        "headers": headers,
                        "attack": {"mode": "dual_limit", "limitParam": "limit", "smallLimit": 5, "largeLimit": 20},
                    }
                ],
            },
        ]
        flows.write_text(
            json.dumps({"schemaHash": digest, "flows": flow_list}, indent=2),
            encoding="utf8",
        )
    except BaseException:
        config.unlink(missing_ok=True)
        flows.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
