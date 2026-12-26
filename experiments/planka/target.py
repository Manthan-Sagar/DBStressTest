"""Start PLANKA v2.3.1 only on the disposable dbcheck database and loopback port."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import secrets
import signal
import subprocess
import sys
from urllib.parse import quote

import psycopg

IMAGE = "ghcr.io/plankanban/planka:2.3.1"
APP_CONTAINER = "dbcheck-planka-app"

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-planka"
PREBUILD = APP / ".dbcheck" / "planka-prebuild" / "planka"
DATA_DIR = APP / ".dbcheck" / "planka-data"
SECRETS_FILE = DATA_DIR / "secrets.json"

USER_ID = 1
PROJECT_ID = 10
PM_ID = 11
BOARD_ID = 100
BOARD_MEMBERSHIP_ID = 101
NOISE_BOARD_ID = 200
NOISE_BM_ID = 201

LIST_TODO_ID = 1001
LIST_IN_PROGRESS_ID = 1002
LIST_DONE_ID = 1003
LIST_ARCHIVE_ID = 1004
LIST_TRASH_ID = 1005
NOISE_LIST_1_ID = 2001
NOISE_LIST_2_ID = 2002

PRIMARY_CARD_BASE = 100000
NOISE_CARD_BASE = 200000
MOVE_CARD_1_ID = PRIMARY_CARD_BASE + 1
MOVE_CARD_2_ID = PRIMARY_CARD_BASE + 2
LABELS = (
    (2001, "bug", "berry-red", 65536.0),
    (2002, "backend", "lagoon-blue", 131072.0),
    (2003, "frontend", "bright-moss", 196608.0),
    (2004, "triage", "orange-peel", 262144.0),
)


def _node_exe() -> str:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("node executable not found on PATH")
    return node


def _ensure_dirs() -> None:
    for path in (DATA_DIR, PREBUILD / "data", PREBUILD / ".tmp", PREBUILD / "logs"):
        path.mkdir(parents=True, exist_ok=True)


def _load_or_create_secrets() -> dict[str, str]:
    _ensure_dirs()
    if SECRETS_FILE.is_file():
        return json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
    data = {"secretKey": secrets.token_hex(32)}
    SECRETS_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def _planka_env(base_env: dict[str, str], port: int) -> dict[str, str]:
    sec = _load_or_create_secrets()
    env = base_env.copy()
    env.update(
        {
            "NODE_ENV": "production",
            "BASE_URL": f"http://127.0.0.1:{port}",
            "DATABASE_URL": base_env["DATABASE_URL"],
            "PGSSLMODE": "disable",
            "SECRET_KEY": sec["secretKey"],
            "LOG_LEVEL": "warn",
            "LOG_FILE": "none",
            "TRUST_PROXY": "false",
            "SWAGGER_EXPOSED": "false",
            "DEMO_MODE": "false",
            "SHOW_DETAILED_AUTH_ERRORS": "false",
            "APPRISE_ENABLED": "false",
            "GRAVATAR_BASE_URL": "",
            "SMTP_HOST": "",
            "SMTP_USER": "",
            "SMTP_PASSWORD": "",
            "SMTP_FROM": "",
            "S3_ENDPOINT": "",
            "S3_REGION": "",
            "S3_BUCKET": "",
            "S3_ACCESS_KEY_ID": "",
            "S3_SECRET_ACCESS_KEY": "",
            "DEFAULT_ADMIN_EMAIL": "",
            "DEFAULT_ADMIN_PASSWORD": "",
            "OUTGOING_PROXY": "http://127.0.0.1:9",
            "sails_explicitHost": "127.0.0.1",
            "sails_port": str(port),
        }
    )
    return env


def _read_api_key() -> str:
    flows_path = APP / "dbcheck.flows.json"
    flows = json.loads(flows_path.read_text(encoding="utf-8"))["flows"]
    for flow in flows:
        for step in flow.get("steps", []):
            key = step.get("headers", {}).get("x-api-key")
            if key:
                return str(key).strip()
    raise RuntimeError("No x-api-key header found in dbcheck.flows.json")


def _migrate(base_env: dict[str, str]) -> int:
    knex_cli = PREBUILD / "node_modules" / "knex" / "bin" / "cli.js"
    if not knex_cli.is_file():
        raise RuntimeError(f"Missing knex CLI in PLANKA prebuild: {knex_cli}")
    env = _planka_env(base_env, 1337)
    return subprocess.call(
        [_node_exe(), str(knex_cli), "migrate:latest", "--cwd", "db"],
        cwd=str(PREBUILD),
        env=env,
    )


def stop_server() -> None:
    """Only remove the container created by this PLANKA fixture."""
    result = subprocess.run(
        ["docker", "inspect", "--type", "container", "--format", "{{json .Config.Labels}}", APP_CONTAINER],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    if result.returncode != 0:
        if "No such container" in result.stderr or "No such object" in result.stderr:
            return
        raise RuntimeError(f"Failed to inspect {APP_CONTAINER}: {result.stderr.strip()}")
    labels = json.loads(result.stdout) or {}
    if labels.get("dbcheck.managed") != "true" or labels.get("dbcheck.fixture") != "planka":
        raise RuntimeError(f"Unmanaged container named {APP_CONTAINER}")
    subprocess.run(["docker", "rm", "-f", APP_CONTAINER], capture_output=True, check=False)


def _serve(base_env: dict[str, str]) -> int:
    port = int(base_env.pop("PORT", "1337"))
    sec = _load_or_create_secrets()
    user = quote(base_env["PGUSER"], safe="")
    password = quote(base_env["PGPASSWORD"], safe="")
    pgport = base_env["PGPORT"]
    dbname = base_env["PGDATABASE"]
    container_env = {
        "NODE_ENV": "production",
        "BASE_URL": f"http://127.0.0.1:{port}",
        "DATABASE_URL": f"postgres://{user}:{password}@host.docker.internal:{pgport}/{dbname}",
        "PGSSLMODE": "disable",
        "SECRET_KEY": sec["secretKey"],
        "LOG_LEVEL": "warn",
        "LOG_FILE": "none",
        "TRUST_PROXY": "false",
        "SWAGGER_EXPOSED": "false",
        "DEMO_MODE": "false",
        "SHOW_DETAILED_AUTH_ERRORS": "false",
        "APPRISE_ENABLED": "false",
        "GRAVATAR_BASE_URL": "",
        "SMTP_HOST": "",
        "SMTP_USER": "",
        "SMTP_PASSWORD": "",
        "SMTP_FROM": "",
        "S3_ENDPOINT": "",
        "S3_REGION": "",
        "S3_BUCKET": "",
        "S3_ACCESS_KEY_ID": "",
        "S3_SECRET_ACCESS_KEY": "",
        "DEFAULT_ADMIN_EMAIL": "",
        "DEFAULT_ADMIN_PASSWORD": "",
        "OUTGOING_PROXY": "http://127.0.0.1:9",
        "sails_explicitHost": "0.0.0.0",
        "sails_port": str(port),
    }
    stop_server()
    cmd = [
        "docker", "run", "--rm", "--name", APP_CONTAINER,
        "--label", "dbcheck.managed=true",
        "--label", "dbcheck.fixture=planka",
        "-p", f"127.0.0.1:{port}:{port}",
    ]
    for k in container_env:
        cmd.extend(["-e", k])
    cmd.extend([IMAGE, "node", "app.js", "--prod", "--explicitHost=0.0.0.0", f"--port={port}"])

    def _cleanup(*_args: object) -> None:
        stop_server()
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _cleanup)
    signal.signal(signal.SIGINT, _cleanup)
    proc_env = os.environ.copy()
    proc_env.update(container_env)
    proc = subprocess.Popen(cmd, env=proc_env)
    try:
        return proc.wait()
    finally:
        stop_server()


def _seed(base_env: dict[str, str]) -> None:
    if base_env["PGDATABASE"] != "dbcheck_tpl_scale":
        raise RuntimeError("Only the scale template is supported")
    n = int(base_env.get("DBCHECK_SCALE_ROWS", "2000"))
    if n < 200:
        raise ValueError("Use at least 200 scale rows")

    api_key = _read_api_key()
    api_key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    api_key_prefix = api_key[:8]
    todo_cut = n // 2
    in_progress_cut = (n * 3) // 4
    noise_count = n // 2
    noise_cut = noise_count // 2

    with psycopg.connect(base_env["DATABASE_URL"]) as db:
        db.execute(
            """
            UPDATE internal_config
            SET is_initialized = true, updated_at = '2026-01-01T00:00:00Z'
            WHERE id = 1
            """
        )
        db.execute(
            """
            INSERT INTO user_account (
                id, email, password, role, name, username,
                subscribe_to_own_cards, subscribe_to_card_when_commenting,
                turn_off_recent_card_highlighting, enable_favorites_by_default,
                default_editor_mode, default_home_view, default_projects_order,
                is_deactivated, api_key_prefix, api_key_hash, api_key_created_at,
                auto_logout_mode, is_totp_enabled, created_at, updated_at
            ) VALUES (
                %s, 'bench@example.invalid', NULL, 'admin', 'Bench Admin', 'bench',
                false, false, false, false,
                'wysiwyg', 'groupedProjects', 'byDefault',
                false, %s, %s, '2026-01-01T00:00:00Z',
                'never', false, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            )
            """,
            (USER_ID, api_key_prefix, api_key_hash),
        )
        db.execute(
            """
            INSERT INTO project (id, name, description, is_hidden, created_at, updated_at)
            VALUES (%s, 'Holdout Benchmark', 'Synthetic local project', false,
                    '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """,
            (PROJECT_ID,),
        )
        db.execute(
            """
            INSERT INTO project_manager (id, project_id, user_id, created_at, updated_at)
            VALUES (%s, %s, %s, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """,
            (PM_ID, PROJECT_ID, USER_ID),
        )
        db.execute(
            """
            INSERT INTO board (
                id, project_id, position, name, default_view, default_card_type,
                limit_card_types_to_default_one, always_display_card_creator,
                expand_task_lists_by_default, display_card_ages, show_card_counter,
                created_at, updated_at
            ) VALUES
                (%s, %s, 65536, 'Holdout Board', 'kanban', 'project', false, false, false, false, false,
                 '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (%s, %s, 131072, 'Noise Board', 'kanban', 'project', false, false, false, false, false,
                 '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """,
            (BOARD_ID, PROJECT_ID, NOISE_BOARD_ID, PROJECT_ID),
        )
        db.execute(
            """
            INSERT INTO board_membership (
                id, project_id, board_id, user_id, role, can_comment, created_at, updated_at
            ) VALUES
                (%s, %s, %s, %s, 'editor', NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (%s, %s, %s, %s, 'editor', NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """,
            (BOARD_MEMBERSHIP_ID, PROJECT_ID, BOARD_ID, USER_ID, NOISE_BM_ID, PROJECT_ID, NOISE_BOARD_ID, USER_ID),
        )
        db.execute(
            """
            INSERT INTO list (id, board_id, type, position, name, color, created_at, updated_at)
            VALUES
                (%s, %s, 'active', 65536, 'To Do', 'lagoon-blue', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (%s, %s, 'active', 131072, 'In Progress', 'orange-peel', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (%s, %s, 'closed', 196608, 'Done', 'bright-moss', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (%s, %s, 'archive', NULL, 'Archive', NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (%s, %s, 'trash', NULL, 'Trash', NULL, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (%s, %s, 'active', 65536, 'Backlog', 'antique-blue', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'),
                (%s, %s, 'active', 131072, 'Active', 'turquoise-sea', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
            """,
            (
                LIST_TODO_ID, BOARD_ID,
                LIST_IN_PROGRESS_ID, BOARD_ID,
                LIST_DONE_ID, BOARD_ID,
                LIST_ARCHIVE_ID, BOARD_ID,
                LIST_TRASH_ID, BOARD_ID,
                NOISE_LIST_1_ID, NOISE_BOARD_ID,
                NOISE_LIST_2_ID, NOISE_BOARD_ID,
            ),
        )
        for label_id, name, color, pos in LABELS:
            db.execute(
                """
                INSERT INTO label (id, board_id, position, name, color, created_at, updated_at)
                VALUES (%s, %s, %s, %s, %s, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')
                """,
                (label_id, BOARD_ID, pos, name, color),
            )

        db.execute(
            """
            INSERT INTO card (
                id, board_id, list_id, creator_user_id, prev_list_id,
                type, position, name, description, comments_total, is_closed,
                created_at, updated_at, list_changed_at
            )
            SELECT
                %s + i,
                %s,
                CASE
                    WHEN i <= %s THEN %s
                    WHEN i <= %s THEN %s
                    ELSE %s
                END,
                %s,
                NULL,
                'project',
                CASE
                    WHEN i <= %s THEN i * 65536.0
                    WHEN i <= %s THEN (i - %s) * 65536.0
                    ELSE (i - %s) * 65536.0
                END,
                'Synthetic Card #' || i,
                'Synthetic card payload for concurrent move holdout #' || i,
                0,
                (i > %s),
                '2026-01-01T00:00:00Z'::timestamptz + (i * interval '1 second'),
                '2026-01-01T00:00:00Z'::timestamptz + (i * interval '1 second'),
                '2026-01-01T00:00:00Z'::timestamptz + (i * interval '1 second')
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (
                PRIMARY_CARD_BASE,
                BOARD_ID,
                todo_cut, LIST_TODO_ID,
                in_progress_cut, LIST_IN_PROGRESS_ID,
                LIST_DONE_ID,
                USER_ID,
                todo_cut,
                in_progress_cut, todo_cut,
                in_progress_cut,
                in_progress_cut,
                n,
            ),
        )
        db.execute(
            """
            INSERT INTO card (
                id, board_id, list_id, creator_user_id, prev_list_id,
                type, position, name, description, comments_total, is_closed,
                created_at, updated_at, list_changed_at
            )
            SELECT
                %s + i,
                %s,
                CASE WHEN i <= %s THEN %s ELSE %s END,
                %s,
                NULL,
                'project',
                CASE WHEN i <= %s THEN i * 65536.0 ELSE (i - %s) * 65536.0 END,
                'Noise Card #' || i,
                'Synthetic noise board card #' || i,
                0,
                false,
                '2026-01-01T00:00:00Z'::timestamptz + (i * interval '1 second'),
                '2026-01-01T00:00:00Z'::timestamptz + (i * interval '1 second'),
                '2026-01-01T00:00:00Z'::timestamptz + (i * interval '1 second')
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (
                NOISE_CARD_BASE,
                NOISE_BOARD_ID,
                noise_cut, NOISE_LIST_1_ID, NOISE_LIST_2_ID,
                USER_ID,
                noise_cut, noise_cut,
                noise_count,
            ),
        )
        db.execute(
            """
            INSERT INTO card_label (card_id, label_id, created_at, updated_at)
            SELECT c.id, l.label_id, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
            FROM card c
            CROSS JOIN LATERAL (
                VALUES
                    (2001, (c.id %% 2 = 0)),
                    (2002, (c.id %% 3 = 0)),
                    (2003, (c.id %% 5 = 0)),
                    (2004, (c.id %% 7 = 0))
            ) AS l(label_id, matched)
            WHERE c.board_id = %s AND l.matched
            """,
            (BOARD_ID,),
        )
        db.commit()

        counts = {
            tbl: int(db.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            for tbl in ("user_account", "project", "board", "list", "label", "card", "card_label")
        }
        counts["primaryCards"] = n
        counts["noiseCards"] = noise_count
        print("Fixture:", json.dumps(counts))


def main() -> int:
    action = sys.argv[1]
    if action == "stop":
        stop_server()
        return 0
    env = os.environ.copy()
    if env.get("PGHOST") != "127.0.0.1" or not env.get("PGDATABASE", "").startswith(
        ("dbcheck_tpl_", "dbcheck_tmp_")
    ):
        raise RuntimeError("Expected a disposable local database")
    if action == "migrate":
        return _migrate(env)
    if action == "serve":
        return _serve(env)
    if action == "seed":
        _seed(env)
        return 0
    raise ValueError(f"Unknown action: {action}")


if __name__ == "__main__":
    raise SystemExit(main())
