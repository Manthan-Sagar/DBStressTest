"""Independent SQL vs HTTP smoke audit for Paperless-ngx v3.6.3 multi-tag filtering."""
import json
import os
from pathlib import Path
import re
import subprocess
import uuid

import httpx
import psycopg
from dbcheck.config.schema import DbcheckConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.runtime.docker_pg import build_dsn, ensure_postgres
from dbcheck.runtime.template_db import apply_migrations, create_managed_db, drop_managed_db
from prepare import APP, HERE

AUDIT_DB = "dbcheck_tmp_paperless_audit"


def _sql_expected(db: psycopg.Connection, user_id: int, tag_ids: dict[str, int], kind: str) -> list[int]:
    base_vis = """
        d.deleted_at IS NULL
        AND d.root_document_id IS NULL
        AND (
            d.owner_id = %(uid)s
            OR d.owner_id IS NULL
            OR d.id IN (
                SELECT CAST(uop.object_pk AS integer)
                FROM guardian_userobjectpermission uop
                JOIN django_content_type ct ON ct.id = uop.content_type_id
                JOIN auth_permission p ON p.id = uop.permission_id
                WHERE ct.app_label = 'documents' AND ct.model = 'document'
                  AND uop.user_id = %(uid)s AND p.codename = 'view_document'
            )
        )
    """
    params: dict[str, object] = {"uid": user_id}
    if kind == "all":
        extra = ""
    elif kind == "tags_all_2":
        extra = """
            AND EXISTS (SELECT 1 FROM documents_document_tags dt WHERE dt.document_id = d.id AND dt.tag_id = %(t1)s)
            AND EXISTS (SELECT 1 FROM documents_document_tags dt WHERE dt.document_id = d.id AND dt.tag_id = %(t2)s)
        """
        params.update(t1=tag_ids["alpha"], t2=tag_ids["beta"])
    elif kind == "tags_all_3":
        extra = """
            AND EXISTS (SELECT 1 FROM documents_document_tags dt WHERE dt.document_id = d.id AND dt.tag_id = %(t1)s)
            AND EXISTS (SELECT 1 FROM documents_document_tags dt WHERE dt.document_id = d.id AND dt.tag_id = %(t2)s)
            AND EXISTS (SELECT 1 FROM documents_document_tags dt WHERE dt.document_id = d.id AND dt.tag_id = %(t3)s)
        """
        params.update(t1=tag_ids["alpha"], t2=tag_ids["beta"], t3=tag_ids["gamma"])
    elif kind == "tags_in":
        extra = """
            AND EXISTS (
                SELECT 1 FROM documents_document_tags dt
                WHERE dt.document_id = d.id AND dt.tag_id = ANY(%(ts)s)
            )
        """
        params.update(ts=[tag_ids["alpha"], tag_ids["beta"], tag_ids["gamma"]])
    elif kind == "tags_none":
        extra = """
            AND NOT EXISTS (
                SELECT 1 FROM documents_document_tags dt
                WHERE dt.document_id = d.id AND dt.tag_id = ANY(%(ts)s)
            )
        """
        params.update(ts=[tag_ids["alpha"], tag_ids["beta"]])
    elif kind == "inbox_true":
        extra = """
            AND EXISTS (
                SELECT 1 FROM documents_document_tags dt
                JOIN documents_tag t ON t.id = dt.tag_id
                WHERE dt.document_id = d.id AND t.is_inbox_tag = TRUE
            )
        """
    elif kind == "tag_name_grp":
        extra = """
            AND EXISTS (
                SELECT 1 FROM documents_document_tags dt
                JOIN documents_tag t ON t.id = dt.tag_id
                WHERE dt.document_id = d.id AND t.name ILIKE %(pat)s
            )
        """
        params.update(pat="%grp-%")
    elif kind == "is_tagged_true":
        extra = "AND EXISTS (SELECT 1 FROM documents_document_tags dt WHERE dt.document_id = d.id)"
    elif kind == "is_tagged_false":
        extra = "AND NOT EXISTS (SELECT 1 FROM documents_document_tags dt WHERE dt.document_id = d.id)"
    else:
        raise ValueError(kind)

    sql = f"SELECT d.id FROM documents_document d WHERE {base_vis} {extra} ORDER BY d.created DESC, d.id DESC"
    return [row[0] for row in db.execute(sql, params).fetchall()]


def _trace_statements(client: httpx.Client, observer: psycopg.Connection, pg_name: str, path: str) -> tuple[dict, list[str]]:
    token = uuid.uuid4().hex
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}start'; END $$")
    resp = client.get(path)
    resp.raise_for_status()
    data = resp.json()
    observer.execute(f"DO $$ BEGIN RAISE LOG '{token}end'; END $$")
    raw = subprocess.run(
        ["docker", "logs", "--tail", "1500", pg_name],
        check=True,
        capture_output=True,
        encoding="utf8",
        errors="replace",
    )
    segment = raw.stderr.split(token + "start")[-1].split(token + "end")[0]
    stmts = re.findall(
        r"LOG:  (?:execute [^:]+|statement):\s*(SELECT|UPDATE|INSERT|DELETE|WITH)\b",
        segment,
        re.I,
    )
    return data, stmts


def _run_seed(pg_cfg, dbname: str, cmd: str, scale_rows: int) -> None:
    dsn = build_dsn(pg_cfg, dbname)
    env = os.environ.copy()
    env.update(
        DATABASE_URL=dsn,
        POSTGRES_URL=dsn,
        PGHOST=pg_cfg.host,
        PGPORT=str(pg_cfg.port),
        PGDATABASE=dbname,
        PGUSER=pg_cfg.user,
        PGPASSWORD=pg_cfg.password,
        DBCHECK_TEMPLATE="scale",
        DBCHECK_SCALE_ROWS=str(scale_rows),
    )
    subprocess.run(cmd, shell=True, cwd=str(APP), env=env, check=True)


def main() -> None:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf8"))
    flows_data = json.loads((APP / "dbcheck.flows.json").read_text(encoding="utf8"))
    headers = flows_data["flows"][0]["steps"][0]["headers"]
    pg_cfg, pg_version = ensure_postgres(cfg.postgres)

    drop_managed_db(pg_cfg, AUDIT_DB)
    create_managed_db(pg_cfg, AUDIT_DB, role="tmp")
    try:
        apply_migrations(
            pg_cfg,
            AUDIT_DB,
            APP,
            command=cfg.migrations.command,
            timeout_ms=cfg.migrations.timeout_ms,
        )
        _run_seed(pg_cfg, AUDIT_DB, cfg.seed.custom_seed_command, 2000)

        with psycopg.connect(build_dsn(pg_cfg), autocommit=True) as observer:
            observer.execute(f"ALTER DATABASE {AUDIT_DB} SET log_statement='all'")
            observer.execute(f"ALTER DATABASE {AUDIT_DB} SET log_temp_files=0")
            with (
                start_app(cfg.app, pg_cfg, AUDIT_DB, APP) as server,
                psycopg.connect(build_dsn(pg_cfg, AUDIT_DB), autocommit=True) as db,
                httpx.Client(
                    base_url=server.base_url,
                    headers=headers,
                    timeout=30.0,
                    trust_env=False,
                ) as client,
            ):
                health = httpx.get(
                    server.base_url + cfg.app.health_path,
                    timeout=30.0,
                    trust_env=False,
                )
                user_id = db.execute("SELECT id FROM auth_user WHERE username='reader0'").fetchone()[0]
                tag_ids = dict(db.execute("SELECT name, id FROM documents_tag ORDER BY id").fetchall())

                cases = [
                    ("all", "/api/documents/"),
                    ("tags_all_2", f"/api/documents/?tags__id__all={tag_ids['alpha']},{tag_ids['beta']}"),
                    ("tags_all_3", f"/api/documents/?tags__id__all={tag_ids['alpha']},{tag_ids['beta']},{tag_ids['gamma']}"),
                    ("tags_in", f"/api/documents/?tags__id__in={tag_ids['alpha']},{tag_ids['beta']},{tag_ids['gamma']}"),
                    ("tags_none", f"/api/documents/?tags__id__none={tag_ids['alpha']},{tag_ids['beta']}"),
                    ("inbox_true", "/api/documents/?is_in_inbox=true"),
                    ("tag_name_grp", "/api/documents/?tags__name__icontains=grp-"),
                    ("is_tagged_true", "/api/documents/?is_tagged=true"),
                    ("is_tagged_false", "/api/documents/?is_tagged=false"),
                ]

                results: dict[str, object] = {
                    "pgVersion": pg_version,
                    "healthStatus": health.status_code,
                    "tagIds": tag_ids,
                    "totalDocumentsInDb": db.execute("SELECT COUNT(*) FROM documents_document").fetchone()[0],
                    "totalTagLinksInDb": db.execute("SELECT COUNT(*) FROM documents_document_tags").fetchone()[0],
                    "cases": {},
                }

                for name, base_path in cases:
                    sep = "&" if "?" in base_path else "?"
                    expected = _sql_expected(db, user_id, tag_ids, name)
                    # Warm once, then capture SQL counts at page_size=5 and page_size=50.
                    client.get(f"{base_path}{sep}page=1&page_size=5").raise_for_status()
                    d5, s5 = _trace_statements(client, observer, pg_cfg.container_name, f"{base_path}{sep}page=1&page_size=5")
                    d50, s50 = _trace_statements(client, observer, pg_cfg.container_name, f"{base_path}{sep}page=1&page_size=50")

                    # Sweep first 4 pages of 25 (or all pages if fewer) using 1-indexed page numbers.
                    collected: list[int] = []
                    counts_seen: set[int] = set()
                    page_size = 25
                    max_pages = min(4, max(1, (len(expected) + page_size - 1) // page_size))
                    for page in range(1, max_pages + 1):
                        resp = client.get(f"{base_path}{sep}page={page}&page_size={page_size}")
                        resp.raise_for_status()
                        payload = resp.json()
                        counts_seen.add(payload["count"])
                        collected.extend(item["id"] for item in payload["results"])

                    expected_slice = expected[: len(collected)]
                    results["cases"][name] = {
                        "path": base_path,
                        "expectedTotal": len(expected),
                        "apiCountsSeen": sorted(counts_seen),
                        "countMatches": counts_seen == {len(expected)},
                        "pagesChecked": max_pages,
                        "returned": len(collected),
                        "distinctReturned": len(set(collected)),
                        "duplicateCountInSlice": len(collected) - len(set(collected)),
                        "exactOrderMatch": collected == expected_slice,
                        "sqlCountPageSize5": len(s5),
                        "sqlCountPageSize50": len(s50),
                        "sampleDuplicateIds": sorted({x for x in collected if collected.count(x) > 1})[:5],
                    }

                # Check past-end page returns 404 (DRF PageNumberPagination).
                beyond = client.get("/api/documents/?page=9999&page_size=25")
                results["beyondPageStatus"] = beyond.status_code

                # Check unauthenticated access is rejected using a fresh request without client auth headers.
                unauth = httpx.get(
                    server.base_url + "/api/documents/",
                    timeout=30.0,
                    trust_env=False,
                )
                results["unauthStatus"] = unauth.status_code

                out_dir = HERE / ".dbcheck"
                out_dir.mkdir(exist_ok=True)
                (out_dir / "audit.json").write_text(json.dumps(results, indent=2), encoding="utf8")
                (HERE / "observations.json").write_text(json.dumps(results, indent=2), encoding="utf8")
                print(json.dumps(results, indent=2))
    finally:
        drop_managed_db(pg_cfg, AUDIT_DB)


if __name__ == "__main__":
    main()
