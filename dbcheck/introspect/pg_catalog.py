"""Read schema metadata and runtime stats directly from pg_catalog."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any

import psycopg

from dbcheck.runtime.safety import MARKER_TABLE


@dataclass
class ColumnInfo:
    name: str
    data_type: str
    udt_name: str
    not_null: bool
    default: str | None = None
    is_identity: bool = False
    is_serial: bool = False
    max_length: int | None = None
    numeric_precision: int | None = None
    numeric_scale: int | None = None
    enum_values: list[str] = field(default_factory=list)


@dataclass
class ForeignKeyInfo:
    name: str
    columns: list[str]
    ref_table: str
    ref_columns: list[str]
    on_delete: str  # 'a'=no action, 'r'=restrict, 'c'=cascade, 'n'=set null, 'd'=set default


@dataclass
class ConstraintInfo:
    name: str
    contype: str  # p, f, u, c
    columns: list[str]
    definition: str


@dataclass
class IndexInfo:
    name: str
    columns: list[str]
    is_unique: bool
    is_primary: bool
    definition: str


@dataclass
class TableInfo:
    name: str
    schema: str
    columns: list[ColumnInfo] = field(default_factory=list)
    primary_key: list[str] = field(default_factory=list)
    unique_sets: list[list[str]] = field(default_factory=list)
    foreign_keys: list[ForeignKeyInfo] = field(default_factory=list)
    checks: list[ConstraintInfo] = field(default_factory=list)
    indexes: list[IndexInfo] = field(default_factory=list)
    triggers: list[str] = field(default_factory=list)
    est_rows: int = 0


@dataclass
class SchemaInfo:
    tables: dict[str, TableInfo]
    schema_hash: str
    pg_version: str
    lints: list[str] = field(default_factory=list)


def _compute_schema_hash(tables: dict[str, TableInfo]) -> str:
    canonical: list[dict[str, Any]] = []
    for name in sorted(tables):
        tbl = tables[name]
        canonical.append(
            {
                "name": tbl.name,
                "columns": [asdict(c) for c in sorted(tbl.columns, key=lambda c: c.name)],
                "pk": tbl.primary_key,
                "unique": sorted(tbl.unique_sets),
                "fks": [asdict(fk) for fk in sorted(tbl.foreign_keys, key=lambda f: f.name)],
                "checks": [asdict(ck) for ck in sorted(tbl.checks, key=lambda c: c.name)],
                "indexes": [asdict(ix) for ix in sorted(tbl.indexes, key=lambda i: i.name)],
            }
        )
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(payload).hexdigest()}"


def introspect_schema(dsn: str, target_schema: str = "public") -> SchemaInfo:
    """Inspect tables, columns, PK/FK/UNIQUE/CHECK, indexes, and triggers from pg_catalog."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SHOW server_version")
            ver_row = cur.fetchone()
            pg_version = str(ver_row[0]) if ver_row else "unknown"

            # Enum labels map
            cur.execute(
                """
                SELECT t.typname, e.enumlabel
                FROM pg_enum e
                JOIN pg_type t ON t.oid = e.enumtypid
                JOIN pg_namespace n ON n.oid = t.typnamespace
                WHERE n.nspname = %s
                ORDER BY t.typname, e.enumsortorder
                """,
                (target_schema,),
            )
            enums: dict[str, list[str]] = {}
            for typname, label in cur.fetchall():
                enums.setdefault(str(typname), []).append(str(label))

            # Tables
            cur.execute(
                """
                SELECT c.oid, c.relname, COALESCE(s.n_live_tup, 0)
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                LEFT JOIN pg_stat_user_tables s ON s.relid = c.oid
                WHERE n.nspname = %s
                  AND c.relkind = 'r'
                  AND c.relname <> %s
                ORDER BY c.relname
                """,
                (target_schema, MARKER_TABLE),
            )
            table_rows = cur.fetchall()
            tables: dict[str, TableInfo] = {}
            oid_to_name: dict[int, str] = {}
            for oid, relname, est_rows in table_rows:
                name = str(relname)
                oid_to_name[int(oid)] = name
                tables[name] = TableInfo(
                    name=name,
                    schema=target_schema,
                    est_rows=int(est_rows),
                )

            if not tables:
                return SchemaInfo(tables={}, schema_hash=_compute_schema_hash({}), pg_version=pg_version)

            # Build (relid, attnum) -> attname map before reading constraints and indexes.
            attnum_map: dict[tuple[int, int], str] = {}
            cur.execute(
                """
                SELECT a.attrelid, a.attnum, a.attname
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
                """,
                (target_schema,),
            )
            for relid, attnum, attname in cur.fetchall():
                attnum_map[(int(relid), int(attnum))] = str(attname)

            cur.execute(
                """
                SELECT
                    c.relname,
                    a.attname,
                    pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
                    t.typname AS udt_name,
                    a.attnotnull,
                    pg_get_expr(ad.adbin, ad.adrelid) AS column_default,
                    a.attidentity <> '' AS is_identity,
                    isc.character_maximum_length,
                    isc.numeric_precision,
                    isc.numeric_scale
                FROM pg_attribute a
                JOIN pg_class c ON c.oid = a.attrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_type t ON t.oid = a.atttypid
                LEFT JOIN pg_attrdef ad ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
                LEFT JOIN information_schema.columns isc
                    ON isc.table_schema = n.nspname
                   AND isc.table_name = c.relname
                   AND isc.column_name = a.attname
                WHERE n.nspname = %s
                  AND c.relkind = 'r'
                  AND c.relname <> %s
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                ORDER BY c.relname, a.attnum
                """,
                (target_schema, MARKER_TABLE),
            )
            for (
                relname,
                attname,
                data_type,
                udt_name,
                not_null,
                default,
                is_identity,
                max_len,
                num_prec,
                num_scale,
            ) in cur.fetchall():
                default_str = str(default) if default is not None else None
                is_serial = bool(default_str and default_str.startswith("nextval("))
                udt = str(udt_name)
                tables[str(relname)].columns.append(
                    ColumnInfo(
                        name=str(attname),
                        data_type=str(data_type),
                        udt_name=udt,
                        not_null=bool(not_null),
                        default=default_str,
                        is_identity=bool(is_identity),
                        is_serial=is_serial,
                        max_length=int(max_len) if max_len is not None else None,
                        numeric_precision=int(num_prec) if num_prec is not None else None,
                        numeric_scale=int(num_scale) if num_scale is not None else None,
                        enum_values=enums.get(udt, []),
                    )
                )

            # Constraints: PK, FK, UNIQUE, CHECK
            cur.execute(
                """
                SELECT
                    con.conrelid,
                    con.conname,
                    con.contype,
                    con.conkey,
                    con.confrelid,
                    con.confkey,
                    con.confdeltype,
                    pg_get_constraintdef(con.oid) AS def
                FROM pg_constraint con
                JOIN pg_class c ON c.oid = con.conrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s
                  AND c.relkind = 'r'
                  AND c.relname <> %s
                  AND con.contype IN ('p', 'f', 'u', 'c')
                ORDER BY c.relname, con.conname
                """,
                (target_schema, MARKER_TABLE),
            )
            for conrelid, conname, contype, conkey, confrelid, confkey, confdeltype, condef in cur.fetchall():
                tbl_name = oid_to_name.get(int(conrelid))
                if not tbl_name:
                    continue
                tbl = tables[tbl_name]
                cols = [attnum_map[(int(conrelid), int(k))] for k in (conkey or []) if (int(conrelid), int(k)) in attnum_map]
                ctype = str(contype)
                if ctype == "p":
                    tbl.primary_key = cols
                elif ctype == "u":
                    tbl.unique_sets.append(cols)
                elif ctype == "f":
                    ref_name = oid_to_name.get(int(confrelid), "")
                    ref_cols = [
                        attnum_map[(int(confrelid), int(k))]
                        for k in (confkey or [])
                        if (int(confrelid), int(k)) in attnum_map
                    ]
                    if ref_name:
                        tbl.foreign_keys.append(
                            ForeignKeyInfo(
                                name=str(conname),
                                columns=cols,
                                ref_table=ref_name,
                                ref_columns=ref_cols,
                                on_delete=str(confdeltype) if confdeltype else "a",
                            )
                        )
                elif ctype == "c":
                    tbl.checks.append(
                        ConstraintInfo(
                            name=str(conname),
                            contype=ctype,
                            columns=cols,
                            definition=str(condef),
                        )
                    )

            # Indexes
            cur.execute(
                """
                SELECT
                    t.oid AS relid,
                    t.relname,
                    i.relname AS index_name,
                    ix.indkey,
                    ix.indisunique,
                    ix.indisprimary,
                    pg_get_indexdef(i.oid) AS index_def
                FROM pg_index ix
                JOIN pg_class t ON t.oid = ix.indrelid
                JOIN pg_class i ON i.oid = ix.indexrelid
                JOIN pg_namespace n ON n.oid = t.relnamespace
                WHERE n.nspname = %s
                  AND t.relkind = 'r'
                  AND t.relname <> %s
                ORDER BY t.relname, i.relname
                """,
                (target_schema, MARKER_TABLE),
            )
            for relid, relname, index_name, indkey, is_unique, is_primary, index_def in cur.fetchall():
                key_nums = [int(k) for k in str(indkey).split() if int(k) > 0]
                cols = [attnum_map[(int(relid), k)] for k in key_nums if (int(relid), k) in attnum_map]
                tables[str(relname)].indexes.append(
                    IndexInfo(
                        name=str(index_name),
                        columns=cols,
                        is_unique=bool(is_unique),
                        is_primary=bool(is_primary),
                        definition=str(index_def),
                    )
                )

            # Non-internal triggers
            cur.execute(
                """
                SELECT c.relname, tg.tgname
                FROM pg_trigger tg
                JOIN pg_class c ON c.oid = tg.tgrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s
                  AND c.relkind = 'r'
                  AND c.relname <> %s
                  AND NOT tg.tgisinternal
                ORDER BY c.relname, tg.tgname
                """,
                (target_schema, MARKER_TABLE),
            )
            for relname, tgname in cur.fetchall():
                tables[str(relname)].triggers.append(str(tgname))

            # Schema lints (excluded from schema_hash for backward compatibility).
            lints = _compute_schema_lints(cur, target_schema, tables, attnum_map)

    return SchemaInfo(
        tables=tables,
        schema_hash=_compute_schema_hash(tables),
        pg_version=pg_version,
        lints=lints,
    )


def _compute_schema_lints(
    cur: psycopg.Cursor[Any],
    target_schema: str,
    tables: dict[str, TableInfo],
    attnum_map: dict[tuple[int, int], str],
) -> list[str]:
    """Flag common schema risks directly from pg_catalog without hitting HTTP."""
    lints: list[str] = []
    cur.execute("SHOW server_version_num")
    ver_row = cur.fetchone()
    has_nnd = bool(ver_row and int(ver_row[0]) >= 150000)

    nnd_col = "ix.indnullsnotdistinct" if has_nnd else "false"
    cur.execute(
        f"""
        SELECT t.oid, t.relname, i.relname, ix.indkey, {nnd_col}, ix.indpred IS NOT NULL
        FROM pg_index ix
        JOIN pg_class t ON t.oid = ix.indrelid
        JOIN pg_class i ON i.oid = ix.indexrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = %s
          AND t.relkind = 'r'
          AND t.relname <> %s
          AND ix.indisunique
          AND NOT ix.indisprimary
        ORDER BY t.relname, i.relname
        """,
        (target_schema, MARKER_TABLE),
    )
    for relid, relname, idx_name, indkey, nulls_not_distinct, is_partial in cur.fetchall():
        tbl = tables.get(str(relname))
        if not tbl or nulls_not_distinct or is_partial:
            continue
        key_nums = [int(k) for k in str(indkey).split() if int(k) > 0]
        cols = [attnum_map[(int(relid), k)] for k in key_nums if (int(relid), k) in attnum_map]
        col_map = {c.name: c for c in tbl.columns}
        nullable = [c for c in cols if c in col_map and not col_map[c].not_null]
        if nullable:
            lints.append(
                f"UNIQUE_NULLS_DISTINCT: `{relname}.{idx_name}` ({', '.join(cols)}) "
                f"allows duplicate NULLs on ({', '.join(nullable)})"
            )

    for tbl_name in sorted(tables):
        tbl = tables[tbl_name]
        idx_prefixes = [ix.columns for ix in tbl.indexes if ix.columns]
        for fk in tbl.foreign_keys:
            if not fk.columns:
                continue
            if not any(pref[: len(fk.columns)] == fk.columns for pref in idx_prefixes):
                lints.append(
                    f"UNINDEXED_FK: `{tbl_name}` ({', '.join(fk.columns)}) -> "
                    f"`{fk.ref_table}` ({', '.join(fk.ref_columns)})"
                )
    return lints


def snapshot_table_stats(dsn: str, target_schema: str = "public") -> dict[str, dict[str, int]]:
    """Capture cumulative table activity counters from pg_stat_user_tables."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT relname,
                       COALESCE(seq_scan, 0),
                       COALESCE(idx_scan, 0),
                       COALESCE(n_tup_ins, 0),
                       COALESCE(n_tup_upd, 0),
                       COALESCE(n_tup_del, 0)
                FROM pg_stat_user_tables
                WHERE schemaname = %s AND relname <> %s
                """,
                (target_schema, MARKER_TABLE),
            )
            stats: dict[str, dict[str, int]] = {}
            for relname, seq_scan, idx_scan, ins, upd, dele in cur.fetchall():
                stats[str(relname)] = {
                    "seq_scan": int(seq_scan),
                    "idx_scan": int(idx_scan),
                    "n_tup_ins": int(ins),
                    "n_tup_upd": int(upd),
                    "n_tup_del": int(dele),
                }
            return stats


def diff_table_stats(
    before: dict[str, dict[str, int]],
    after: dict[str, dict[str, int]],
) -> dict[str, dict[str, int]]:
    delta: dict[str, dict[str, int]] = {}
    for table, after_vals in after.items():
        before_vals = before.get(table, {})
        diff = {k: after_vals[k] - before_vals.get(k, 0) for k in after_vals}
        if any(v > 0 for v in diff.values()):
            delta[table] = diff
    return delta
