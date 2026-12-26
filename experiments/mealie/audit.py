"""Independent HTTP and PostgreSQL log audit for Mealie v3.33.0.

Measures actual API responses, returned sizes, statement counts (via PostgreSQL
server logs, independent of dbcheck/pg_stat_statements), temporary file writes,
auto_explain node attribution, and page-number pagination correctness against SQL.
"""

from __future__ import annotations

import json
import re
import subprocess
import uuid
from pathlib import Path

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
from prepare import APP, HERE, PROBES

CLONE = "dbcheck_tmp_mealie_audit"
CFG = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf-8"))
HEADERS = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf-8"))["flows"][0]["steps"][0]["headers"]


def _with_param(path: str, param: str, value: int) -> str:
    sep = "&" if "?" in path else "?"
    return f"{path}{sep}{param}={value}"


def _ensure_scale_template(pg_cfg, rebuild: bool = False) -> int | None:
    with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
        row = conn.execute(
            "SELECT datistemplate FROM pg_database WHERE datname = 'dbcheck_tpl_scale'"
        ).fetchone()
    if not rebuild and row is not None and row[0]:
        return None
    if conn_missing_empty(pg_cfg):
        drop_managed_db(pg_cfg, "dbcheck_tpl_empty")
        create_managed_db(pg_cfg, "dbcheck_tpl_empty", role="tpl_empty")
        apply_migrations(
            pg_cfg,
            "dbcheck_tpl_empty",
            APP,
            sql_dir=CFG.migrations.sql_dir,
            command=CFG.migrations.command,
            timeout_ms=CFG.migrations.timeout_ms,
        )
        freeze_template(pg_cfg, "dbcheck_tpl_empty")

    drop_managed_db(pg_cfg, "dbcheck_tpl_scale")
    create_managed_db(pg_cfg, "dbcheck_tpl_scale", role="tpl_scale", template="dbcheck_tpl_empty")
    total_rows = run_custom_seed(
        pg_cfg,
        "dbcheck_tpl_scale",
        APP,
        CFG.seed.custom_seed_command,
        "scale",
        CFG.seed.scale_rows_per_root_table,
        CFG.seed.prng_seed,
        timeout_ms=180_000,
    )
    freeze_template(pg_cfg, "dbcheck_tpl_scale")
    return total_rows


def conn_missing_empty(pg_cfg) -> bool:
    with psycopg.connect(build_dsn(pg_cfg, "postgres"), autocommit=True) as conn:
        row = conn.execute(
            "SELECT datistemplate FROM pg_database WHERE datname = 'dbcheck_tpl_empty'"
        ).fetchone()
    return row is None or not row[0]


def _trace_request(client: httpx.Client, observer, pg_container: str, url: str) -> dict:
    from collections import Counter
    from datetime import datetime, timedelta, timezone

    token = uuid.uuid4().hex
    since = (datetime.now(timezone.utc) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def marker(suffix: str) -> None:
        observer.execute(f"DO $$ BEGIN RAISE LOG '{token}{suffix}'; END $$")

    marker("start")
    resp = client.get(url)
    marker("end")
    resp.raise_for_status()
    data = resp.json()

    raw = subprocess.run(
        ["docker", "logs", "--since", since, pg_container],
        check=True,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    combined = f"{raw.stdout}\n{raw.stderr}"
    if f"{token}start" not in combined or f"{token}end" not in combined:
        raise RuntimeError(f"Log markers missing for {url}")
    segment = combined.split(f"{token}start")[-1].split(f"{token}end")[0]

    # Count executed/simple statements (exclude COMMIT/BEGIN/ROLLBACK/SHOW/SET boilerplate separately).
    all_stmts = re.findall(
        r"LOG:\s+(?:execute [^:]+|statement):\s*((?:SELECT|UPDATE|INSERT|DELETE|WITH|SET)\b[^\n]*)",
        segment,
        re.I,
    )
    all_sql = [m.split(None, 1)[0].upper() for m in all_stmts]
    dml_sql = [s for s in all_sql if s != "SET"]
    dml_previews = [
        re.sub(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+", "<JWT>", re.sub(r"\s+", " ", m).strip())[:140]
        for m, verb in zip(all_stmts, all_sql)
        if verb != "SET"
    ]
    top_patterns = [
        {"count": c, "query": q}
        for q, c in Counter(dml_previews).most_common(12)
    ]
    set_count = sum(1 for s in all_sql if s == "SET")
    temp_files = [int(n) for n in re.findall(r"temporary file:.*?size (\d+)", segment)]

    temp_nodes = []
    seq_scans = []
    for match in re.finditer(r"plan:\s*", segment):
        plan = json.JSONDecoder().raw_decode(segment, match.end())[0]
        qtext = re.sub(r"\s+", " ", str(plan.get("Query Text", ""))).strip()[:160]
        pending = [plan["Plan"]]
        while pending:
            node = pending.pop()
            children = node.get("Plans", [])
            writes = node.get("Temp Written Blocks", 0)
            child_writes = sum(c.get("Temp Written Blocks", 0) for c in children)
            own_writes = writes - child_writes
            if own_writes > 0:
                temp_nodes.append({
                    "node": node["Node Type"],
                    "relation": node.get("Relation Name"),
                    "ownTempWrittenBlocks": own_writes,
                    "query": qtext,
                })
            if node["Node Type"] == "Seq Scan" and (
                node.get("Actual Rows", 0) + node.get("Rows Removed by Filter", 0) >= 1000
            ):
                seq_scans.append({
                    "relation": node.get("Relation Name"),
                    "actualRows": node.get("Actual Rows", 0),
                    "rowsRemoved": node.get("Rows Removed by Filter", 0),
                    "sharedBlocks": node.get("Shared Hit Blocks", 0) + node.get("Shared Read Blocks", 0),
                    "query": qtext,
                })
            pending.extend(children)

    items = data.get("items", [])
    summary = {
        "status": resp.status_code,
        "returned": len(items),
        "total": data.get("total"),
        "statementCount": len(dml_sql),
        "verbCounts": dict(Counter(dml_sql)),
        "setCount": set_count,
        "topPatterns": top_patterns,
        "tempFileBytes": temp_files,
        "tempNodes": temp_nodes[:10],
        "seqScanCount": len(seq_scans),
        "seqScans": seq_scans[:12],
    }
    if items and "tags" in items[0]:
        summary["sampleTagCount"] = len(items[0].get("tags") or [])
    if items and "recipe" in items[0] and "tags" in (items[0].get("recipe") or {}):
        summary["sampleTagCount"] = len(items[0]["recipe"].get("tags") or [])
    return summary


def _audit_pagination(client: httpx.Client, db, path: str, expected_ids: list[str]) -> list[dict]:
    results = []
    for page_size in (10, 50):
        ids: list[str] = []
        totals: set[int] = set()
        pages_needed = 200 // page_size
        for page in range(1, pages_needed + 1):
            url = _with_param(_with_param(path, "perPage", page_size), "page", page)
            data = client.get(url).raise_for_status().json()
            totals.add(data["total"])
            ids.extend(item["id"] for item in data["items"])
        results.append({
            "pageSize": page_size,
            "returned": len(ids),
            "distinct": len(set(ids)),
            "exactOrder": ids == expected_ids[:200],
            "correctTotals": totals == {len(expected_ids)},
        })
    beyond_page = (len(expected_ids) // 50) + 5
    beyond = client.get(_with_param(_with_param(path, "perPage", 50), "page", beyond_page)).raise_for_status().json()
    return [
        {
            "pages": results,
            "expectedTotal": len(expected_ids),
            "beyondPageEmpty": beyond["items"] == [] and beyond["total"] == len(expected_ids),
        }
    ]


def main() -> None:
    import sys

    rebuild = "--rebuild-template" in sys.argv[1:]
    pg_cfg, pg_version = ensure_postgres(CFG.postgres)
    seeded_rows = _ensure_scale_template(pg_cfg, rebuild=rebuild)
    drop_managed_db(pg_cfg, CLONE)
    create_managed_db(pg_cfg, CLONE, template="dbcheck_tpl_scale")
    try:
        with psycopg.connect(build_dsn(pg_cfg), autocommit=True) as observer:
            for setting in (
                "log_statement='all'",
                "log_temp_files=0",
                "log_parameter_max_length=0",
                "auto_explain.log_min_duration='0ms'",
            ):
                observer.execute(f"ALTER DATABASE {CLONE} SET {setting}")

            with (
                start_app(CFG.app, pg_cfg, CLONE, APP) as server,
                psycopg.connect(build_dsn(pg_cfg, CLONE), autocommit=True) as db,
                httpx.Client(base_url=server.base_url, headers=HEADERS, timeout=30.0, trust_env=False) as client,
            ):
                about = client.get("/api/app/about").raise_for_status().json()
                probes_out = {}
                for name, path, limit_param in PROBES:
                    # Warm up once so auth/metadata caches match steady-state measurements.
                    client.get(_with_param(path, limit_param, 5)).raise_for_status()
                    by_size = {}
                    for size in (5, 50):
                        tr = _trace_request(
                            client, observer, pg_cfg.container_name, _with_param(path, limit_param, size)
                        )
                        tr["requested"] = size
                        tr["matchesRequestedSize"] = tr["returned"] == size
                        by_size[str(size)] = tr
                    probes_out[name] = {
                        "path": path,
                        "limitParam": limit_param,
                        "sizes": by_size,
                    }

                # Independent recipe detail smoke check (includes ingredients, instructions, tags, categories, tools).
                client.get("/api/recipes/recipe-0").raise_for_status()
                detail = _trace_request(client, observer, pg_cfg.container_name, "/api/recipes/recipe-0")
                detail_data = client.get("/api/recipes/recipe-0").raise_for_status().json()
                detail["ingredientCount"] = len(detail_data.get("recipeIngredient") or [])
                detail["tagCount"] = len(detail_data.get("tags") or [])
                detail["categoryCount"] = len(detail_data.get("recipeCategory") or [])
                detail["toolCount"] = len(detail_data.get("tools") or [])

                # Check page-number pagination with tied created_at timestamps and with name asc sort.
                expected_default = [
                    str(r[0]) for r in db.execute("SELECT id FROM recipes ORDER BY created_at DESC, id ASC")
                ]
                expected_name = [
                    str(r[0]) for r in db.execute("SELECT id FROM recipes ORDER BY name ASC, id ASC")
                ]
                pagination = {
                    "defaultCreatedAtDesc": _audit_pagination(client, db, "/api/recipes", expected_default),
                    "nameAsc": _audit_pagination(
                        client, db, "/api/recipes?orderBy=name&orderDirection=asc", expected_name
                    ),
                }

                counts = {
                    tbl: db.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                    for tbl in (
                        "recipes", "tags", "recipes_to_tags", "categories", "recipes_to_categories",
                        "tools", "recipes_to_tools", "ingredient_foods", "ingredient_units",
                        "recipes_ingredients", "recipe_instructions", "users", "long_live_tokens",
                    )
                }
                indexes = {
                    tbl: [r[0] for r in db.execute("SELECT indexdef FROM pg_indexes WHERE tablename = %s", (tbl,))]
                    for tbl in ("recipes", "recipes_to_tags", "recipes_ingredients", "ingredient_foods", "tags")
                }

                result = {
                    "pgVersion": pg_version,
                    "workMem": db.execute("SHOW work_mem").fetchone()[0],
                    "appAbout": about,
                    "templateBuiltByAudit": seeded_rows is not None,
                    "seededRows": seeded_rows,
                    "counts": counts,
                    "probes": probes_out,
                    "recipeDetail": detail,
                    "pagination": pagination,
                    "indexes": indexes,
                }
                out_dir = HERE / ".dbcheck"
                out_dir.mkdir(parents=True, exist_ok=True)
                out_path = out_dir / "audit.json"
                out_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
                print(json.dumps(result, indent=2))
    finally:
        drop_managed_db(pg_cfg, CLONE)


if __name__ == "__main__":
    main()
