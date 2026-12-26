"""Hard safety fences enforcing local, disposable database targets only."""

from __future__ import annotations

import psycopg

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
MANAGED_PREFIXES = ("dbcheck_tmp_", "dbcheck_tpl_")
PROTECTED_DBS = frozenset({"postgres", "template0", "template1"})
MARKER_TABLE = "_dbcheck_marker"


class SafetyError(RuntimeError):
    """Raised when an operation violates dbcheck's disposable-DB safety guards."""


def assert_local_host(host: str, allow_remote_disposable: bool = False) -> None:
    normalized = host.strip().lower().strip("[]")
    if allow_remote_disposable:
        return
    if normalized not in LOCAL_HOSTS:
        raise SafetyError(
            f"Refusing non-local PostgreSQL host '{host}'. "
            "dbcheck only targets 127.0.0.1, localhost, or ::1 unless --allow-remote-disposable is set."
        )


def assert_managed_db_name(dbname: str) -> None:
    if dbname in PROTECTED_DBS:
        raise SafetyError(f"Refusing operation on protected database '{dbname}'.")
    if not dbname.startswith(MANAGED_PREFIXES):
        raise SafetyError(
            f"Refusing operation on unmanaged database '{dbname}'. "
            f"Expected prefix in {MANAGED_PREFIXES}."
        )
    if not dbname.replace("_", "").isalnum():
        raise SafetyError(f"Invalid characters in managed database name '{dbname}'.")


def mark_database_sync(conn: psycopg.Connection[object], dbname: str, role: str) -> None:
    assert_managed_db_name(dbname)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            CREATE TABLE IF NOT EXISTS public.{MARKER_TABLE} (
                id integer PRIMARY KEY DEFAULT 1,
                role text NOT NULL,
                created_at timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        cur.execute(
            f"""
            INSERT INTO public.{MARKER_TABLE} (id, role)
            VALUES (1, %s)
            ON CONFLICT (id) DO UPDATE SET role = EXCLUDED.role
            """,
            (role,),
        )
    conn.commit()


def has_marker_sync(admin_dsn_builder, dbname: str) -> bool:
    assert_managed_db_name(dbname)
    dsn = admin_dsn_builder(dbname)
    try:
        with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM pg_catalog.pg_class c
                        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public'
                          AND c.relname = %s
                          AND c.relkind = 'r'
                    )
                    """,
                    (MARKER_TABLE,),
                )
                row = cur.fetchone()
                return bool(row and row[0])
    except psycopg.Error as exc:
        raise SafetyError(
            f"Cannot verify marker for '{dbname}' ({type(exc).__name__}). Refusing operation."
        ) from None
