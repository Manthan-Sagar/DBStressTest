"""Custom seed command execution with strict safety checks and credential redaction."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import psycopg
from psycopg import sql

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime.docker_pg import build_dsn
from dbcheck.runtime.proc_kill import kill_process_tree
from dbcheck.runtime.safety import (
    MARKER_TABLE,
    SafetyError,
    assert_local_host,
    assert_managed_db_name,
    has_marker_sync,
)

SeedTemplate = Literal["scale", "boundary"]

_TEMPLATE_DBS: dict[str, str] = {
    "scale": "dbcheck_tpl_scale",
    "boundary": "dbcheck_tpl_boundary",
}
_MANAGED_DB_ENV: frozenset[str] = frozenset(
    {
        "DATABASE_URL",
        "POSTGRES_URL",
        "PGHOST",
        "PGHOSTADDR",
        "PGPORT",
        "PGDATABASE",
        "PGUSER",
        "PGPASSWORD",
        "PGSERVICE",
    }
)
_DEFAULT_TIMEOUT_MS = 120_000
_OUTPUT_TAIL_CHARS = 500
_URL_PASSWORD_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://[^:\s/@]+:)([^@\s/]+)(@)")
_CONNINFO_PASSWORD_RE = re.compile(r"(\bpassword\s*=\s*)(?:'[^']*'|\"[^\"]*\"|\S+)", re.IGNORECASE)


def _redact(text: str, pg_cfg: PostgresConfig, dbname: str, dsn: str) -> str:
    if not text:
        return text
    out = text
    if dsn:
        user = quote(pg_cfg.user, safe="")
        creds = f"{user}:***" if pg_cfg.password else user
        safe_dsn = f"postgresql://{creds}@{pg_cfg.host}:{pg_cfg.port}/{dbname}"
        out = out.replace(dsn, safe_dsn)
    out = _URL_PASSWORD_RE.sub(r"\1***\3", out)
    out = _CONNINFO_PASSWORD_RE.sub(r"\1***", out)
    if pg_cfg.password:
        # Replace longest form first so URL-encoded secrets are masked before raw substrings.
        secrets = sorted({pg_cfg.password, quote(pg_cfg.password, safe="")}, key=len, reverse=True)
        for secret in secrets:
            out = out.replace(secret, "***")
    return out


def _format_failure_details(
    command: str,
    stdout: str,
    stderr: str,
    pg_cfg: PostgresConfig,
    dbname: str,
    dsn: str,
) -> str:
    safe_cmd = _redact(command, pg_cfg, dbname, dsn)
    safe_out = _redact(stdout, pg_cfg, dbname, dsn)[-_OUTPUT_TAIL_CHARS:]
    safe_err = _redact(stderr, pg_cfg, dbname, dsn)[-_OUTPUT_TAIL_CHARS:]
    return f"{safe_cmd}\nSTDOUT: {safe_out}\nSTDERR: {safe_err}"


def _build_seed_env(
    pg_cfg: PostgresConfig,
    dbname: str,
    dsn: str,
    template: SeedTemplate,
    scale_rows: int,
    prng_seed: int,
) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() not in _MANAGED_DB_ENV}
    env.update(
        {
            "DATABASE_URL": dsn,
            "POSTGRES_URL": dsn,
            "PGHOST": pg_cfg.host,
            "PGPORT": str(pg_cfg.port),
            "PGDATABASE": dbname,
            "PGUSER": pg_cfg.user,
            "PGPASSWORD": pg_cfg.password,
            "DBCHECK_TEMPLATE": template,
            "DBCHECK_SCALE_ROWS": str(scale_rows),
            "DBCHECK_PRNG_SEED": str(prng_seed),
        }
    )
    return env


def _run_seed_command(
    pg_cfg: PostgresConfig,
    dbname: str,
    dsn: str,
    repo_root: Path,
    command: str,
    template: SeedTemplate,
    scale_rows: int,
    prng_seed: int,
    timeout_ms: int,
) -> None:
    env = _build_seed_env(pg_cfg, dbname, dsn, template, scale_rows, prng_seed)
    popen_kwargs: dict[str, object] = {
        "shell": True,
        "cwd": str(repo_root),
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(command, **popen_kwargs)  # type: ignore[arg-type]
    except OSError as exc:
        raise RuntimeError(
            f"Failed to start custom seed command for template '{template}' on '{dbname}': "
            f"{_redact(str(exc), pg_cfg, dbname, dsn)}"
        ) from None

    try:
        stdout, stderr = proc.communicate(timeout=timeout_ms / 1000.0)
    except subprocess.TimeoutExpired:
        kill_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    pipe.close()
            stdout, stderr = "", ""
        details = _format_failure_details(command, stdout or "", stderr or "", pg_cfg, dbname, dsn)
        raise RuntimeError(
            f"Custom seed command timed out after {timeout_ms}ms for template '{template}' "
            f"on '{dbname}': {details}"
        ) from None
    except BaseException:
        kill_process_tree(proc)
        raise

    if proc.returncode != 0:
        details = _format_failure_details(command, stdout or "", stderr or "", pg_cfg, dbname, dsn)
        raise RuntimeError(
            f"Custom seed command failed (exit {proc.returncode}) for template '{template}' "
            f"on '{dbname}': {details}"
        )


def _count_rows_and_analyze(
    pg_cfg: PostgresConfig,
    dbname: str,
    dsn: str,
    template: SeedTemplate,
) -> int:
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT c.relname
                    FROM pg_catalog.pg_class c
                    JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public'
                      AND c.relkind = 'r'
                      AND c.relname <> %s
                    ORDER BY c.relname
                    """,
                    (MARKER_TABLE,),
                )
                tables = [str(row[0]) for row in cur.fetchall()]
                total_rows = 0
                for table_name in tables:
                    cur.execute(
                        sql.SQL("SELECT COUNT(*) FROM {}.{}").format(
                            sql.Identifier("public"),
                            sql.Identifier(table_name),
                        )
                    )
                    row = cur.fetchone()
                    total_rows += int(row[0]) if row else 0
                if total_rows == 0:
                    raise RuntimeError(
                        f"Custom seed command produced 0 public rows (excluding public.{MARKER_TABLE}) "
                        f"on '{dbname}' for template '{template}'."
                    )
                cur.execute("ANALYZE")
                return total_rows
    except psycopg.Error as exc:
        raise RuntimeError(
            f"Failed to verify seeded rows on '{dbname}' for template '{template}': "
            f"{_redact(str(exc), pg_cfg, dbname, dsn)}"
        ) from None


def run_custom_seed(
    pg_cfg: PostgresConfig,
    dbname: str,
    repo_root: Path,
    command: str,
    template: SeedTemplate,
    scale_rows: int,
    prng_seed: int,
    timeout_ms: int = _DEFAULT_TIMEOUT_MS,
) -> int:
    """Run a custom seed command into a marked template DB, verify rows > 0, and ANALYZE."""
    if template not in _TEMPLATE_DBS:
        raise ValueError(f"Invalid seed template '{template}'. Expected 'scale' or 'boundary'.")
    if not command or not command.strip():
        raise ValueError("Custom seed command must be non-empty.")
    if scale_rows < 0:
        raise ValueError(f"scale_rows must be non-negative, got {scale_rows}.")
    if timeout_ms <= 0:
        raise ValueError(f"timeout_ms must be positive, got {timeout_ms}.")

    assert_local_host(pg_cfg.host, pg_cfg.allow_remote_disposable)
    assert_managed_db_name(dbname)
    expected_db = _TEMPLATE_DBS[template]
    if dbname != expected_db:
        raise SafetyError(
            f"Refusing custom seed on '{dbname}' for template '{template}': expected '{expected_db}'."
        )
    if not has_marker_sync(lambda d: build_dsn(pg_cfg, d), dbname):
        raise SafetyError(
            f"Refusing custom seed on '{dbname}': missing public.{MARKER_TABLE} table or database is unreachable."
        )

    dsn = build_dsn(pg_cfg, dbname)
    _run_seed_command(pg_cfg, dbname, dsn, repo_root, command, template, scale_rows, prng_seed, timeout_ms)
    return _count_rows_and_analyze(pg_cfg, dbname, dsn, template)
