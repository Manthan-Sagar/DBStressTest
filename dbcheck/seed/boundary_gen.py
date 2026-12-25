"""Adversarial per-type boundary dataset generator (loaded cleanly via COPY)."""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal
from typing import Any

import psycopg
from psycopg import sql

from dbcheck.introspect.pg_catalog import ColumnInfo, SchemaInfo, TableInfo
from dbcheck.seed.check_eval import ColumnDomain, parse_table_checks
from dbcheck.seed.topo import build_seed_plan

TEXT_BOUNDARIES = [
    "",
    "   ",
    "a",
    "😀🔥",
    "' OR 1=1 --",
    "<b>x</b>",
    "Alice@X.com",
    "alice@x.com",
    "café_unicode_é",
]

TS_BOUNDARIES = [
    dt.datetime(1970, 1, 1, 0, 0, 0, tzinfo=dt.timezone.utc),
    dt.datetime(2024, 2, 29, 23, 59, 59, 999999, tzinfo=dt.timezone.utc),
    dt.datetime(2099, 12, 31, 23, 59, 59, tzinfo=dt.timezone.utc),
    dt.datetime(2026, 3, 8, 2, 30, 0, tzinfo=dt.timezone.utc),
]

JSON_BOUNDARIES = [
    "{}",
    "[]",
    "null",
    json.dumps({"a": {"b": {"c": {"d": {"e": {"f": {"g": {"h": 1}}}}}}}}),
    json.dumps({"dot.key": 'quote"val'}),
]


def _clamp_number(val: float, dom: ColumnDomain | None, is_int: bool) -> int | float:
    if dom is not None:
        if dom.min_value is not None:
            floor = dom.min_value if dom.min_inclusive else dom.min_value + (1 if is_int else 0.01)
            if val < floor:
                val = floor
        if dom.max_value is not None:
            ceil = dom.max_value if dom.max_inclusive else dom.max_value - (1 if is_int else 0.01)
            if val > ceil:
                val = ceil
    return int(round(val)) if is_int else round(val, 2)


def _gen_boundary_value(
    col: ColumnInfo,
    row_idx: int,
    is_unique: bool,
    dom: ColumnDomain | None,
) -> Any:
    if dom and dom.allowed_values:
        if is_unique and row_idx < len(dom.allowed_values):
            return dom.allowed_values[row_idx]
        return dom.allowed_values[row_idx % len(dom.allowed_values)]
    if col.enum_values:
        return col.enum_values[row_idx % len(col.enum_values)]

    udt = col.udt_name.lower()
    if udt in ("int2", "int4", "int8"):
        candidates = [0, 1, -1, 42, 32767 if udt == "int2" else 2147483647]
        raw = candidates[row_idx % len(candidates)]
        val = int(_clamp_number(float(raw), dom, is_int=True))
        if is_unique:
            return int(_clamp_number(float(row_idx + 1), dom, is_int=True))
        return val
    if udt == "numeric":
        scale = col.numeric_scale or 2
        step = Decimal(10) ** -scale
        candidates = [Decimal("0.00"), Decimal("0.01"), Decimal("19.99"), Decimal("999.95")]
        base = candidates[row_idx % len(candidates)]
        if dom is not None:
            if dom.min_value is not None:
                min_dec = Decimal(str(dom.min_value))
                floor = min_dec if dom.min_inclusive else (min_dec + step)
                if base < floor:
                    base = floor
            if dom.max_value is not None:
                max_dec = Decimal(str(dom.max_value))
                ceil = max_dec if dom.max_inclusive else (max_dec - step)
                if base > ceil:
                    base = ceil
        return base.quantize(step)
    if udt == "bool":
        return (row_idx % 2) == 0
    if udt in ("timestamptz", "timestamp"):
        return TS_BOUNDARIES[row_idx % len(TS_BOUNDARIES)]
    if udt == "date":
        return TS_BOUNDARIES[row_idx % len(TS_BOUNDARIES)].date()
    if udt in ("json", "jsonb"):
        return JSON_BOUNDARIES[row_idx % len(JSON_BOUNDARIES)]
    if udt == "uuid":
        import uuid

        return uuid.UUID(int=row_idx + 1)
    # Text / varchar
    if "email" in col.name.lower():
        return f"bnd_{row_idx}@test.local"
    base_txt = TEXT_BOUNDARIES[row_idx % len(TEXT_BOUNDARIES)]
    if is_unique:
        base_txt = f"bnd_{row_idx}_{base_txt}" if base_txt else f"bnd_{row_idx}"
    if col.max_length is not None and len(base_txt) > col.max_length:
        base_txt = base_txt[: col.max_length]
    return base_txt


def _single_col_uniques(tbl: TableInfo) -> set[str]:
    uniques: set[str] = set()
    for uq in tbl.unique_sets:
        if len(uq) == 1:
            uniques.add(uq[0])
    if len(tbl.primary_key) == 1:
        uniques.add(tbl.primary_key[0])
    return uniques


def _has_cascade_parent(schema: SchemaInfo, table_name: str) -> bool:
    for other in schema.tables.values():
        for fk in other.foreign_keys:
            if fk.ref_table == table_name and fk.on_delete == "c":
                return True
    return False


def seed_boundary_db(dsn: str, schema: SchemaInfo, base_rows: int = 12, cascade_children: int = 30) -> list[str]:
    """Seed adversarial boundary rows plus at least one parent with 30+ cascade descendants."""
    plan = build_seed_plan(schema)
    warnings = list(plan.warnings)
    deferred_map: dict[tuple[str, str], str] = {}
    for dfk in plan.deferred_fks:
        for col in dfk.fk.columns:
            deferred_map[(dfk.table, col)] = dfk.reason

    table_ids: dict[str, list[int]] = {}

    with psycopg.connect(dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            for tbl_name in plan.order:
                tbl = schema.tables[tbl_name]
                domains, ck_warnings = parse_table_checks([c.definition for c in tbl.checks])
                warnings.extend(ck_warnings)

                # Make tables with cascade children hold enough rows so parent #1 owns 30+ rows.
                n_rows = base_rows
                if any(fk.on_delete == "c" for fk in tbl.foreign_keys):
                    n_rows = max(base_rows, cascade_children)

                uniques = _single_col_uniques(tbl)
                fk_col_map: dict[str, tuple[str, bool]] = {}
                for fk in tbl.foreign_keys:
                    if len(fk.columns) == 1 and len(fk.ref_columns) == 1:
                        fk_col_map[fk.columns[0]] = (fk.ref_table, fk.columns[0] in uniques)

                insert_cols = tbl.columns
                col_names = [c.name for c in insert_cols]
                pk_col = tbl.primary_key[0] if len(tbl.primary_key) == 1 else None
                pk_is_auto_int = bool(
                    pk_col
                    and any(
                        c.name == pk_col and (c.is_serial or c.is_identity) and c.udt_name in ("int2", "int4", "int8")
                        for c in tbl.columns
                    )
                )

                # Respect unique FK ceiling (e.g., 1 wallet per user).
                for col_name, (ref_tbl, is_uq_fk) in fk_col_map.items():
                    if (tbl_name, col_name) not in deferred_map and is_uq_fk and ref_tbl in table_ids:
                        n_rows = min(n_rows, len(table_ids[ref_tbl]))

                if n_rows <= 0:
                    table_ids[tbl_name] = []
                    continue

                copy_stmt = sql.SQL("COPY {} ({}) FROM STDIN").format(
                    sql.Identifier(tbl_name),
                    sql.SQL(", ").join(sql.Identifier(c) for c in col_names),
                )
                with cur.copy(copy_stmt) as copy:
                    for i in range(n_rows):
                        row: list[Any] = []
                        for col in insert_cols:
                            if pk_is_auto_int and col.name == pk_col:
                                row.append(i + 1)
                            elif (tbl_name, col.name) in deferred_map:
                                row.append(None)
                            elif col.name in fk_col_map:
                                ref_tbl, is_uq_fk = fk_col_map[col.name]
                                ref_ids = table_ids.get(ref_tbl, [])
                                if not ref_ids:
                                    row.append(None)
                                elif is_uq_fk:
                                    row.append(ref_ids[i])
                                elif i < cascade_children and _has_cascade_parent(schema, ref_tbl):
                                    # Concentrate cascade rows under parent #1 to guarantee big blast radius.
                                    row.append(ref_ids[0])
                                else:
                                    row.append(ref_ids[i % len(ref_ids)])
                            else:
                                row.append(
                                    _gen_boundary_value(
                                        col,
                                        i,
                                        is_unique=(col.name in uniques),
                                        dom=domains.get(col.name),
                                    )
                                )
                        copy.write_row(row)

                if pk_is_auto_int:
                    table_ids[tbl_name] = list(range(1, n_rows + 1))

            # Pass 2: backfill deferred nullable FKs (cycles & self-references).
            for dfk in plan.deferred_fks:
                if len(dfk.fk.columns) != 1:
                    continue
                col_name = dfk.fk.columns[0]
                ref_tbl = dfk.fk.ref_table
                tbl_ids = table_ids.get(dfk.table, [])
                ref_ids = table_ids.get(ref_tbl, [])
                if not tbl_ids or not ref_ids:
                    continue
                pk_col = schema.tables[dfk.table].primary_key[0]
                for idx, row_id in enumerate(tbl_ids):
                    if dfk.reason == "self_reference" and idx == 0:
                        continue
                    target_id = ref_ids[(idx - 1) % len(ref_ids)] if dfk.reason == "self_reference" else ref_ids[idx % len(ref_ids)]
                    cur.execute(
                        sql.SQL("UPDATE {} SET {} = %s WHERE {} = %s").format(
                            sql.Identifier(dfk.table),
                            sql.Identifier(col_name),
                            sql.Identifier(pk_col),
                        ),
                        (target_id, row_id),
                    )

            # Reset sequences so subsequent app INSERTs never collide with seeded PKs.
            for tbl_name, ids in table_ids.items():
                if not ids:
                    continue
                pk_col = schema.tables[tbl_name].primary_key[0]
                cur.execute(
                    "SELECT setval(pg_get_serial_sequence(%s, %s), %s, true)",
                    (f"public.{tbl_name}", pk_col, max(ids)),
                )
        conn.commit()

    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("VACUUM ANALYZE")
    return warnings
