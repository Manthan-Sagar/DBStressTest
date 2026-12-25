"""Unit tests covering safety fences, topological cycle breaking, CHECK parsing, explain, diff."""

from __future__ import annotations

import pytest

from dbcheck.analyze.explain_extract import find_bottlenecks
from dbcheck.analyze.fingerprint import make_finding_id, normalize_sql
from dbcheck.analyze.shrinker import shrink_concurrency
from dbcheck.config.schema import CoverageReport, EndpointMetric, RunReport
from dbcheck.introspect.pg_catalog import ColumnInfo, ForeignKeyInfo, SchemaInfo, TableInfo
from dbcheck.report.diff import diff_reports
from dbcheck.runtime.safety import SafetyError, assert_local_host, assert_managed_db_name
from dbcheck.seed.check_eval import parse_table_checks
from dbcheck.seed.topo import build_seed_plan


def test_safety_fences_block_remote_and_unmanaged() -> None:
    assert_local_host("127.0.0.1")
    assert_local_host("localhost")
    assert_local_host("::1")
    with pytest.raises(SafetyError):
        assert_local_host("prod.db.example.com")
    assert_local_host("staging.internal", allow_remote_disposable=True)

    assert_managed_db_name("dbcheck_tmp_s1")
    assert_managed_db_name("dbcheck_tpl_scale")
    for bad in ("postgres", "template0", "template1", "production", "dbcheck_bad"):
        with pytest.raises(SafetyError):
            assert_managed_db_name(bad)


def test_topo_breaks_nullable_cycle_and_self_fk() -> None:
    schema = SchemaInfo(
        schema_hash="sha256:test",
        pg_version="16.4",
        tables={
            "users": TableInfo(
                name="users",
                schema="public",
                columns=[
                    ColumnInfo("id", "bigint", "int8", True, is_serial=True),
                    ColumnInfo("primary_org_id", "bigint", "int8", False),
                    ColumnInfo("referred_by_id", "bigint", "int8", False),
                ],
                primary_key=["id"],
                foreign_keys=[
                    ForeignKeyInfo("fk_org", ["primary_org_id"], "orgs", ["id"], "n"),
                    ForeignKeyInfo("fk_self", ["referred_by_id"], "users", ["id"], "n"),
                ],
            ),
            "orgs": TableInfo(
                name="orgs",
                schema="public",
                columns=[
                    ColumnInfo("id", "bigint", "int8", True, is_serial=True),
                    ColumnInfo("owner_id", "bigint", "int8", False),
                ],
                primary_key=["id"],
                foreign_keys=[
                    ForeignKeyInfo("fk_owner", ["owner_id"], "users", ["id"], "n"),
                ],
            ),
        },
    )
    plan = build_seed_plan(schema)
    assert set(plan.order) == {"users", "orgs"}
    reasons = {d.reason for d in plan.deferred_fks}
    assert "self_reference" in reasons
    assert "cycle_break" in reasons
    assert plan.warnings == []


def test_check_eval_parses_bounds_and_any_array() -> None:
    domains, warnings = parse_table_checks(
        [
            "CHECK ((discount_pct >= 0) AND (discount_pct <= 100))",
            "CHECK (status = ANY (ARRAY['pending'::text, 'paid'::text]))",
        ]
    )
    assert warnings == []
    assert domains["discount_pct"].min_value == 0.0
    assert domains["discount_pct"].max_value == 100.0
    assert domains["status"].allowed_values == ["pending", "paid"]


def test_fingerprint_and_explain_extract() -> None:
    a = normalize_sql("/*comment*/ SELECT * FROM order_items WHERE order_id = 12")
    b = normalize_sql("SELECT * FROM order_items WHERE order_id = 999")
    assert a == b
    assert make_finding_id("n_plus_one", "GET /api/orders", a) == make_finding_id(
        "n_plus_one", "GET /api/orders", b
    )

    plan = {
        "Query Text": "SELECT * FROM orders WHERE status = 'pending' AND user_id = 1",
        "Plan": {
            "Node Type": "Seq Scan",
            "Relation Name": "orders",
            "Actual Rows": 5,
            "Rows Removed by Filter": 7995,
            "Actual Loops": 1,
            "Shared Hit Blocks": 120,
            "Shared Read Blocks": 0,
            "Temp Read Blocks": 0,
            "Temp Written Blocks": 0,
            "Actual Total Time": 1.8,
        },
    }
    bns = find_bottlenecks(plan, seq_scan_min_rows=5000, rows_removed_ratio_threshold=0.85)
    assert len(bns) == 1
    assert "seq_scan_large_table" in bns[0]["reasons"]
    assert "high_rows_removed_ratio" in bns[0]["reasons"]


@pytest.mark.asyncio
async def test_shrinker_finds_minimal_concurrency() -> None:
    async def trial(n: int) -> tuple[bool, dict[str, int]]:
        return (n >= 2), {"n": n}

    res = await shrink_concurrency(20, trial, confirm_trials=3, min_concurrency=2)
    assert res.minimal_concurrency == 2
    assert res.status == "CONFIRMED"


def test_diff_reports_noise_aware_rules() -> None:
    cov = CoverageReport(tablesHit=1, tablesTotal=1, routesHit=1, routesTotal=1)
    base = RunReport(
        runId="base",
        gitSha="aaa",
        schemaHash="sha256:x",
        pgVersion="16.4",
        scaleRows=1000,
        durationMs=1000,
        coverage=cov,
        summary={"bugs": 0, "flaky": 0, "regressions": 0},
        metrics={
            "GET /api/orders": EndpointMetric(
                p50Ms=2.0, p95Ms=3.0, p99Ms=4.0, queries=2, sharedBlocks=10, topPlanNode="Index Scan"
            )
        },
    )
    noisy = base.model_copy(
        update={
            "run_id": "noisy",
            "metrics": {
                "GET /api/orders": EndpointMetric(
                    p50Ms=3.0, p95Ms=5.0, p99Ms=6.0, queries=2, sharedBlocks=12, topPlanNode="Index Scan"
                )
            },
        }
    )
    assert diff_reports(base, noisy) == []

    regressed = base.model_copy(
        update={
            "run_id": "reg",
            "metrics": {
                "GET /api/orders": EndpointMetric(
                    p50Ms=40.0, p95Ms=60.0, p99Ms=80.0, queries=51, sharedBlocks=100, topPlanNode="Seq Scan"
                )
            },
        }
    )
    kinds = {r["kind"] for r in diff_reports(base, regressed)}
    assert "query_count_regression" in kinds
    assert "plan_regression" in kinds
    assert "p95_latency_regression" in kinds
    assert "shared_blocks_doubled" in kinds
