"""Disposable template DB management and fast CREATE DATABASE ... WITH TEMPLATE cloning."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

import psycopg
from psycopg import sql

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime.docker_pg import build_dsn
from dbcheck.runtime.safety import (
    SafetyError,
    assert_local_host,
    assert_managed_db_name,
    has_marker_sync,
    mark_database_sync,
)


def _terminate_connections(conn: psycopg.Connection[object], dbname: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT pg_terminate_backend(pid)
            FROM pg_stat_activity
            WHERE datname = %s AND pid <> pg_backend_pid()
            """,
            (dbname,),
        )


def _db_exists(conn: psycopg.Connection[object], dbname: str) -> tuple[bool, bool]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT datistemplate FROM pg_database WHERE datname = %s",
            (dbname,),
        )
        row = cur.fetchone()
        if row is None:
            return False, False
        return True, bool(row[0])


def create_managed_db(
    cfg: PostgresConfig,
    dbname: str,
    role: str = "tmp",
    template: str | None = None,
) -> float:
    """Create a managed DB (optionally cloned from a frozen template). Returns elapsed ms."""
    assert_local_host(cfg.host, cfg.allow_remote_disposable)
    assert_managed_db_name(dbname)
    if template is not None:
        assert_managed_db_name(template)

    t0 = time.perf_counter()
    with psycopg.connect(build_dsn(cfg, "postgres"), autocommit=True) as conn:
        if template is not None:
            _terminate_connections(conn, template)
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL("CREATE DATABASE {} WITH TEMPLATE {}").format(
                        sql.Identifier(dbname), sql.Identifier(template)
                    )
                )
        else:
            with conn.cursor() as cur:
                cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))

    # Mark fresh DBs immediately and enable configured extensions.
    if template is None:
        with psycopg.connect(build_dsn(cfg, dbname), autocommit=False) as db_conn:
            mark_database_sync(db_conn, dbname, role)
            with db_conn.cursor() as cur:
                for ext in cfg.extensions:
                    cur.execute(
                        sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(sql.Identifier(ext))
                    )
            db_conn.commit()
    return (time.perf_counter() - t0) * 1000.0


def freeze_template(cfg: PostgresConfig, dbname: str) -> None:
    """Mark a template DB read-only/unconnectable so cloning never hits active sessions."""
    assert_local_host(cfg.host, cfg.allow_remote_disposable)
    assert_managed_db_name(dbname)
    with psycopg.connect(build_dsn(cfg, "postgres"), autocommit=True) as conn:
        _terminate_connections(conn, dbname)
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL("ALTER DATABASE {} WITH IS_TEMPLATE true ALLOW_CONNECTIONS false").format(
                    sql.Identifier(dbname)
                )
            )


def drop_managed_db(cfg: PostgresConfig, dbname: str) -> bool:
    """Drop a managed DB only after verifying prefix and public._dbcheck_marker."""
    assert_local_host(cfg.host, cfg.allow_remote_disposable)
    assert_managed_db_name(dbname)

    with psycopg.connect(build_dsn(cfg, "postgres"), autocommit=True) as conn:
        exists, is_tpl = _db_exists(conn, dbname)
        if not exists:
            return False
        if is_tpl:
            with conn.cursor() as cur:
                cur.execute(
                    sql.SQL(
                        "ALTER DATABASE {} WITH IS_TEMPLATE false ALLOW_CONNECTIONS true"
                    ).format(sql.Identifier(dbname))
                )
        if not has_marker_sync(lambda d: build_dsn(cfg, d), dbname):
            if is_tpl:
                with conn.cursor() as cur:
                    cur.execute(
                        sql.SQL(
                            "ALTER DATABASE {} WITH IS_TEMPLATE true ALLOW_CONNECTIONS false"
                        ).format(sql.Identifier(dbname))
                    )
            raise SafetyError(
                f"Refusing DROP DATABASE '{dbname}': missing public._dbcheck_marker table."
            )
        _terminate_connections(conn, dbname)
        with conn.cursor() as cur:
            cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(dbname)))
    return True


def list_managed_dbs(cfg: PostgresConfig) -> list[str]:
    assert_local_host(cfg.host, cfg.allow_remote_disposable)
    with psycopg.connect(build_dsn(cfg, "postgres"), autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT datname
                FROM pg_database
                WHERE datname LIKE 'dbcheck_tmp_%' OR datname LIKE 'dbcheck_tpl_%'
                ORDER BY datname
                """
            )
            return [str(r[0]) for r in cur.fetchall()]


def cleanup_managed_dbs(cfg: PostgresConfig, include_templates: bool = False) -> list[str]:
    dropped: list[str] = []
    for name in list_managed_dbs(cfg):
        if name.startswith("dbcheck_tpl_") and not include_templates:
            continue
        if drop_managed_db(cfg, name):
            dropped.append(name)
    return dropped


def apply_sql_migrations(cfg: PostgresConfig, dbname: str, sql_dir: Path) -> list[str]:
    """Apply sorted *.sql migration files inside a transaction per file."""
    assert_local_host(cfg.host, cfg.allow_remote_disposable)
    assert_managed_db_name(dbname)
    if not sql_dir.is_dir():
        raise FileNotFoundError(f"Migrations directory not found: {sql_dir}")
    files = sorted(sql_dir.glob("*.sql"))
    applied: list[str] = []
    with psycopg.connect(build_dsn(cfg, dbname), autocommit=False) as conn:
        for file_path in files:
            content = file_path.read_text(encoding="utf-8")
            if not content.strip():
                continue
            with conn.cursor() as cur:
                cur.execute(content)
            conn.commit()
            applied.append(file_path.name)
    return applied


def run_migration_command(
    cfg: PostgresConfig,
    dbname: str,
    command: str,
    repo_root: Path,
    timeout_ms: int = 30000,
) -> None:
    assert_local_host(cfg.host, cfg.allow_remote_disposable)
    assert_managed_db_name(dbname)
    import os

    env = os.environ.copy()
    dsn = build_dsn(cfg, dbname)
    env.update(
        {
            "DATABASE_URL": dsn,
            "POSTGRES_URL": dsn,
            "PGHOST": cfg.host,
            "PGPORT": str(cfg.port),
            "PGDATABASE": dbname,
            "PGUSER": cfg.user,
            "PGPASSWORD": cfg.password,
        }
    )
    res = subprocess.run(
        command,
        shell=True,
        cwd=str(repo_root),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_ms / 1000.0,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(
            f"Migration command failed ({res.returncode}): {command}\n"
            f"STDOUT: {res.stdout[-500:]}\nSTDERR: {res.stderr[-500:]}"
        )


def apply_migrations(
    cfg: PostgresConfig,
    dbname: str,
    repo_root: Path,
    sql_dir: str | None = None,
    command: str | None = None,
    timeout_ms: int = 30000,
) -> None:
    if command:
        run_migration_command(cfg, dbname, command, repo_root, timeout_ms=timeout_ms)
    elif sql_dir:
        apply_sql_migrations(cfg, dbname, repo_root / sql_dir)
    else:
        for candidate in ("migrations", "db/migrations", "demo-app/migrations"):
            cand_path = repo_root / candidate
            if cand_path.is_dir() and any(cand_path.glob("*.sql")):
                apply_sql_migrations(cfg, dbname, cand_path)
                return
        raise FileNotFoundError(
            f"No migrations found under {repo_root}. Set migrations.sqlDir or migrations.command."
        )
