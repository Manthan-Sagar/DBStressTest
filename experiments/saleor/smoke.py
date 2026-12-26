"""Build a Saleor template and check startup without querying products."""

import json
from pathlib import Path
import sys

import httpx
import psycopg

from dbcheck.cli import _build_templates
from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import create_managed_db, drop_managed_db

sys.path.insert(0, str(Path(__file__).resolve().parent))
from target import stop_server  # noqa: E402

APP = Path(__file__).resolve().parents[3] / "dbcheck-saleor"
NAME = "dbcheck_tmp_saleor_smoke"


def smoke(cfg: DbcheckConfig):
    pg, version = ensure_postgres(cfg.postgres)
    if pg.host != "127.0.0.1" or pg.container_name != "dbcheck-saleor-pg16":
        raise RuntimeError("Use the dedicated local Saleor database")
    schema, scale_rows, _, _ = _build_templates(
        pg,
        cfg,
        APP,
        cfg.seed.scale_rows_per_root_table,
        need_boundary=False,
        need_scale=True,
    )
    drop_managed_db(pg, NAME)
    create_managed_db(pg, NAME, template="dbcheck_tpl_scale")
    try:
        with psycopg.connect(build_dsn(pg, NAME)) as db:
            counts = db.execute(
                "SELECT (SELECT count(*) FROM django_migrations),"
                " (SELECT count(*) FROM product_product),"
                " (SELECT count(*) FROM product_productvariant),"
                " (SELECT count(*) FROM warehouse_stock)"
            ).fetchone()
        expected_products = max(100, cfg.seed.scale_rows_per_root_table // 5)
        expected_variants = expected_products * 5
        if not counts or counts[1:] != (
            expected_products,
            expected_variants,
            expected_variants,
        ):
            raise RuntimeError(f"Unexpected seed counts {counts}")
        with (
            start_app(cfg.app, pg, NAME, APP) as server,
            httpx.Client(
                base_url=server.base_url, timeout=30, trust_env=False
            ) as client,
        ):
            health = client.get("/health/")
            health.raise_for_status()
            # Public GraphQL endpoint. This checks anonymous access only.
            response = client.post(
                "/graphql/", json={"query": "query Smoke { __typename }"}
            )
            response.raise_for_status()
            if response.json().get("data", {}).get("__typename") != "Query":
                raise RuntimeError("GraphQL smoke failed")
            print(
                json.dumps(
                    {
                        "postgres": version,
                        "tables": len(schema.tables),
                        "schemaHash": schema.schema_hash,
                        "rows": scale_rows,
                        "migrations": counts[0],
                        "products": counts[1],
                        "variants": counts[2],
                        "stocks": counts[3],
                        "health": health.status_code,
                        "graphql": response.status_code,
                    }
                )
            )
    finally:
        stop_server()
        drop_managed_db(pg, NAME)
    return schema


if __name__ == "__main__":
    smoke(DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_bytes()))
