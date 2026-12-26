"""Prepare the local Outline v1.14.1 checkout. Upstream application code is never patched."""
import json
from pathlib import Path
import re
import secrets
import string
import subprocess
import sys

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-outline"
REV = "6172afe9824a23a953f1622ab20aaaae26f31b7d"

sys.path.insert(0, str(HERE))
import target  # noqa: E402


def _random_api_key() -> str:
    alphabet = string.ascii_letters + string.digits
    return "ol_api_" + "".join(secrets.choice(alphabet) for _ in range(38))


def prepare() -> None:
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=APP, text=True).strip() != REV:
        raise RuntimeError(f"Expected Outline v1.14.1 ({REV})")
    config = APP / "dbcheck.config.json"
    flows = APP / "dbcheck.flows.json"
    local_file = APP / "dbcheck.local.json"
    if config.exists() or flows.exists():
        raise RuntimeError("Use the existing configuration")

    api_key = _random_api_key()
    local_file.write_text(
        json.dumps(
            {
                "secretKey": secrets.token_hex(32),
                "utilsSecret": secrets.token_hex(32),
                "apiKey": api_key,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    cmd = f'"{sys.executable}" "{HERE / "target.py"}"'
    settings = {
        "postgres": {"containerName": "dbcheck-outline-pg16", "port": 55445},
        "app": {
            "startCommand": cmd + " serve",
            "startupTimeoutMs": 90000,
            "healthPath": "/_health",
        },
        "migrations": {"command": cmd + " migrate", "timeoutMs": 180000},
        "seed": {"customSeedCommand": cmd + " seed", "scaleRowsPerRootTable": 2000},
    }
    config.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    try:
        subprocess.run([sys.executable, "-m", "dbcheck.cli", "init", "--repo", str(APP)], check=True)
        brief = (APP / "dbcheck.init.md").read_text(encoding="utf-8")
        digest = re.search(r"schemaHash: .(sha256:\w+)", brief)[1]

        headers = {"Authorization": f"Bearer {api_key}"}
        tree_a_ids = [n["id"] for n in target.TREE_A_NODES]
        ids_sql = ", ".join(f"'{i}'::uuid" for i in tree_a_ids)
        full_structure = json.dumps(
            target.build_navigation_structure(target.TREE_A_NODES + target.TREE_B_NODES)
        ).replace("'", "''")
        reset_tree_a_sql = (
            f'UPDATE documents SET "archivedAt" = NULL, "deprecatedReason" = NULL, '
            f'"collectionId" = \'{target.TREE_COLLECTION_ID}\'::uuid '
            f"WHERE id IN ({ids_sql}); "
            f'UPDATE collections SET "documentStructure" = \'{full_structure}\'::jsonb '
            f"WHERE id = '{target.TREE_COLLECTION_ID}'::uuid"
        )
        checks = [
            {
                "id": "documents_list_explain",
                "description": "Explain probe for active published documents list via query pagination.",
                "steps": [
                    {
                        "id": "list",
                        "path": "/api/documents.list?limit=50&offset=0",
                        "method": "POST",
                        "headers": headers,
                        "body": {},
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "documents_list_dual_limit",
                "description": "Dual-limit query-count probe on POST /api/documents.list (uses query param limit).",
                "steps": [
                    {
                        "id": "list",
                        "path": "/api/documents.list",
                        "method": "POST",
                        "headers": headers,
                        "body": {},
                        "attack": {
                            "mode": "dual_limit",
                            "limitParam": "limit",
                            "smallLimit": 5,
                            "largeLimit": 50,
                        },
                    }
                ],
            },
            {
                "id": "documents_archived_explain",
                "description": "Explain probe for archived documents list.",
                "steps": [
                    {
                        "id": "archived",
                        "path": "/api/documents.archived?limit=50&offset=0",
                        "method": "POST",
                        "headers": headers,
                        "body": {},
                        "attack": {"mode": "explain_probe"},
                    }
                ],
            },
            {
                "id": "documents_archive_subtree_burst",
                "description": "Concurrent archive calls on Tree A root must leave all 13 subtree nodes archived.",
                "steps": [
                    {
                        "id": "archive_root",
                        "path": "/api/documents.archive",
                        "method": "POST",
                        "headers": headers,
                        "body": {"id": target.TREE_A_ROOT_ID},
                        "setupSql": reset_tree_a_sql,
                        "expectStatus": [200, 403],
                        "attack": {"mode": "same_key_burst", "concurrency": 20},
                    }
                ],
                "invariants": [
                    {
                        "id": "all_tree_a_descendants_archived",
                        "sql": (
                            f"SELECT COUNT(*) FROM documents "
                            f'WHERE id IN ({ids_sql}) AND "archivedAt" IS NULL'
                        ),
                        "expect": 0,
                    }
                ],
            },
        ]
        flows.write_text(
            json.dumps({"schemaHash": digest, "flows": checks}, indent=2) + "\n",
            encoding="utf-8",
        )
    except BaseException:
        config.unlink(missing_ok=True)
        local_file.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    prepare()
