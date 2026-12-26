"""Start Gitea v28.5.0 only on the disposable dbcheck database and loopback port."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import string
import subprocess
import sys

import psycopg

BIN = Path.cwd() / ".dbcheck" / "gitea-28.5.0-windows-amd64.exe"
DATA_DIR = Path.cwd() / ".dbcheck" / "gitea-data"
SECRETS_FILE = DATA_DIR / "secrets.json"
CONF_DIR = DATA_DIR / "conf"
CUSTOM_DIR = DATA_DIR / "custom"

PRIMARY_USER = "bench"
PRIMARY_REPO = "tracker"
NOISE_REPO = "archive"
LABELS = (
    ("bug", "#d73a4a", "Synthetic bug label"),
    ("backend", "#0075ca", "Synthetic backend label"),
    ("frontend", "#a2eeef", "Synthetic frontend label"),
    ("perf", "#e4e669", "Synthetic performance label"),
    ("triage", "#d876e3", "Synthetic triage label"),
    ("docs", "#008672", "Synthetic docs label"),
)
BASE_UNIX = 1767225600  # 2026-01-01T00:00:00Z


def _ensure_dirs() -> None:
    for path in (DATA_DIR, CONF_DIR, CUSTOM_DIR, DATA_DIR / "data", DATA_DIR / "repos", DATA_DIR / "log"):
        path.mkdir(parents=True, exist_ok=True)


def _load_or_create_secrets() -> dict[str, str]:
    _ensure_dirs()
    if SECRETS_FILE.is_file():
        return json.loads(SECRETS_FILE.read_text(encoding="utf-8"))
    if not BIN.is_file():
        raise RuntimeError(f"Missing Gitea binary: {BIN}")
    secret_key = subprocess.check_output(
        [str(BIN), "generate", "secret", "SECRET_KEY"], text=True, encoding="utf-8"
    ).strip()
    internal_token = subprocess.check_output(
        [str(BIN), "generate", "secret", "INTERNAL_TOKEN"], text=True, encoding="utf-8"
    ).strip()
    data = {"secretKey": secret_key, "internalToken": internal_token}
    SECRETS_FILE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return data


def _ini_quote(value: str) -> str:
    return f"`{value}`"


def _write_app_ini(base_env: dict[str, str], port: int) -> Path:
    sec = _load_or_create_secrets()
    dbname = base_env["PGDATABASE"]
    ini_path = CONF_DIR / f"app-{dbname}-{os.getpid()}.ini"
    work = DATA_DIR.as_posix()
    text = f"""APP_NAME = dbcheck-gitea-local
RUN_MODE = prod
WORK_PATH = {work}

[server]
PROTOCOL = http
HTTP_ADDR = 127.0.0.1
HTTP_PORT = {port}
DOMAIN = 127.0.0.1
ROOT_URL = http://127.0.0.1:{port}/
PUBLIC_URL_DETECTION = never
DISABLE_SSH = true
START_SSH_SERVER = false
LFS_START_SERVER = false
OFFLINE_MODE = true
APP_DATA_PATH = {work}/data

[database]
DB_TYPE = postgres
HOST = {base_env['PGHOST']}:{base_env['PGPORT']}
NAME = {dbname}
USER = {base_env['PGUSER']}
PASSWD = {_ini_quote(base_env['PGPASSWORD'])}
SSL_MODE = disable
LOG_SQL = false

[security]
INSTALL_LOCK = true
SECRET_KEY = {sec['secretKey']}
INTERNAL_TOKEN = {sec['internalToken']}
DISABLE_GIT_HOOKS = true
DISABLE_WEBHOOKS = true
ALLOWED_HOST_LIST = loopback
PASSWORD_HASH_ALGO = pbkdf2

[service]
DISABLE_REGISTRATION = true
REQUIRE_SIGNIN_VIEW = true
ENABLE_NOTIFY_MAIL = false
ENABLE_CAPTCHA = false
ENABLE_OPENID_SIGNIN = false
ENABLE_OPENID_SIGNUP = false
SHOW_REGISTRATION_BUTTON = false
ALLOW_ONLY_INTERNAL_REGISTRATION = false
ENABLE_TIMETRACKING = false
DEFAULT_ALLOW_CREATE_ORGANIZATION = false
NO_REPLY_ADDRESS = noreply.local

[mailer]
ENABLED = false

[actions]
ENABLED = false

[packages]
ENABLED = false

[federation]
ENABLED = false

[indexer]
ISSUE_INDEXER_TYPE = db
REPO_INDEXER_ENABLED = false

[picture]
DISABLE_GRAVATAR = true
ENABLE_FEDERATED_AVATAR = false

[openid]
ENABLE_OPENID_SIGNIN = false
ENABLE_OPENID_SIGNUP = false

[oauth2]
ENABLED = false

[mirror]
ENABLED = false

[cron]
ENABLED = false

[other]
SHOW_VERSION_CHECKER_BUTTON = false
ENABLE_FEED = false
ENABLE_SITEMAP = false

[repository]
ROOT = {work}/repos
DISABLE_MIGRATIONS = true
DISABLE_STARS = true
ENABLE_PUSH_CREATE_USER = false
ENABLE_PUSH_CREATE_ORG = false

[log]
MODE = console
LEVEL = Warn
ROOT_PATH = {work}/log
ENABLE_SSH_LOG = false
"""
    ini_path.write_text(text, encoding="utf-8")
    return ini_path


def _gitea_cmd(ini_path: Path, *args: str) -> list[str]:
    return [
        str(BIN),
        *args,
        "--work-path",
        str(DATA_DIR),
        "--custom-path",
        str(CUSTOM_DIR),
        "--config",
        str(ini_path),
    ]


def _gitea_env(base_env: dict[str, str]) -> dict[str, str]:
    env = base_env.copy()
    env["GITEA_WORK_DIR"] = str(DATA_DIR)
    env["GITEA_CUSTOM"] = str(CUSTOM_DIR)
    return env


def _hash_token(token: str, salt: str) -> str:
    # Matches Gitea models/auth/twofactor.go HashToken (PBKDF2-HMAC-SHA256, 10000 iters, 50 bytes).
    return hashlib.pbkdf2_hmac("sha256", token.encode("utf-8"), salt.encode("utf-8"), 10000, dklen=50).hex()


def _migrate(base_env: dict[str, str]) -> int:
    if not BIN.is_file():
        raise RuntimeError(f"Missing Gitea binary: {BIN}")
    ini_path = _write_app_ini(base_env, 3000)
    try:
        return subprocess.call(_gitea_cmd(ini_path, "migrate"), cwd=str(DATA_DIR), env=_gitea_env(base_env))
    finally:
        ini_path.unlink(missing_ok=True)


def _serve(base_env: dict[str, str]) -> int:
    if not BIN.is_file():
        raise RuntimeError(f"Missing Gitea binary: {BIN}")
    port = int(base_env.pop("PORT", "3000"))
    ini_path = _write_app_ini(base_env, port)
    try:
        return subprocess.call(_gitea_cmd(ini_path, "web"), cwd=str(DATA_DIR), env=_gitea_env(base_env))
    finally:
        ini_path.unlink(missing_ok=True)


def _read_api_token() -> str:
    flows = json.loads((Path.cwd() / "dbcheck.flows.json").read_text(encoding="utf-8"))
    header = flows["flows"][0]["steps"][0]["headers"]["Authorization"]
    if not header.startswith("token "):
        raise RuntimeError("Expected Authorization: token <value> header in dbcheck.flows.json")
    return header.removeprefix("token ").strip()


def _insert_repo(db: psycopg.Connection, owner_id: int, name: str, num_issues: int, num_closed: int) -> int:
    repo_id = int(
        db.execute(
            """
            INSERT INTO repository (
                owner_id, owner_name, lower_name, name, description,
                default_branch, is_private, is_empty, num_issues, num_closed_issues,
                created_unix, updated_unix
            )
            VALUES (%s, %s, %s, %s, %s, 'main', true, true, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                owner_id,
                PRIMARY_USER,
                name.lower(),
                name,
                f"Synthetic fixture repository {name}",
                num_issues,
                num_closed,
                BASE_UNIX,
                BASE_UNIX,
            ),
        ).fetchone()[0]
    )
    # Unit types from models/unit/unit.go: TypeCode=1, TypeIssues=2, TypePullRequests=3.
    for unit_type in (1, 2, 3):
        db.execute(
            """
            INSERT INTO repo_unit (repo_id, type, config, created_unix)
            VALUES (%s, %s, '{}', %s)
            """,
            (repo_id, unit_type, BASE_UNIX),
        )
    return repo_id


def _seed_issues_for_repo(
    db: psycopg.Connection,
    owner_id: int,
    repo_id: int,
    issue_count: int,
    title_prefix: str,
    tie_bucket: int = 250,
) -> tuple[int, dict[str, int]]:
    label_ids: dict[str, int] = {}
    for name, color, desc in LABELS:
        lid = int(
            db.execute(
                """
                INSERT INTO label (
                    repo_id, org_id, name, exclusive, exclusive_order,
                    description, color, num_issues, num_closed_issues,
                    created_unix, updated_unix
                )
                VALUES (%s, 0, %s, false, 0, %s, %s, 0, 0, %s, %s)
                RETURNING id
                """,
                (repo_id, name, desc, color, BASE_UNIX, BASE_UNIX),
            ).fetchone()[0]
        )
        label_ids[name] = lid

    db.execute(
        """
        INSERT INTO issue (
            repo_id, index, poster_id, original_author, original_author_id,
            name, content, content_version, milestone_id, priority,
            is_closed, is_pull, num_comments, ref, deadline_unix,
            created_unix, updated_unix, closed_unix, is_locked, time_estimate
        )
        SELECT
            %s,
            i,
            %s,
            '',
            0,
            %s || ' #' || i,
            'Synthetic issue body for tie-timestamp multi-label benchmark #' || i,
            0,
            0,
            i %% 4,
            (i %% 5 = 0),
            false,
            0,
            '',
            0,
            %s + ((i - 1) / %s) * 3600,
            %s + ((i - 1) / %s) * 3600,
            CASE WHEN i %% 5 = 0 THEN %s + ((i - 1) / %s) * 3600 ELSE 0 END,
            false,
            0
        FROM generate_series(1, %s) AS i
        ORDER BY i
        """,
        (
            repo_id,
            owner_id,
            title_prefix,
            BASE_UNIX,
            tie_bucket,
            BASE_UNIX,
            tie_bucket,
            BASE_UNIX,
            tie_bucket,
            issue_count,
        ),
    )

    db.execute(
        """
        INSERT INTO issue_label (issue_id, label_id)
        SELECT i.id, l.label_id
        FROM issue i
        CROSS JOIN LATERAL (
            VALUES
                (%s, (i.index %% 2 = 0)),
                (%s, (i.index %% 2 = 0 OR i.index %% 3 = 0)),
                (%s, (i.index %% 3 = 1)),
                (%s, (i.index %% 4 = 0)),
                (%s, (i.index %% 5 <> 0)),
                (%s, (i.index %% 6 = 0))
        ) AS l(label_id, matched)
        WHERE i.repo_id = %s AND l.matched
        """,
        (
            label_ids["bug"],
            label_ids["backend"],
            label_ids["frontend"],
            label_ids["perf"],
            label_ids["triage"],
            label_ids["docs"],
            repo_id,
        ),
    )

    db.execute(
        """
        UPDATE label l
        SET
            num_issues = sub.total,
            num_closed_issues = sub.closed_total
        FROM (
            SELECT
                il.label_id,
                COUNT(*) AS total,
                COUNT(*) FILTER (WHERE i.is_closed) AS closed_total
            FROM issue_label il
            JOIN issue i ON i.id = il.issue_id
            WHERE i.repo_id = %s
            GROUP BY il.label_id
        ) sub
        WHERE l.id = sub.label_id
        """,
        (repo_id,),
    )

    db.execute(
        "INSERT INTO issue_index (group_id, max_index) VALUES (%s, %s)",
        (repo_id, issue_count),
    )
    closed_count = int(
        db.execute("SELECT COUNT(*) FROM issue WHERE repo_id = %s AND is_closed", (repo_id,)).fetchone()[0]
    )
    db.execute(
        "UPDATE repository SET num_issues = %s, num_closed_issues = %s WHERE id = %s",
        (issue_count, closed_count, repo_id),
    )
    return closed_count, label_ids


def _seed(base_env: dict[str, str]) -> None:
    if base_env["PGDATABASE"] != "dbcheck_tpl_scale":
        raise RuntimeError("Only the scale template is supported")
    n = int(base_env["DBCHECK_SCALE_ROWS"])
    if n < 200:
        raise ValueError("Use at least 200 scale rows")
    token = _read_api_token()
    ini_path = _write_app_ini(base_env, 3000)
    try:
        subprocess.run(
            _gitea_cmd(
                ini_path,
                "admin",
                "user",
                "create",
                "--username",
                PRIMARY_USER,
                "--email",
                f"{PRIMARY_USER}@example.invalid",
                "--random-password",
                "--must-change-password=false",
            ),
            cwd=str(DATA_DIR),
            env=_gitea_env(base_env),
            check=True,
        )
    finally:
        ini_path.unlink(missing_ok=True)

    dsn = base_env["DATABASE_URL"]
    alphabet = string.ascii_letters + string.digits
    salt = "".join(secrets.choice(alphabet) for _ in range(10))
    token_hash = _hash_token(token, salt)
    noise_count = n * 4

    with psycopg.connect(dsn) as db:
        row = db.execute('SELECT id FROM "user" WHERE lower_name = %s', (PRIMARY_USER,)).fetchone()
        if not row:
            raise RuntimeError("Expected created bench user")
        owner_id = int(row[0])

        db.execute(
            """
            INSERT INTO access_token (uid, name, token_hash, token_salt, token_last_eight, scope, created_unix, updated_unix)
            VALUES (%s, 'dbcheck-bench', %s, %s, %s, 'read:issue,read:repository,read:user', %s, %s)
            """,
            (owner_id, token_hash, salt, token[-8:], BASE_UNIX, BASE_UNIX),
        )

        primary_id = _insert_repo(db, owner_id, PRIMARY_REPO, 0, 0)
        noise_id = _insert_repo(db, owner_id, NOISE_REPO, 0, 0)
        primary_closed, _ = _seed_issues_for_repo(db, owner_id, primary_id, n, "Tracker Issue", tie_bucket=250)
        noise_closed, _ = _seed_issues_for_repo(db, owner_id, noise_id, noise_count, "Archive Issue", tie_bucket=500)

        counts = {
            tbl: int(db.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
            for tbl in ("user", "repository", "repo_unit", "label", "issue", "issue_label", "access_token")
        }
        counts["primaryIssues"] = n
        counts["primaryClosed"] = primary_closed
        counts["noiseIssues"] = noise_count
        counts["noiseClosed"] = noise_closed
        counts["primaryTieBuckets"] = n // 250
        print("Fixture:", json.dumps(counts))


def main() -> int:
    env = os.environ.copy()
    if env.get("PGHOST") != "127.0.0.1" or not env.get("PGDATABASE", "").startswith(
        ("dbcheck_tpl_", "dbcheck_tmp_")
    ):
        raise RuntimeError("Expected a disposable local database")
    action = sys.argv[1]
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
