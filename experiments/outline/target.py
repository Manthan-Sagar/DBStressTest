"""Bridge dbcheck's disposable PostgreSQL settings to Outline v1.14.1 Docker image."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import uuid

import psycopg

ROOT = Path.cwd()
IMAGE = "outlinewiki/outline:1.14.1"
PG_CONTAINER = "dbcheck-outline-pg16"
REDIS_CONTAINER = "dbcheck-outline-redis"
APP_CONTAINER = "dbcheck-outline-app"
NETWORK = "dbcheck-outline-net"

TEAM_ID = "00000000-0000-4000-8000-000000000101"
USER_ID = "00000000-0000-4000-8000-000000000201"
API_KEY_ID = "00000000-0000-4000-8000-000000000301"
TREE_COLLECTION_ID = "00000000-0000-4000-8000-000000000401"
SCALE_COLLECTION_ID = "00000000-0000-4000-8000-000000000402"

TREE_A_ROOT_ID = "00000000-0000-4000-8000-000000001000"
TREE_B_ROOT_ID = "00000000-0000-4000-8000-000000002000"


def _build_tree_spec(prefix: str, base_hex: int, url_prefix: str) -> list[dict]:
    """Build deterministic 1-3-9 (13-node) nested document tree metadata."""
    nodes: list[dict] = []
    root_id = f"00000000-0000-4000-8000-{base_hex:012d}"
    nodes.append(
        {
            "id": root_id,
            "parentId": None,
            "title": f"{prefix} Root",
            "urlId": f"{url_prefix}00000",
        }
    )
    for c_idx in range(1, 4):
        child_id = f"00000000-0000-4000-8000-{base_hex + c_idx:012d}"
        nodes.append(
            {
                "id": child_id,
                "parentId": root_id,
                "title": f"{prefix} Child {c_idx}",
                "urlId": f"{url_prefix}0000{c_idx}",
            }
        )
        for g_idx in range(1, 4):
            grand_id = f"00000000-0000-4000-8000-{base_hex + c_idx * 10 + g_idx:012d}"
            nodes.append(
                {
                    "id": grand_id,
                    "parentId": child_id,
                    "title": f"{prefix} Child {c_idx} Leaf {g_idx}",
                    "urlId": f"{url_prefix}000{c_idx}{g_idx}",
                }
            )
    return nodes


TREE_A_NODES = _build_tree_spec("Holdout Tree A", 1000, "trA")
TREE_B_NODES = _build_tree_spec("Control Tree B", 2000, "trB")


def _slug(title: str) -> str:
    return "-".join(title.lower().split())


def build_navigation_structure(nodes: list[dict]) -> list[dict]:
    by_id: dict[str, dict] = {}
    roots: list[dict] = []
    for node in nodes:
        nav = {
            "id": node["id"],
            "title": node["title"],
            "url": f"/doc/{_slug(node['title'])}-{node['urlId']}",
            "children": [],
        }
        by_id[node["id"]] = nav
    for node in nodes:
        nav = by_id[node["id"]]
        pid = node["parentId"]
        if pid is None:
            roots.append(nav)
        else:
            by_id[pid]["children"].append(nav)
    return roots


def _doc_content(text: str) -> str:
    return json.dumps(
        {
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": text}],
                }
            ],
        }
    )


def _check_local_db() -> None:
    if os.environ.get("PGHOST") != "127.0.0.1" or not os.environ.get("PGDATABASE", "").startswith(
        ("dbcheck_tmp_", "dbcheck_tpl_")
    ):
        raise RuntimeError("Expected a disposable local database")


def _docker(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=check,
    )


def _ensure_infra() -> None:
    """Ensure dedicated Outline bridge network, PG attachment, and Redis exist."""
    if _docker("network", "inspect", NETWORK, check=False).returncode != 0:
        _docker("network", "create", NETWORK)

    pg_nets = _docker(
        "inspect",
        PG_CONTAINER,
        "--format",
        "{{json .NetworkSettings.Networks}}",
        check=False,
    )
    if pg_nets.returncode == 0 and f'"{NETWORK}"' not in pg_nets.stdout:
        _docker("network", "connect", NETWORK, PG_CONTAINER)

    redis_state = _docker(
        "inspect",
        REDIS_CONTAINER,
        "--format",
        "{{.State.Running}}|{{.Config.Labels}}",
        check=False,
    )
    if redis_state.returncode != 0:
        _docker(
            "run",
            "-d",
            "--name",
            REDIS_CONTAINER,
            "--label",
            "dbcheck.managed=true",
            "--network",
            NETWORK,
            "-p",
            "127.0.0.1:56380:6379",
            "redis:latest",
            "redis-server",
            "--save",
            "",
            "--appendonly",
            "no",
        )
    elif not redis_state.stdout.strip().startswith("true|"):
        _docker("start", REDIS_CONTAINER)

    r_nets = _docker(
        "inspect",
        REDIS_CONTAINER,
        "--format",
        "{{json .NetworkSettings.Networks}}",
        check=False,
    )
    if r_nets.returncode == 0 and f'"{NETWORK}"' not in r_nets.stdout:
        _docker("network", "connect", NETWORK, REDIS_CONTAINER)


def _load_local_secrets() -> dict[str, str]:
    path = ROOT / "dbcheck.local.json"
    if not path.is_file():
        raise RuntimeError(f"Missing {path}; run experiments/outline/prepare.py first")
    return json.loads(path.read_text(encoding="utf-8"))


def _container_db_url() -> str:
    user = os.environ["PGUSER"]
    password = os.environ["PGPASSWORD"]
    dbname = os.environ["PGDATABASE"]
    return f"postgres://{user}:{password}@{PG_CONTAINER}:5432/{dbname}"


def _host_dsn() -> str:
    user = os.environ["PGUSER"]
    password = os.environ["PGPASSWORD"]
    port = os.environ["PGPORT"]
    dbname = os.environ["PGDATABASE"]
    return f"postgresql://{user}:{password}@127.0.0.1:{port}/{dbname}"


def migrate() -> None:
    _check_local_db()
    _ensure_infra()
    res = _docker(
        "run",
        "--rm",
        "--label",
        "dbcheck.managed=true",
        "--network",
        NETWORK,
        "-e",
        f"DATABASE_URL={_container_db_url()}",
        "-e",
        "PGSSLMODE=disable",
        "-e",
        "NODE_ENV=production",
        IMAGE,
        "node_modules/.bin/sequelize",
        "db:migrate",
        "--env",
        "production-ssl-disabled",
        check=False,
    )
    if res.returncode != 0:
        sys.stderr.write(res.stdout + "\n" + res.stderr)
        raise SystemExit(res.returncode)


def seed() -> None:
    _check_local_db()
    if os.environ["PGDATABASE"] != "dbcheck_tpl_scale":
        raise RuntimeError("Only the scale template is supported")
    local = _load_local_secrets()
    api_key = local["apiKey"]
    if not api_key.startswith("ol_api_") or len(api_key) != 45:
        raise ValueError("Invalid Outline API key format")
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    key_last4 = api_key[-4:]

    scale_docs = int(os.environ.get("DBCHECK_SCALE_ROWS", "2000"))
    if scale_docs < 50:
        raise ValueError("Use at least 50 scale documents")

    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    tree_structure = build_navigation_structure(TREE_A_NODES + TREE_B_NODES)

    with psycopg.connect(_host_dsn(), autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO teams (id, name, sharing, "documentEmbeds", "guestSignin",
                                   "defaultUserRole", "memberCollectionCreate",
                                   "inviteRequired", "memberTeamCreate", "passkeysEnabled",
                                   "createdAt", "updatedAt")
                VALUES (%s, %s, false, false, false, 'member', true, true, false, false, %s, %s)
                """,
                (TEAM_ID, "Local Holdout Workspace", now, now),
            )
            cur.execute(
                """
                INSERT INTO users (id, name, email, role, "teamId", "notificationSettings",
                                   "lastActiveAt", "createdAt", "updatedAt")
                VALUES (%s, %s, %s, 'admin', %s, '{}'::jsonb, %s, %s, %s)
                """,
                (USER_ID, "Holdout Admin", "admin@example.invalid", TEAM_ID, now, now, now),
            )
            cur.execute(
                """
                INSERT INTO "apiKeys" (id, name, hash, last4, scope, "userId",
                                       "createdAt", "updatedAt")
                VALUES (%s, %s, %s, %s, NULL, %s, %s, %s)
                """,
                (API_KEY_ID, "local-holdout-key", key_hash, key_last4, USER_ID, now, now),
            )
            cur.execute(
                """
                INSERT INTO collections (id, "urlId", name, description, "teamId", "createdById",
                                         permission, sharing, "documentStructure",
                                         "templateManagement", "ownerIds", "createdAt", "updatedAt")
                VALUES (%s, %s, %s, %s, %s, %s, 'read_write', false, %s::jsonb,
                        'admin', ARRAY[]::uuid[], %s, %s)
                """,
                (
                    TREE_COLLECTION_ID,
                    "holdout001",
                    "Holdout Trees",
                    "Synthetic nested trees for archive/restore verification.",
                    TEAM_ID,
                    USER_ID,
                    json.dumps(tree_structure),
                    now,
                    now,
                ),
            )
            cur.execute(
                """
                INSERT INTO collections (id, "urlId", name, description, "teamId", "createdById",
                                         permission, sharing, "documentStructure",
                                         "templateManagement", "ownerIds", "createdAt", "updatedAt")
                VALUES (%s, %s, %s, %s, %s, %s, 'read_write', false, %s::jsonb,
                        'admin', ARRAY[]::uuid[], %s, %s)
                """,
                (
                    SCALE_COLLECTION_ID,
                    "scale00001",
                    "Scale Docs",
                    "Synthetic flat documents for list/search scale baseline.",
                    TEAM_ID,
                    USER_ID,
                    "[]",
                    now,
                    now,
                ),
            )

            doc_rows = []
            for node in TREE_A_NODES + TREE_B_NODES:
                text = f"Synthetic content for {node['title']}."
                doc_rows.append(
                    (
                        node["id"],
                        node["urlId"],
                        node["title"],
                        text,
                        _doc_content(text),
                        2,
                        1,
                        node["parentId"],
                        TREE_COLLECTION_ID,
                        TEAM_ID,
                        USER_ID,
                        USER_ID,
                        [USER_ID],
                        now,
                        now,
                        now,
                    )
                )

            scale_nav = []
            for i in range(scale_docs):
                did = str(uuid.UUID(int=100_000 + i))
                url_id = f"sc{i:08d}"
                title = f"Synthetic Doc {i:04d}"
                text = f"Synthetic benchmark document body number {i}."
                if i < 200:
                    scale_nav.append(
                        {
                            "id": did,
                            "title": title,
                            "url": f"/doc/{_slug(title)}-{url_id}",
                            "children": [],
                        }
                    )
                doc_rows.append(
                    (
                        did,
                        url_id,
                        title,
                        text,
                        _doc_content(text),
                        2,
                        1,
                        None,
                        SCALE_COLLECTION_ID,
                        TEAM_ID,
                        USER_ID,
                        USER_ID,
                        [USER_ID],
                        now,
                        now,
                        now,
                    )
                )

            cur.executemany(
                """
                INSERT INTO documents (
                    id, "urlId", title, text, content, version, "revisionCount",
                    "parentDocumentId", "collectionId", "teamId",
                    "createdById", "lastModifiedById", "collaboratorIds",
                    "isWelcome", template, "fullWidth", "insightsEnabled",
                    "popularityScore", "ownerIds", "stateGeneration",
                    "publishedAt", "createdAt", "updatedAt"
                )
                VALUES (
                    %s, %s, %s, %s, %s::jsonb, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s::uuid[],
                    false, false, false, true,
                    0, ARRAY[]::uuid[], 0,
                    %s, %s, %s
                )
                """,
                doc_rows,
            )
            cur.execute(
                'UPDATE collections SET "documentStructure" = %s::jsonb WHERE id = %s',
                (json.dumps(scale_nav), SCALE_COLLECTION_ID),
            )
            cur.execute("ANALYZE")
        conn.commit()

    print(
        "Fixture:",
        json.dumps(
            {
                "teams": 1,
                "users": 1,
                "apiKeys": 1,
                "collections": 2,
                "treeNodes": len(TREE_A_NODES) + len(TREE_B_NODES),
                "scaleDocs": scale_docs,
                "totalDocs": len(doc_rows),
            }
        ),
    )


def serve() -> None:
    _check_local_db()
    _ensure_infra()
    local = _load_local_secrets()
    port = os.environ.get("PORT", "3000")

    _docker("rm", "-f", APP_CONTAINER, check=False)
    _docker("exec", REDIS_CONTAINER, "redis-cli", "FLUSHDB", check=False)

    env_args = {
        "NODE_ENV": "production",
        "SERVICES": "web",
        "WEB_CONCURRENCY": "1",
        "URL": f"http://127.0.0.1:{port}",
        "PORT": port,
        "SECRET_KEY": local["secretKey"],
        "UTILS_SECRET": local["utilsSecret"],
        "DATABASE_URL": _container_db_url(),
        "PGSSLMODE": "disable",
        "REDIS_URL": f"redis://{REDIS_CONTAINER}:6379",
        "FORCE_HTTPS": "false",
        "PROXY_HEADERS_TRUSTED": "false",
        "FILE_STORAGE": "local",
        "FILE_STORAGE_LOCAL_ROOT_DIR": "/tmp/outline-data",
        "ENABLE_UPDATES": "false",
        "TELEMETRY": "false",
        "RATE_LIMITER_ENABLED": "false",
        "DEFAULT_LANGUAGE": "en_US",
        "LOG_LEVEL": "warn",
        "DEBUG": "",
    }
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        APP_CONTAINER,
        "--label",
        "dbcheck.managed=true",
        "--network",
        NETWORK,
        "-p",
        f"127.0.0.1:{port}:{port}",
    ]
    for k, v in env_args.items():
        cmd.extend(["-e", f"{k}={v}"])
    cmd.extend([IMAGE, "node", "build/server/index.js"])

    def _cleanup(*_args: object) -> None:
        _docker("rm", "-f", APP_CONTAINER, check=False)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    signal.signal(signal.SIGINT, _cleanup)

    proc = subprocess.Popen(cmd)
    try:
        raise SystemExit(proc.wait())
    finally:
        _docker("rm", "-f", APP_CONTAINER, check=False)


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "migrate":
        migrate()
    elif action == "seed":
        seed()
    elif action == "serve":
        serve()
    else:
        raise ValueError(f"Unknown action: {action}")
