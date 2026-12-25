"""Seeded Zipf-skewed bulk COPY generator for realistic scale testing."""

from __future__ import annotations

import bisect
import datetime as dt
import json
import random
import time
from decimal import Decimal
from typing import Any

import psycopg
from faker import Faker
from psycopg import sql

from dbcheck.introspect.pg_catalog import ColumnInfo, SchemaInfo, TableInfo
from dbcheck.seed.check_eval import ColumnDomain, parse_table_checks
from dbcheck.seed.topo import build_seed_plan


class ZipfSampler:
    """Fast O(log N) discrete Zipf sampler with P(rank=i) proportional to 1 / i^skew."""

    def __init__(self, n: int, skew: float, rng: random.Random) -> None:
        self.n = max(1, n)
        self.rng = rng
        # Cap table size to 20k weights for quick startup while keeping full skew on hot IDs.
        limit = min(self.n, 20000)
        weights = [1.0 / ((i + 1) ** skew) for i in range(limit)]
        total = 0.0
        cdf: list[float] = []
        for w in weights:
            total += w
            cdf.append(total)
        self._cdf = cdf
        self._total = total
        self._limit = limit

    def sample_index(self) -> int:
        if self.n <= 1:
            return 0
        target = self.rng.random() * self._total
        idx = bisect.bisect_left(self._cdf, target)
        return min(idx, self.n - 1)


def _single_col_uniques(tbl: TableInfo) -> set[str]:
    uniques: set[str] = set()
    for uq in tbl.unique_sets:
        if len(uq) == 1:
            uniques.add(uq[0])
    if len(tbl.primary_key) == 1:
        uniques.add(tbl.primary_key[0])
    return uniques


def _row_count_for_table(schema: SchemaInfo, tbl: TableInfo, base_rows: int) -> int:
    """Scale table counts purely from FK graph shape without hardcoding table names."""
    has_incoming_fk = any(
        fk.ref_table == tbl.name
        for other in schema.tables.values()
        if other.name != tbl.name
        for fk in other.foreign_keys
    )
    if not tbl.foreign_keys and not has_incoming_fk:
        return min(base_rows, 100)
    if not tbl.foreign_keys:
        return base_rows
    has_unique_fk = any(
        len(fk.columns) == 1 and fk.columns[0] in _single_col_uniques(tbl)
        for fk in tbl.foreign_keys
    )
    if has_unique_fk:
        return base_rows
    return base_rows * 4


def _gen_scale_value(
    col: ColumnInfo,
    row_idx: int,
    is_unique: bool,
    dom: ColumnDomain | None,
    rng: random.Random,
    fake: Faker,
    now_utc: dt.datetime,
) -> Any:
    if dom and dom.allowed_values:
        if is_unique and row_idx < len(dom.allowed_values):
            return dom.allowed_values[row_idx]
        # Slight skew across enum-like statuses (first value heavier, pending/active common).
        if len(dom.allowed_values) >= 2 and rng.random() < 0.08:
            return dom.allowed_values[0]
        return dom.allowed_values[rng.randrange(len(dom.allowed_values))]
    if col.enum_values:
        return col.enum_values[rng.randrange(len(col.enum_values))]

    udt = col.udt_name.lower()
    if udt in ("int2", "int4", "int8"):
        if is_unique:
            return row_idx + 1
        lo = 1
        hi = 100
        if dom and dom.min_value is not None:
            lo = int(dom.min_value if dom.min_inclusive else dom.min_value + 1)
        if dom and dom.max_value is not None:
            hi = int(dom.max_value if dom.max_inclusive else dom.max_value - 1)
        return rng.randint(lo, max(lo, hi))
    if udt == "numeric":
        scale = col.numeric_scale or 2
        step = 10.0 ** (-scale)
        lo = 1.0
        hi = 500.0
        if dom is not None:
            if dom.min_value is not None:
                lo = float(dom.min_value) if dom.min_inclusive else float(dom.min_value) + step
            if dom.max_value is not None:
                hi = float(dom.max_value) if dom.max_inclusive else float(dom.max_value) - step
        val = round(rng.uniform(lo, max(lo + step, hi)), scale)
        return Decimal(f"{val:.{scale}f}")
    if udt == "bool":
        return rng.random() < 0.85
    if udt in ("timestamptz", "timestamp"):
        return now_utc - dt.timedelta(seconds=rng.randint(0, 86400 * 90))
    if udt == "date":
        return (now_utc - dt.timedelta(days=rng.randint(0, 365))).date()
    if udt in ("json", "jsonb"):
        return json.dumps({"seq": row_idx + 1, "hot": row_idx % 10 == 0})
    if udt == "uuid":
        import uuid

        return uuid.UUID(int=row_idx + 1)

    lname = col.name.lower()
    if "email" in lname:
        return f"user_{row_idx + 1}@test.local"
    if "code" in lname:
        return f"CODE{row_idx + 1:05d}" if is_unique else f"PROMO{(row_idx % 50):02d}"
    if "sku" in lname:
        return f"SKU-{rng.randint(1, 500):04d}"
    if "name" in lname:
        # Reuse a small pool of generated names for speed on 20k+ rows.
        return f"User {row_idx + 1}" if is_unique else fake.first_name()
    txt = f"val_{row_idx + 1}"
    if col.max_length is not None and len(txt) > col.max_length:
        txt = txt[: col.max_length]
    return txt


def seed_scale_db(
    dsn: str,
    schema: SchemaInfo,
    rows_per_root: int = 2000,
    zipf_skew: float = 1.2,
    prng_seed: int = 42,
) -> tuple[int, float, list[str]]:
    """Populate scale DB via psycopg COPY with Zipf-skewed FKs. Returns (total_rows, elapsed_ms, warnings)."""
    t0 = time.perf_counter()
    rng = random.Random(prng_seed)
    Faker.seed(prng_seed)
    fake = Faker()
    now_utc = dt.datetime.now(dt.timezone.utc)

    plan = build_seed_plan(schema)
    warnings = list(plan.warnings)
    deferred_map: dict[tuple[str, str], str] = {}
    for dfk in plan.deferred_fks:
        for col in dfk.fk.columns:
            deferred_map[(dfk.table, col)] = dfk.reason

    table_ids: dict[str, list[int]] = {}
    samplers: dict[str, ZipfSampler] = {}
    total_rows = 0

    with psycopg.connect(dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            for tbl_name in plan.order:
                tbl = schema.tables[tbl_name]
                domains, ck_warnings = parse_table_checks([c.definition for c in tbl.checks])
                warnings.extend(ck_warnings)

                uniques = _single_col_uniques(tbl)
                fk_col_map: dict[str, tuple[str, bool]] = {}
                for fk in tbl.foreign_keys:
                    if len(fk.columns) == 1 and len(fk.ref_columns) == 1:
                        fk_col_map[fk.columns[0]] = (fk.ref_table, fk.columns[0] in uniques)

                n_rows = _row_count_for_table(schema, tbl, rows_per_root)
                # Cap unique FK child tables to the referenced parent row count.
                for col_name, (ref_tbl, is_uq_fk) in fk_col_map.items():
                    if (tbl_name, col_name) not in deferred_map and is_uq_fk and ref_tbl in table_ids:
                        n_rows = min(n_rows, len(table_ids[ref_tbl]))

                if n_rows <= 0:
                    table_ids[tbl_name] = []
                    continue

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
                                else:
                                    sampler = samplers[ref_tbl]
                                    row.append(ref_ids[sampler.sample_index()])
                            else:
                                row.append(
                                    _gen_scale_value(
                                        col,
                                        i,
                                        is_unique=(col.name in uniques),
                                        dom=domains.get(col.name),
                                        rng=rng,
                                        fake=fake,
                                        now_utc=now_utc,
                                    )
                                )
                        copy.write_row(row)

                if pk_is_auto_int:
                    table_ids[tbl_name] = list(range(1, n_rows + 1))
                    samplers[tbl_name] = ZipfSampler(n_rows, zipf_skew, rng)
                total_rows += n_rows

            # Pass 2: backfill deferred nullable FKs using set-based UPDATE for speed.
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
                max_ref = max(ref_ids)
                if dfk.reason == "self_reference":
                    cur.execute(
                        sql.SQL("UPDATE {} SET {} = GREATEST(1, {} - 1) WHERE {} > 1").format(
                            sql.Identifier(dfk.table),
                            sql.Identifier(col_name),
                            sql.Identifier(pk_col),
                            sql.Identifier(pk_col),
                        )
                    )
                else:
                    cur.execute(
                        sql.SQL("UPDATE {} SET {} = (({} - 1) %% %s) + 1").format(
                            sql.Identifier(dfk.table),
                            sql.Identifier(col_name),
                            sql.Identifier(pk_col),
                        ),
                        (max_ref,),
                    )

            for tbl_name, ids in table_ids.items():
                if not ids:
                    continue
                pk_col = schema.tables[tbl_name].primary_key[0]
                cur.execute(
                    """
                    SELECT CASE
                        WHEN pg_get_serial_sequence(%s, %s) IS NOT NULL
                        THEN setval(pg_get_serial_sequence(%s, %s), %s, true)
                        ELSE NULL
                    END
                    """,
                    (f"public.{tbl_name}", pk_col, f"public.{tbl_name}", pk_col, max(ids)),
                )
        conn.commit()

    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("VACUUM ANALYZE")

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return total_rows, elapsed_ms, warnings
