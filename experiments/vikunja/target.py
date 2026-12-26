"""Run official Vikunja v2.9.1 only against a local disposable dbcheck PostgreSQL DB."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

import psycopg

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-vikunja"
BIN = APP / ".dbcheck" / "release" / "vikunja-v2.9.1-windows-4.0-amd64.exe"
CONFIG_FILE = APP / ".dbcheck" / "vikunja.yml"
FILES_DIR = APP / ".dbcheck" / "files"

BASE_CONFIG = """service:
  enableregistration: false
  enableemailreminders: false
  enablelinksharing: false
  enablecaldav: false
  enabletotp: false
  enableuserdeletion: false
  demomode: false
mailer:
  enabled: false
sentry:
  enabled: false
  frontendenabled: false
redis:
  enabled: false
webhooks:
  enabled: false
ratelimit:
  enabled: false
backgrounds:
  providers:
    unsplash:
      enabled: false
auth:
  local:
    enabled: true
  openid:
    enabled: false
  ldap:
    enabled: false
metrics:
  enabled: false
audit:
  enabled: false
autotls:
  enabled: false
plugins:
  enabled: false
log:
  standard: "stdout"
  level: "INFO"
  http: "off"
  database: "off"
  events: "off"
  mail: "off"
"""


def _guard_env() -> dict[str, str]:
    env = os.environ.copy()
    if env.get("PGHOST") != "127.0.0.1":
        raise RuntimeError("Expected loopback PGHOST=127.0.0.1")
    dbname = env.get("PGDATABASE", "")
    if not dbname.startswith(("dbcheck_tpl_", "dbcheck_tmp_")):
        raise RuntimeError(f"Refusing non-disposable database {dbname!r}")
    return env


def _vikunja_env(env: dict[str, str], port: str) -> dict[str, str]:
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(
        BASE_CONFIG + f'files:\n  basepath: "{FILES_DIR.as_posix()}"\n',
        encoding="utf8",
    )
    out = env.copy()
    out.update(
        VIKUNJA_DATABASE_TYPE="postgres",
        VIKUNJA_DATABASE_HOST=f"{env['PGHOST']}:{env['PGPORT']}",
        VIKUNJA_DATABASE_USER=env["PGUSER"],
        VIKUNJA_DATABASE_PASSWORD=env["PGPASSWORD"],
        VIKUNJA_DATABASE_DATABASE=env["PGDATABASE"],
        VIKUNJA_DATABASE_SSLMODE="disable",
        VIKUNJA_SERVICE_INTERFACE=f"127.0.0.1:{port}",
        VIKUNJA_SERVICE_PUBLICURL=f"http://127.0.0.1:{port}",
        VIKUNJA_SERVICE_SECRET=secrets.token_hex(32),
        VIKUNJA_SERVICE_ROOTPATH=str(APP / ".dbcheck"),
    )
    return out


def _read_bearer_token() -> str:
    flows_path = APP / "dbcheck.flows.json"
    flows = json.loads(flows_path.read_text(encoding="utf8"))["flows"]
    for flow in flows:
        for step in flow.get("steps", []):
            auth = step.get("headers", {}).get("Authorization", "")
            if auth.startswith("Bearer tk_"):
                return auth.removeprefix("Bearer ").strip()
    raise RuntimeError("No Bearer tk_ token found in dbcheck.flows.json")


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_vikunja_audit"):
        raise RuntimeError(f"Unsupported seed database: {dbname}")
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    token = _read_bearer_token()
    token_sha256 = hashlib.sha256(token.encode("utf8")).hexdigest()
    permissions = json.dumps(
        {
            "projects": [
                "read_one",
                "read_all",
                "views_buckets",
                "views_buckets_tasks",
                "views_buckets_tasks_update",
            ],
            "projects_views": ["read_one", "read_all"],
            "projects_views_tasks": ["read_all"],
            "tasks": ["read_one", "read_all", "update"],
        }
    )
    dsn = env["DATABASE_URL"]
    with psycopg.connect(dsn) as db:
        db.execute(
            """
            INSERT INTO users (
                username, name, password, email, status, is_admin,
                email_reminders_enabled, overdue_tasks_reminders_enabled,
                created, updated
            ) VALUES (
                'demo-owner', 'Demo Owner', '!disabled!', 'owner@example.invalid',
                0, false, false, false,
                '2026-01-01 00:00:00', '2026-01-01 00:00:00'
            )
            """
        )
        db.execute(
            """
            INSERT INTO api_tokens (
                title, token_sha256, permissions, expires_at, created, owner_id
            ) VALUES (
                'dbcheck-local', %s, %s::json,
                '2030-01-01 00:00:00', '2026-01-01 00:00:00', 1
            )
            """,
            (token_sha256, permissions),
        )
        db.execute(
            """
            INSERT INTO projects (
                title, description, identifier, owner_id, is_archived,
                position, created, updated
            ) VALUES (
                'Kanban Benchmark', 'Synthetic local board', 'KB', 1, false,
                65536, '2026-01-01 00:00:00', '2026-01-01 00:00:00'
            )
            """
        )
        db.execute(
            "INSERT INTO project_ancestors (ancestor_id, project_id, depth) VALUES (1, 1, 0)"
        )
        db.execute(
            "INSERT INTO project_task_counters (project_id, last_index) VALUES (1, %s)",
            (n,),
        )
        # ProjectViewKindKanban=3, BucketConfigurationModeManual=1
        db.execute(
            """
            INSERT INTO project_views (
                title, project_id, view_kind, position,
                bucket_configuration_mode, default_bucket_id, done_bucket_id,
                created, updated
            ) VALUES
                ('Board', 1, 3, 65536, 1, 0, 0, '2026-01-01 00:00:00', '2026-01-01 00:00:00'),
                ('WIP Board', 1, 3, 131072, 1, 0, 0, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """
        )
        db.execute(
            """
            INSERT INTO buckets (
                title, project_view_id, "limit", position,
                created, updated, created_by_id
            ) VALUES
                ('To Do', 1, 0, 65536, '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1),
                ('In Progress', 1, 0, 131072, '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1),
                ('Done', 1, 0, 196608, '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1),
                ('Queue', 2, 0, 65536, '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1),
                ('Limited', 2, 2, 131072, '2026-01-01 00:00:00', '2026-01-01 00:00:00', 1)
            """
        )
        db.execute(
            "UPDATE project_views SET default_bucket_id=1, done_bucket_id=3 WHERE id=1"
        )
        db.execute(
            "UPDATE project_views SET default_bucket_id=4, done_bucket_id=0 WHERE id=2"
        )
        todo_cut = n // 2
        inprog_cut = (n * 3) // 4
        db.execute(
            """
            INSERT INTO tasks (
                title, description, project_id, done, done_at, repeat_mode,
                priority, index, percent_done, cover_image_attachment_id,
                created, updated, created_by_id
            )
            SELECT
                'Task ' || i,
                'Synthetic task payload ' || i,
                1,
                CASE WHEN i > %s THEN true ELSE false END,
                CASE WHEN i > %s THEN '2026-01-02 00:00:00'::timestamp ELSE NULL END,
                0,
                (i %% 5),
                i,
                CASE WHEN i > %s THEN 1.0 ELSE 0.0 END,
                0,
                '2026-01-01 00:00:00'::timestamp + (i * interval '1 second'),
                '2026-01-01 00:00:00'::timestamp + (i * interval '1 second'),
                1
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (inprog_cut, inprog_cut, inprog_cut, n),
        )
        # View 1: tasks 1..todo_cut -> bucket 1, todo_cut+1..inprog_cut -> bucket 2, rest -> bucket 3 (Done).
        db.execute(
            """
            INSERT INTO task_buckets (bucket_id, task_id, project_view_id)
            SELECT
                CASE
                    WHEN i <= %s THEN 1
                    WHEN i <= %s THEN 2
                    ELSE 3
                END,
                i,
                1
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (todo_cut, inprog_cut, n),
        )
        # View 2: all tasks start in Queue (bucket 4); Limited (bucket 5, limit=2) starts empty.
        db.execute(
            """
            INSERT INTO task_buckets (bucket_id, task_id, project_view_id)
            SELECT 4, i, 2
            FROM generate_series(1, %s) AS i
            ORDER BY i
            """,
            (n,),
        )
        db.execute(
            """
            INSERT INTO task_positions (task_id, project_view_id, position)
            SELECT i, v, i * 65536.0
            FROM generate_series(1, %s) AS i
            CROSS JOIN (VALUES (1), (2)) AS views(v)
            ORDER BY v, i
            """,
            (n,),
        )
        db.commit()


def main() -> None:
    if not BIN.is_file():
        raise FileNotFoundError(f"Missing official Vikunja binary: {BIN}")
    action = sys.argv[1]
    env = _guard_env()
    if action == "seed":
        _seed(env)
        return
    if action not in ("migrate", "serve"):
        raise ValueError(f"Unknown action: {action}")
    port = env.pop("PORT", "3456")
    venv = _vikunja_env(env, port)
    subcmd = "migrate" if action == "migrate" else "web"
    sys.exit(subprocess.call([str(BIN), "--config", str(CONFIG_FILE), subcmd], env=venv))


if __name__ == "__main__":
    main()
