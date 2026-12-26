"""Run official Firefly III v6.7.24 against a local disposable dbcheck PostgreSQL DB."""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

import psycopg

HERE = Path(__file__).resolve().parent
APP = HERE.parents[2] / "dbcheck-firefly"
STATE = APP / ".dbcheck"
IMAGE = "fireflyiii/core:version-6.7.24"
APP_CONTAINER = "dbcheck-firefly-app"
MIGRATE_CONTAINER = "dbcheck-firefly-migrate"


def cleanup_container(name: str) -> None:
    """Only clean up this fixture's labeled containers, even after taskkill."""
    if name not in {APP_CONTAINER, MIGRATE_CONTAINER}:
        raise ValueError("Unknown fixture container")
    container = subprocess.check_output(
        ["docker", "ps", "-aq", "--no-trunc", "--filter", f"name=^/{name}$",
         "--filter", "label=dbcheck.app=firefly"],
        text=True,
    ).strip()
    if container:
        subprocess.run(["docker", "rm", "-f", container], check=True,
                       stdout=subprocess.DEVNULL)


def _guard_env() -> dict[str, str]:
    env = os.environ.copy()
    if env.get("PGHOST") != "127.0.0.1" or env.get("PGPORT") != "55440":
        raise RuntimeError("Expected Firefly's disposable server on 127.0.0.1:55440")
    dbname = env.get("PGDATABASE", "")
    if not dbname.startswith(("dbcheck_tpl_", "dbcheck_tmp_")):
        raise RuntimeError(f"Refusing non-disposable database {dbname!r}")
    return env


def _app_key() -> str:
    STATE.mkdir(parents=True, exist_ok=True)
    key_file = STATE / "app_key.txt"
    if not key_file.is_file():
        key_file.write_text(secrets.token_hex(16), encoding="utf8")
    return key_file.read_text(encoding="utf8").strip()


def _docker_env_args(env: dict[str, str], port: str | None = None) -> list[str]:
    pairs = {
        "APP_ENV": "production",
        "APP_DEBUG": "false",
        "APP_KEY": _app_key(),
        "APP_URL": f"http://127.0.0.1:{port}" if port else "http://127.0.0.1",
        "DEFAULT_LANGUAGE": "en_US",
        "TZ": "UTC",
        "LOG_CHANNEL": "stderr",
        "APP_LOG_LEVEL": "warning",
        "AUDIT_LOG_LEVEL": "emergency",
        "DB_CONNECTION": "pgsql",
        "DB_HOST": "host.docker.internal",
        "DB_PORT": env["PGPORT"],
        "DB_DATABASE": env["PGDATABASE"],
        "DB_USERNAME": env["PGUSER"],
        "DB_PASSWORD": env["PGPASSWORD"],
        "PGSQL_SSL_MODE": "disable",
        "PGSQL_SCHEMA": "public",
        "CACHE_STORE": "file",
        "SESSION_DRIVER": "file",
        "MAIL_MAILER": "log",
        "SEND_ERROR_MESSAGE": "false",
        "ENABLE_EXTERNAL_MAP": "false",
        "ENABLE_EXTERNAL_RATES": "false",
        "TRACKER_SITE_ID": "",
        "TRACKER_URL": "",
        "DKR_CHECK_SQLITE": "false",
        "PHP_MEMORY_LIMIT": "256M",
        "AUTORUN_ENABLED": "false",
    }
    args: list[str] = []
    for k, v in pairs.items():
        args.extend(["-e", f"{k}={v}"])
    return args


def _migrate(env: dict[str, str]) -> None:
    cleanup_container(MIGRATE_CONTAINER)
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        MIGRATE_CONTAINER,
        "--label",
        "dbcheck.app=firefly",
        "-v",
        f"{STATE}:/oauth_src:ro",
        *_docker_env_args(env),
        "--entrypoint",
        "/bin/sh",
        IMAGE,
        "-c",
        (
            "cp /oauth_src/oauth-private.key /var/www/html/storage/oauth-private.key && "
            "cp /oauth_src/oauth-public.key /var/www/html/storage/oauth-public.key && "
            "chmod 600 /var/www/html/storage/oauth-private.key /var/www/html/storage/oauth-public.key && "
            "php artisan migrate --force && "
            "php artisan db:seed --force --class=DatabaseSeeder && "
            "php artisan firefly-iii:upgrade-database && "
            "php artisan firefly-iii:set-latest-version --james-is-cool"
        ),
    ]
    sys.exit(subprocess.call(cmd))


def _serve(env: dict[str, str]) -> None:
    port = env.pop("PORT", "8080")
    cleanup_container(APP_CONTAINER)
    cmd = [
        "docker",
        "run",
        "--rm",
        "--name",
        APP_CONTAINER,
        "--label",
        "dbcheck.app=firefly",
        "-p",
        f"127.0.0.1:{port}:8080",
        "-v",
        f"{STATE}:/oauth_src:ro",
        *_docker_env_args(env, port=port),
        "--entrypoint",
        "/bin/sh",
        IMAGE,
        "-c",
        (
            "cp /oauth_src/oauth-private.key /var/www/html/storage/oauth-private.key && "
            "cp /oauth_src/oauth-public.key /var/www/html/storage/oauth-public.key && "
            "chmod 600 /var/www/html/storage/oauth-private.key /var/www/html/storage/oauth-public.key && "
            "exec docker-php-serversideup-entrypoint /init"
        ),
    ]
    try:
        sys.exit(subprocess.call(cmd))
    finally:
        cleanup_container(APP_CONTAINER)


def _seed(env: dict[str, str]) -> None:
    dbname = env["PGDATABASE"]
    if dbname not in ("dbcheck_tpl_scale", "dbcheck_tmp_firefly_audit"):
        raise RuntimeError(f"Unsupported seed database: {dbname}")
    oauth_path = STATE / "oauth_seed.json"
    oauth = json.loads(oauth_path.read_text(encoding="utf8"))
    client = oauth["client"]
    tok = oauth["token"]
    n = max(int(env.get("DBCHECK_SCALE_ROWS", "2000")), 100)
    dsn = env["DATABASE_URL"]
    with psycopg.connect(dsn) as db:
        usd_id = db.execute(
            "SELECT id FROM transaction_currencies WHERE code='USD'"
        ).fetchone()[0]
        role_map = dict(
            db.execute("SELECT title, id FROM user_roles").fetchall()
        )
        site_owner_role = db.execute(
            "SELECT id FROM roles WHERE name='owner'"
        ).fetchone()
        db.execute(
            """
            INSERT INTO user_groups (title, created_at, updated_at)
            VALUES ('Synthetic Local Group', '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """
        )
        # Disabled password placeholder; API uses Passport personal access token.
        db.execute(
            """
            INSERT INTO users (email, password, blocked, user_group_id, created_at, updated_at)
            VALUES ('owner@example.invalid', '!disabled!',
                    0, 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """
        )
        for title in ("ro", "mng_trx", "full", "owner"):
            db.execute(
                """
                INSERT INTO group_memberships (user_id, user_group_id, user_role_id, created_at, updated_at)
                VALUES (1, 1, %s, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
                """,
                (role_map[title],),
            )
        if site_owner_role:
            db.execute(
                "INSERT INTO role_user (user_id, role_id) VALUES (1, %s) ON CONFLICT DO NOTHING",
                (site_owner_role[0],),
            )
        db.execute(
            """
            INSERT INTO oauth_clients (
                id, owner_type, owner_id, name, secret, provider,
                redirect_uris, grant_types, revoked, created_at, updated_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                client["id"],
                client["owner_type"],
                client["owner_id"],
                client["name"],
                client["secret"],
                client["provider"],
                client["redirect_uris"],
                client["grant_types"],
                client["revoked"],
                client["created_at"],
                client["updated_at"],
            ),
        )
        db.execute(
            """
            INSERT INTO oauth_access_tokens (
                id, user_id, client_id, name, scopes, revoked,
                created_at, updated_at, expires_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                tok["id"],
                tok["user_id"],
                tok["client_id"],
                tok["name"],
                tok["scopes"],
                tok["revoked"],
                tok["created_at"],
                tok["updated_at"],
                tok["expires_at"],
            ),
        )
        db.execute(
            """
            INSERT INTO transaction_currency_user_group (
                user_group_id, transaction_currency_id, group_default, created_at, updated_at
            ) VALUES (1, %s, true, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """,
            (usd_id,),
        )
        db.execute(
            """
            INSERT INTO transaction_currency_user (
                user_id, transaction_currency_id, user_default, created_at, updated_at
            ) VALUES (1, %s, true, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """,
            (usd_id,),
        )
        for name, val in (
            ("currencyPreference", json.dumps("USD")),
            ("listPageSize", json.dumps(50)),
            ("frontPageAccounts", json.dumps([1, 2])),
            ("language", json.dumps("en_US")),
        ):
            db.execute(
                """
                INSERT INTO preferences (user_id, user_group_id, name, data, created_at, updated_at)
                VALUES (1, 1, %s, %s, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
                """,
                (name, val),
            )
        # Account types: 1 = Asset account, 9 = Initial balance account
        db.execute(
            """
            INSERT INTO accounts (
                user_id, user_group_id, account_type_id, name,
                virtual_balance, native_virtual_balance, active, encrypted, "order",
                created_at, updated_at
            ) VALUES
                (1, 1, 1, 'Checking', 0, 0, true, false, 1, '2026-01-01 00:00:00', '2026-01-01 00:00:00'),
                (1, 1, 1, 'Savings', 0, 0, true, false, 2, '2026-01-01 00:00:00', '2026-01-01 00:00:00'),
                (1, 1, 9, 'Initial Balance Checking', 0, 0, true, false, 3, '2026-01-01 00:00:00', '2026-01-01 00:00:00'),
                (1, 1, 9, 'Initial Balance Savings', 0, 0, true, false, 4, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
            """
        )
        for acct_id in (1, 2):
            db.execute(
                """
                INSERT INTO account_meta (account_id, name, data, created_at, updated_at)
                VALUES
                    (%s, 'currency_id', %s, '2026-01-01 00:00:00', '2026-01-01 00:00:00'),
                    (%s, 'account_role', %s, '2026-01-01 00:00:00', '2026-01-01 00:00:00')
                """,
                (acct_id, json.dumps(str(usd_id)), acct_id, json.dumps("defaultAsset")),
            )
        # Opening balance journals (type 4 = Opening balance) + historical transfers (type 6 = Transfer)
        opening_id = db.execute(
            "SELECT id FROM transaction_types WHERE type='Opening balance'"
        ).fetchone()[0]
        transfer_id = db.execute(
            "SELECT id FROM transaction_types WHERE type='Transfer'"
        ).fetchone()[0]
        # 2 opening groups + n transfer groups
        total_groups = n + 2
        db.execute(
            """
            INSERT INTO transaction_groups (user_id, user_group_id, title, created_at, updated_at)
            SELECT 1, 1, NULL,
                   '2026-01-01 00:00:00'::timestamp + (i * interval '1 second'),
                   '2026-01-01 00:00:00'::timestamp + (i * interval '1 second')
            FROM generate_series(1, %s) AS i
            """,
            (total_groups,),
        )
        db.execute(
            """
            INSERT INTO transaction_journals (
                user_id, user_group_id, transaction_group_id, transaction_type_id,
                transaction_currency_id, description, date, date_tz, "order",
                tag_count, encrypted, completed, created_at, updated_at
            )
            SELECT
                1, 1, i,
                CASE WHEN i <= 2 THEN %s ELSE %s END,
                %s,
                CASE
                    WHEN i = 1 THEN 'Opening Checking'
                    WHEN i = 2 THEN 'Opening Savings'
                    ELSE 'Seed Transfer ' || (i - 2)
                END,
                '2026-01-01 00:00:00'::timestamp + (i * interval '1 second'),
                'UTC',
                0, 0, false, true,
                '2026-01-01 00:00:00'::timestamp + (i * interval '1 second'),
                '2026-01-01 00:00:00'::timestamp + (i * interval '1 second')
            FROM generate_series(1, %s) AS i
            """,
            (opening_id, transfer_id, usd_id, total_groups),
        )
        # Opening balances: Checking +100000.00 (from acct 3), Savings +50000.00 (from acct 4).
        db.execute(
            """
            INSERT INTO transactions (
                account_id, transaction_journal_id, transaction_currency_id,
                amount, native_amount, identifier, reconciled, balance_dirty,
                created_at, updated_at
            ) VALUES
                (3, 1, %s, -100000.00, -100000.00, 0, false, true, '2026-01-01 00:00:01', '2026-01-01 00:00:01'),
                (1, 1, %s,  100000.00,  100000.00, 0, false, true, '2026-01-01 00:00:01', '2026-01-01 00:00:01'),
                (4, 2, %s,  -50000.00,  -50000.00, 0, false, true, '2026-01-01 00:00:02', '2026-01-01 00:00:02'),
                (2, 2, %s,   50000.00,   50000.00, 0, false, true, '2026-01-01 00:00:02', '2026-01-01 00:00:02')
            """,
            (usd_id, usd_id, usd_id, usd_id),
        )
        # Historical 1.00 USD transfers from Checking (1) to Savings (2).
        db.execute(
            """
            INSERT INTO transactions (
                account_id, transaction_journal_id, transaction_currency_id,
                amount, native_amount, identifier, reconciled, balance_dirty,
                created_at, updated_at
            )
            SELECT
                leg.account_id,
                j,
                %s,
                leg.amt,
                leg.amt,
                0,
                false,
                true,
                '2026-01-01 00:00:00'::timestamp + (j * interval '1 second'),
                '2026-01-01 00:00:00'::timestamp + (j * interval '1 second')
            FROM generate_series(3, %s) AS j
            CROSS JOIN (VALUES (1, -1.00::numeric), (2, 1.00::numeric)) AS leg(account_id, amt)
            ORDER BY j, leg.account_id
            """,
            (usd_id, total_groups),
        )
        db.commit()


def main() -> None:
    action = sys.argv[1]
    if action == "cleanup":
        cleanup_container(APP_CONTAINER)
        cleanup_container(MIGRATE_CONTAINER)
        return
    env = _guard_env()
    if action == "migrate":
        _migrate(env)
    elif action == "serve":
        _serve(env)
    elif action == "seed":
        _seed(env)
    else:
        raise ValueError(f"Unknown action: {action}")


if __name__ == "__main__":
    main()
