"""Independent SQL/HTTP audit for Gitea v28.5.0 (run only after engine freeze)."""
from __future__ import annotations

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
APP = HERE.parents[2] / "dbcheck-gitea"
NAME = "dbcheck_tmp_gitea_audit"
TPL_EMPTY = "dbcheck_tpl_empty"
TPL_SCALE = "dbcheck_tpl_scale"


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
                return int(db.execute("SELECT COUNT(*) FROM issue").fetchone()[0])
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
            return int(db.execute("SELECT COUNT(*) FROM issue").fetchone()[0])
    finally:
        freeze_template(pg_cfg, TPL_SCALE)


def trace_get(client: httpx.Client, observer: psycopg.Connection, container: str, path: str) -> dict:
    token = uuid.uuid4().hex
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}start'; END $$")
    resp = client.get(path)
    resp.raise_for_status()
    data = resp.json()
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}end'; END $$")

    raw = subprocess.run(
        ["docker", "logs", "--tail", "4000", container],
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
    plans = []
    decoder = json.JSONDecoder()
    for match in re.finditer(r"plan:\s*", segment):
        plan = decoder.raw_decode(segment, match.end())[0]
        qtext = plan.get("Query Text", "")
        if "issue" not in qtext and "label" not in qtext:
            continue
        nodes = []
        stack = [plan["Plan"]]
        while stack:
            node = stack.pop()
            if node.get("Relation Name") or node.get("Node Type") in ("Sort", "Limit"):
                nodes.append(
                    {
                        "nodeType": node.get("Node Type"),
                        "relation": node.get("Relation Name"),
                        "indexName": node.get("Index Name"),
                        "actualRows": node.get("Actual Rows"),
                        "rowsRemovedByFilter": node.get("Rows Removed by Filter", 0),
                        "sharedHitBlocks": node.get("Shared Hit Blocks", 0),
                        "sharedReadBlocks": node.get("Shared Read Blocks", 0),
                        "tempWrittenBlocks": node.get("Temp Written Blocks", 0),
                        "actualTotalTimeMs": node.get("Actual Total Time"),
                    }
                )
            stack.extend(node.get("Plans", []))
        plans.append({"query": re.sub(r"\s+", " ", qtext).strip()[:200], "nodes": nodes})
    return {
        "status": resp.status_code,
        "returned": len(data) if isinstance(data, list) else -1,
        "totalHeader": resp.headers.get("X-Total-Count"),
        "statementCount": len(sql_verbs),
        "statements": sql_verbs,
        "tempFileBytes": temp_files,
        "plans": plans,
    }


def walk_pages(
    client: httpx.Client,
    path: str,
    limit: int,
    expected_ids: list[int],
    max_pages: int | None = None,
) -> dict:
    seen: list[int] = []
    page_sizes: list[int] = []
    total_headers: list[str | None] = []
    page = 1
    while True:
        sep = "&" if "?" in path else "?"
        resp = client.get(f"{path}{sep}page={page}&limit={limit}")
        resp.raise_for_status()
        items = resp.json()
        assert isinstance(items, list), f"Expected list, got {type(items).__name__}"
        total_headers.append(resp.headers.get("X-Total-Count"))
        page_sizes.append(len(items))
        if not items:
            break
        seen.extend(int(item["id"]) for item in items)
        if max_pages is not None and page >= max_pages:
            break
        if len(items) < limit:
            break
        page += 1
        if page > 500:
            raise RuntimeError("Exceeded pagination safety bound")
    target = expected_ids[: len(seen)] if max_pages is not None else expected_ids
    return {
        "limit": limit,
        "pagesFetched": len([s for s in page_sizes if s > 0]),
        "pageSizes": page_sizes,
        "totalHeaders": sorted({t for t in total_headers if t is not None}),
        "expectedCount": len(target),
        "walkedCount": len(seen),
        "distinctCount": len(set(seen)),
        "exactOrderAndSetMatch": seen == target,
        "exactSetMatch": set(seen) == set(target),
        "duplicateCount": len(seen) - len(set(seen)),
        "missingFromHttp": sorted(set(target) - set(seen))[:10],
        "extraInHttp": sorted(set(seen) - set(target))[:10],
    }


def main() -> int:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf-8"))
    flows = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf-8"))
    headers = flows["flows"][0]["steps"][0]["headers"]

    pg, pg_version = ensure_postgres(cfg.postgres)
    ensure_scale_template(pg, cfg)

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
            ) as db, httpx.Client(
                base_url=server.base_url, headers=headers, timeout=30, trust_env=False
            ) as client:
                health = httpx.get(server.base_url + "/api/healthz", timeout=5, trust_env=False)
                health.raise_for_status()
                unauth_status = httpx.get(
                    server.base_url + "/api/v1/repos/bench/tracker/issues",
                    timeout=5,
                    trust_env=False,
                ).status_code

                repo_id = int(
                    db.execute("SELECT id FROM repository WHERE lower_name = 'tracker'").fetchone()[0]
                )
                counts = {
                    t: int(db.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0])
                    for t in ("user", "repository", "label", "issue", "issue_label")
                }
                counts["primaryIssues"] = int(
                    db.execute("SELECT COUNT(*) FROM issue WHERE repo_id = %s", (repo_id,)).fetchone()[0]
                )
                counts["primaryDistinctCreatedUnix"] = int(
                    db.execute(
                        "SELECT COUNT(DISTINCT created_unix) FROM issue WHERE repo_id = %s", (repo_id,)
                    ).fetchone()[0]
                )

                expected_all = [
                    int(r[0])
                    for r in db.execute(
                        """
                        SELECT id FROM issue
                        WHERE repo_id = %s AND is_pull = false
                        ORDER BY created_unix DESC, id DESC
                        """,
                        (repo_id,),
                    ).fetchall()
                ]
                expected_labels = [
                    int(r[0])
                    for r in db.execute(
                        """
                        SELECT i.id FROM issue i
                        WHERE i.repo_id = %s AND i.is_pull = false AND i.is_closed = false
                          AND (
                            SELECT COUNT(*) FROM issue_label il
                            JOIN label l ON l.id = il.label_id
                            WHERE il.issue_id = i.id AND l.repo_id = %s AND l.name IN ('bug', 'backend')
                          ) = 2
                        ORDER BY i.created_unix DESC, i.id DESC
                        """,
                        (repo_id, repo_id),
                    ).fetchall()
                ]

                indexes = [
                    r[0]
                    for r in db.execute(
                        """
                        SELECT indexdef FROM pg_indexes
                        WHERE schemaname = 'public' AND tablename IN ('issue', 'issue_label', 'label')
                        ORDER BY tablename, indexname
                        """
                    ).fetchall()
                ]

                # Warm connection pool.
                client.get("/api/v1/repos/bench/tracker/issues?state=all&type=issues&limit=5").raise_for_status()

                dual_limit = {
                    "issues_all": {
                        str(lim): trace_get(
                            client,
                            observer,
                            pg.container_name,
                            f"/api/v1/repos/bench/tracker/issues?state=all&type=issues&limit={lim}",
                        )
                        for lim in (5, 50)
                    },
                    "issues_bug_backend": {
                        str(lim): trace_get(
                            client,
                            observer,
                            pg.container_name,
                            f"/api/v1/repos/bench/tracker/issues?state=open&type=issues&labels=bug,backend&limit={lim}",
                        )
                        for lim in (5, 50)
                    },
                    "issues_search_bug_50": trace_get(
                        client,
                        observer,
                        pg.container_name,
                        "/api/v1/repos/issues/search?state=all&type=issues&labels=bug&limit=50",
                    ),
                }

                # Confirm response label membership on one page for multi-label filter.
                sample_resp = client.get(
                    "/api/v1/repos/bench/tracker/issues?state=open&type=issues&labels=bug,backend&page=1&limit=20"
                ).raise_for_status()
                sample_items = sample_resp.json()
                labels_ok = all(
                    {"bug", "backend"}.issubset({lbl["name"] for lbl in item.get("labels", [])})
                    for item in sample_items
                )

                walks = {
                    "all_full_limit50": walk_pages(
                        client, "/api/v1/repos/bench/tracker/issues?state=all&type=issues", 50, expected_all
                    ),
                    "labels_full_limit50": walk_pages(
                        client,
                        "/api/v1/repos/bench/tracker/issues?state=open&type=issues&labels=bug,backend",
                        50,
                        expected_labels,
                    ),
                    "all_tied_pages_1_to_6_limit10": walk_pages(
                        client,
                        "/api/v1/repos/bench/tracker/issues?state=all&type=issues",
                        10,
                        expected_all,
                        max_pages=6,
                    ),
                    "labels_tied_pages_1_to_6_limit10": walk_pages(
                        client,
                        "/api/v1/repos/bench/tracker/issues?state=open&type=issues&labels=bug,backend",
                        10,
                        expected_labels,
                        max_pages=6,
                    ),
                }

                result = {
                    "target": "go-gitea/gitea v28.5.0",
                    "commit": "e8593fc0200c32cf9a6511de73fe87d93f8fceb2",
                    "pgVersion": pg_version,
                    "port": pg.port,
                    "health": health.json(),
                    "unauthStatus": unauth_status,
                    "counts": counts,
                    "indexes": indexes,
                    "multiLabelMembershipOk": labels_ok,
                    "dualLimit": dual_limit,
                    "walks": walks,
                }

        (HERE / "observations.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 0
    finally:
        drop_managed_db(pg, NAME)


if __name__ == "__main__":
    raise SystemExit(main())
