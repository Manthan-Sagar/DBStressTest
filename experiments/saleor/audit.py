"""Independent GraphQL query-growth and Relay cursor audit for Saleor 3.23.56.

Run AFTER engine freeze (not during fixture preparation).
"""
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

import httpx
import psycopg

from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import (
    apply_migrations,
    create_managed_db,
    drop_managed_db,
    freeze_template,
)
from dbcheck.seed.custom import run_custom_seed

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-saleor"
NAME = "dbcheck_tmp_saleor_audit"
TPL_EMPTY = "dbcheck_tpl_empty"
TPL_SCALE = "dbcheck_tpl_scale"

PRODUCTS_NESTED_QUERY = """query ProductsWithVariants($channel: String!, $first: Int!, $after: String) {
  products(channel: $channel, first: $first, after: $after, sortBy: { field: NAME, direction: ASC }) {
    totalCount
    pageInfo { hasNextPage hasPreviousPage startCursor endCursor }
    edges {
      cursor
      node {
        id
        name
        slug
        category { id name }
        variants {
          id
          sku
          name
          quantityAvailable
          pricing {
            price { gross { amount currency } }
          }
        }
      }
    }
  }
}"""

PRODUCTS_CONTROL_QUERY = """query ProductsFlat($channel: String!, $first: Int!, $after: String) {
  products(channel: $channel, first: $first, after: $after, sortBy: { field: NAME, direction: ASC }) {
    totalCount
    pageInfo { hasNextPage endCursor }
    edges { cursor node { id name slug } }
  }
}"""

VARIANTS_QUERY = """query ProductVariantList($channel: String!, $first: Int!, $after: String) {
  productVariants(channel: $channel, first: $first, after: $after) {
    totalCount
    pageInfo { hasNextPage endCursor }
    edges {
      cursor
      node {
        id
        sku
        name
        product { id name slug }
        pricing { price { gross { amount currency } } }
      }
    }
  }
}"""


def ensure_scale_template(pg_cfg, cfg: DbcheckConfig) -> int:
    with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (TPL_SCALE,)
        ).fetchone()
    if exists and "--reseed" not in sys.argv:
        with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
            conn.execute(f"ALTER DATABASE {TPL_SCALE} WITH IS_TEMPLATE false ALLOW_CONNECTIONS true")
        try:
            with psycopg.connect(build_dsn(pg_cfg, TPL_SCALE), autocommit=True) as db:
                return int(db.execute("SELECT COUNT(*) FROM product_product").fetchone()[0])
        finally:
            freeze_template(pg_cfg, TPL_SCALE)

    drop_managed_db(pg_cfg, TPL_EMPTY)
    create_managed_db(pg_cfg, TPL_EMPTY, role="tpl_empty")
    apply_migrations(
        pg_cfg,
        TPL_EMPTY,
        APP,
        sql_dir=cfg.migrations.sql_dir,
        command=cfg.migrations.command,
        timeout_ms=cfg.migrations.timeout_ms,
    )
    freeze_template(pg_cfg, TPL_EMPTY)

    drop_managed_db(pg_cfg, TPL_SCALE)
    create_managed_db(pg_cfg, TPL_SCALE, role="tpl_scale", template=TPL_EMPTY)
    run_custom_seed(
        pg_cfg,
        TPL_SCALE,
        APP,
        cfg.seed.custom_seed_command,
        "scale",
        cfg.seed.scale_rows_per_root_table,
        cfg.seed.prng_seed,
    )
    freeze_template(pg_cfg, TPL_SCALE)
    with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
        conn.execute(f"ALTER DATABASE {TPL_SCALE} WITH IS_TEMPLATE false ALLOW_CONNECTIONS true")
    try:
        with psycopg.connect(build_dsn(pg_cfg, TPL_SCALE), autocommit=True) as db:
            return int(db.execute("SELECT COUNT(*) FROM product_product").fetchone()[0])
    finally:
        freeze_template(pg_cfg, TPL_SCALE)


def _trace_graphql(
    client: httpx.Client,
    observer: psycopg.Connection,
    container: str,
    query: str,
    variables: dict,
) -> dict:
    token = uuid.uuid4().hex
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}start'; END $$")
    resp = client.post("/graphql/", json={"query": query, "variables": variables})
    resp.raise_for_status()
    payload = resp.json()
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}end'; END $$")

    if payload.get("errors"):
        raise RuntimeError(f"GraphQL errors: {payload['errors']}")

    raw = subprocess.run(
        ["docker", "logs", "--tail", "5000", container],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    combined = raw.stdout + "\n" + raw.stderr
    assert token + "start" in combined and token + "end" in combined
    segment = combined.split(token + "start")[-1].split(token + "end")[0]
    sql_verbs = re.findall(
        r"LOG:\s+(?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH)\b",
        segment,
        re.I,
    )
    temp_files = [int(n) for n in re.findall(r"temporary file:.*?size (\d+)", segment)]
    data_root = next(iter(payload["data"].values()))
    return {
        "returned": len(data_root["edges"]),
        "totalCount": data_root["totalCount"],
        "statementCount": len(sql_verbs),
        "tempFileBytes": temp_files,
        "hasNextPage": data_root["pageInfo"]["hasNextPage"],
    }


def _audit_cursor_continuity(
    client: httpx.Client,
    query: str,
    root_key: str,
    page_size: int,
    expected_total: int,
    expected_keys: list[str],
    key_field: str,
) -> dict:
    cursor: str | None = None
    seen_ids: list[str] = []
    seen_keys: list[str] = []
    pages = 0
    while True:
        variables: dict = {"channel": "default-channel", "first": page_size}
        if cursor is not None:
            variables["after"] = cursor
        resp = client.post("/graphql/", json={"query": query, "variables": variables})
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("errors"):
            raise RuntimeError(f"GraphQL errors: {payload['errors']}")
        conn = payload["data"][root_key]
        edges = conn["edges"]
        pages += 1
        for edge in edges:
            seen_ids.append(edge["node"]["id"])
            seen_keys.append(edge["node"][key_field])
        if not conn["pageInfo"]["hasNextPage"]:
            break
        next_cursor = conn["pageInfo"]["endCursor"]
        if not next_cursor or next_cursor == cursor:
            raise RuntimeError(f"Cursor did not advance on page {pages}")
        cursor = next_cursor
        if pages > (expected_total // page_size) + 5:
            raise RuntimeError("Cursor traversal exceeded expected page bound")

    dup_count = len(seen_ids) - len(set(seen_ids))
    missing = sorted(set(expected_keys) - set(seen_keys))
    extra = sorted(set(seen_keys) - set(expected_keys))
    return {
        "pages": pages,
        "pageSize": page_size,
        "expectedTotal": expected_total,
        "collected": len(seen_ids),
        "distinctIds": len(set(seen_ids)),
        "duplicateIds": dup_count,
        "missingKeysCount": len(missing),
        "extraKeysCount": len(extra),
        "exactOrderMatch": seen_keys == expected_keys,
    }


def main() -> int:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf-8"))
    pg, pg_version = ensure_postgres(cfg.postgres)
    ensure_scale_template(pg, cfg)

    drop_managed_db(pg, NAME)
    create_managed_db(pg, NAME, template=TPL_SCALE)
    try:
        with psycopg.connect(build_dsn(pg), autocommit=True) as observer:
            for setting in (
                "log_statement='all'",
                "log_temp_files=0",
                "log_parameter_max_length=0",
                "auto_explain.log_min_duration='0ms'",
            ):
                observer.execute(f"ALTER DATABASE {NAME} SET {setting}")

            with start_app(cfg.app, pg, NAME, APP) as server, psycopg.connect(
                build_dsn(pg, NAME), autocommit=True
            ) as db, httpx.Client(base_url=server.base_url, timeout=30, trust_env=False) as client:
                health = client.get("/health/")
                health.raise_for_status()

                expected_slugs = [
                    r[0]
                    for r in db.execute(
                        "SELECT slug FROM product_product ORDER BY name ASC, slug ASC"
                    ).fetchall()
                ]
                expected_skus = [
                    r[0]
                    for r in db.execute(
                        "SELECT sku FROM product_productvariant ORDER BY sort_order ASC, sku ASC"
                    ).fetchall()
                ]

                # Warm up schema and DB connection.
                client.post(
                    "/graphql/",
                    json={"query": PRODUCTS_CONTROL_QUERY, "variables": {"channel": "default-channel", "first": 5}},
                ).raise_for_status()

                growth = {
                    "productsNested": {
                        str(n): _trace_graphql(
                            client,
                            observer,
                            pg.container_name,
                            PRODUCTS_NESTED_QUERY,
                            {"channel": "default-channel", "first": n},
                        )
                        for n in (5, 20, 50)
                    },
                    "productsFlatControl": {
                        str(n): _trace_graphql(
                            client,
                            observer,
                            pg.container_name,
                            PRODUCTS_CONTROL_QUERY,
                            {"channel": "default-channel", "first": n},
                        )
                        for n in (5, 20, 50)
                    },
                    "productVariants": {
                        str(n): _trace_graphql(
                            client,
                            observer,
                            pg.container_name,
                            VARIANTS_QUERY,
                            {"channel": "default-channel", "first": n},
                        )
                        for n in (5, 20, 50)
                    },
                }

                cursors = {
                    "productsNested": _audit_cursor_continuity(
                        client,
                        PRODUCTS_NESTED_QUERY,
                        "products",
                        25,
                        len(expected_slugs),
                        expected_slugs,
                        "slug",
                    ),
                    "productVariants": _audit_cursor_continuity(
                        client,
                        VARIANTS_QUERY,
                        "productVariants",
                        50,
                        len(expected_skus),
                        expected_skus,
                        "sku",
                    ),
                }

                result = {
                    "target": "saleor/saleor 3.23.56",
                    "commit": "db84d73a152c7e6f6a38af9ca80217ed0d3b63a4",
                    "pgVersion": pg_version,
                    "port": pg.port,
                    "healthStatus": health.status_code,
                    "sqlCounts": {
                        "products": len(expected_slugs),
                        "variants": len(expected_skus),
                    },
                    "queryGrowth": growth,
                    "cursorContinuity": cursors,
                }

        (HERE / "observations.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 0
    finally:
        subprocess.run(["docker", "rm", "-f", "dbcheck-saleor-app"], capture_output=True, check=False)
        drop_managed_db(pg, NAME)


if __name__ == "__main__":
    raise SystemExit(main())
