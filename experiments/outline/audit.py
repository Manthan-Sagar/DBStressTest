"""Independent SQL/HTTP audit for Outline v1.14.1 nested archive and restore.

Run AFTER engine freeze (not during fixture preparation).
"""
import json
from pathlib import Path
import subprocess
import sys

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
APP = HERE.parents[2] / "dbcheck-outline"
NAME = "dbcheck_tmp_outline_audit"
TPL_EMPTY = "dbcheck_tpl_empty"
TPL_SCALE = "dbcheck_tpl_scale"

sys.path.insert(0, str(HERE))
import target  # noqa: E402


def _flatten_structure_ids(nodes: list[dict]) -> list[str]:
    out: list[str] = []
    for node in nodes:
        out.append(node["id"])
        out.extend(_flatten_structure_ids(node.get("children", [])))
    return out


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
                return int(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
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
            return int(db.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
    finally:
        freeze_template(pg_cfg, TPL_SCALE)


def _snapshot_tree(
    client: httpx.Client,
    db: psycopg.Connection,
    node_ids: list[str],
) -> dict:
    db_rows = db.execute(
        'SELECT id::text, "parentDocumentId"::text, "archivedAt" IS NOT NULL '
        "FROM documents WHERE id = ANY(%s::uuid[]) ORDER BY id",
        (node_ids,),
    ).fetchall()
    archived_in_sql = sorted(r[0] for r in db_rows if r[2])
    active_in_sql = sorted(r[0] for r in db_rows if not r[2])

    struct_row = db.execute(
        'SELECT "documentStructure" FROM collections WHERE id = %s',
        (target.TREE_COLLECTION_ID,),
    ).fetchone()
    struct_ids = set(_flatten_structure_ids(struct_row[0] or []))
    in_structure = sorted(i for i in node_ids if i in struct_ids)

    coll_resp = client.post("/api/collections.documents", json={"id": target.TREE_COLLECTION_ID})
    coll_resp.raise_for_status()
    api_tree_ids = set(_flatten_structure_ids(coll_resp.json().get("data", [])))
    in_api_tree = sorted(i for i in node_ids if i in api_tree_ids)

    archived_resp = client.post("/api/documents.archived", json={"limit": 100, "offset": 0})
    archived_resp.raise_for_status()
    api_archived_ids = {d["id"] for d in archived_resp.json().get("data", [])}
    in_api_archived = sorted(i for i in node_ids if i in api_archived_ids)

    list_resp = client.post(
        "/api/documents.list",
        json={"collectionId": target.TREE_COLLECTION_ID, "limit": 100, "offset": 0},
    )
    list_resp.raise_for_status()
    api_active_ids = {d["id"] for d in list_resp.json().get("data", [])}
    in_api_list = sorted(i for i in node_ids if i in api_active_ids)

    return {
        "sqlActiveCount": len(active_in_sql),
        "sqlArchivedCount": len(archived_in_sql),
        "sqlStructureCount": len(in_structure),
        "apiCollectionTreeCount": len(in_api_tree),
        "apiDocumentsListCount": len(in_api_list),
        "apiDocumentsArchivedCount": len(in_api_archived),
        "sqlActiveIds": active_in_sql,
        "sqlArchivedIds": archived_in_sql,
        "missingFromApiTree": sorted(set(active_in_sql) - set(in_api_tree)),
        "unexpectedInApiTree": sorted(set(in_api_tree) - set(active_in_sql)),
        "missingFromApiList": sorted(set(active_in_sql) - set(in_api_list)),
        "unexpectedInApiList": sorted(set(in_api_list) - set(active_in_sql)),
        "missingFromApiArchived": sorted(set(archived_in_sql) - set(in_api_archived)),
        "unexpectedInApiArchived": sorted(set(in_api_archived) - set(archived_in_sql)),
    }


def main() -> int:
    cfg = DbcheckConfig.model_validate_json((APP / "dbcheck.config.json").read_text(encoding="utf-8"))
    local = json.loads((APP / "dbcheck.local.json").read_text(encoding="utf-8"))
    headers = {"Authorization": f"Bearer {local['apiKey']}"}

    pg, pg_version = ensure_postgres(cfg.postgres)
    ensure_scale_template(pg, cfg)

    tree_a_ids = [n["id"] for n in target.TREE_A_NODES]
    tree_b_ids = [n["id"] for n in target.TREE_B_NODES]
    tree_a_child1 = target.TREE_A_NODES[1]["id"]

    drop_managed_db(pg, NAME)
    create_managed_db(pg, NAME, template=TPL_SCALE)
    try:
        with start_app(cfg.app, pg, NAME, APP) as server, psycopg.connect(
            build_dsn(pg, NAME), autocommit=True
        ) as db, httpx.Client(
            base_url=server.base_url, headers=headers, timeout=30, trust_env=False
        ) as client:
            health = httpx.get(f"{server.base_url}/_health", timeout=15, trust_env=False)
            health.raise_for_status()

            before_a = _snapshot_tree(client, db, tree_a_ids)
            before_b = _snapshot_tree(client, db, tree_b_ids)

            # Archive full nested Tree A via root, verify Tree B control untouched.
            r_arch_root = client.post("/api/documents.archive", json={"id": target.TREE_A_ROOT_ID})
            r_arch_root.raise_for_status()
            after_archive_a = _snapshot_tree(client, db, tree_a_ids)
            after_archive_b = _snapshot_tree(client, db, tree_b_ids)

            # Restore full nested Tree A via root.
            r_rest_root = client.post("/api/documents.restore", json={"id": target.TREE_A_ROOT_ID})
            r_rest_root.raise_for_status()
            after_restore_a = _snapshot_tree(client, db, tree_a_ids)

            # Archive child1 subtree BEFORE archiving root, then archive & restore root.
            r_arch_child = client.post("/api/documents.archive", json={"id": tree_a_child1})
            r_arch_child.raise_for_status()
            after_partial_arch_a = _snapshot_tree(client, db, tree_a_ids)

            r_arch_root2 = client.post("/api/documents.archive", json={"id": target.TREE_A_ROOT_ID})
            r_arch_root2.raise_for_status()
            r_rest_root2 = client.post("/api/documents.restore", json={"id": target.TREE_A_ROOT_ID})
            r_rest_root2.raise_for_status()
            after_prearchived_restore_a = _snapshot_tree(client, db, tree_a_ids)

            result = {
                "target": "outline/outline v1.14.1",
                "commit": "6172afe9824a23a953f1622ab20aaaae26f31b7d",
                "pgVersion": pg_version,
                "port": pg.port,
                "health": health.text.strip(),
                "treeSize": len(tree_a_ids),
                "beforeArchive": {"treeA": before_a, "controlTreeB": before_b},
                "afterArchiveRoot": {"treeA": after_archive_a, "controlTreeB": after_archive_b},
                "afterRestoreRoot": {"treeA": after_restore_a},
                "afterArchiveChild1Subtree": {"treeA": after_partial_arch_a},
                "afterReArchiveAndRestoreRoot": {"treeA": after_prearchived_restore_a},
            }

        (HERE / "observations.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(result, indent=2))
        return 0
    finally:
        subprocess.run(["docker", "rm", "-f", target.APP_CONTAINER], capture_output=True, check=False)
        drop_managed_db(pg, NAME)


if __name__ == "__main__":
    raise SystemExit(main())
