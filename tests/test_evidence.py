"""Negative controls for false positives and false passes."""

from pathlib import Path

import httpx
import psycopg
import pytest
from typer.testing import CliRunner

from dbcheck.analyze.shrinker import shrink_concurrency
from dbcheck.cli import app
from dbcheck.config.schema import AppConfig, FlowStep, PostgresConfig
from dbcheck.runtime.app_runner import start_app
from dbcheck.suites.flow_executor import check_status
from dbcheck.suites.s1_concurrency import _logged_deadlock
from dbcheck.suites.s3_pool_locks import ActivityObserver


@pytest.mark.asyncio
async def test_shrinker_retains_confirmed_size_and_counts_real_trials():
    calls = {}

    async def trial(n):
        calls[n] = calls.get(n, 0) + 1
        return n >= 3 or calls[n] == 1, {}

    result = await shrink_concurrency(4, trial)
    assert result.minimal_concurrency == 3
    assert result.repro_hits == result.repro_trials == calls[3] == 3


def test_deadlock_requires_server_error_from_target_session():
    line = "2026-12-25 UTC [123] ERROR:  deadlock detected\n"
    assert _logged_deadlock(line, {123})
    assert not _logged_deadlock(line, {456})
    assert not _logged_deadlock("HTTP 500: Internal Server Error", {123})
    assert not _logged_deadlock("[123] ERROR:  serialization failure", {123})


@pytest.mark.parametrize("args", [
    ["verify", "--id", "lost_update_unknown"],
    ["run", "--suites", "s2,typo"],
    ["run", "--suites", ""],
])
def test_cli_refuses_unverifiable_requests(args):
    demo = Path(__file__).resolve().parents[1] / "demo-app"
    result = CliRunner().invoke(app, [*args, "--repo", str(demo)])
    assert result.exit_code == 2
    assert "PASS" not in result.output


def test_rejected_probe_cannot_pass():
    step = FlowStep(id="orders", method="GET", path="/orders")
    with pytest.raises(RuntimeError, match="401"):
        check_status(step, httpx.Response(401))


def test_no_absolute_flow_urls():
    with pytest.raises(ValueError):
        FlowStep(id="orders", method="GET", path="https://example.org/orders")


def test_config_cannot_redirect_managed_db(tmp_path):
    cfg = AppConfig(startCommand="noop", env={"database_url": "other"})
    with pytest.raises(ValueError, match="cannot override"):
        start_app(cfg, PostgresConfig(), "dbcheck_tmp_test", tmp_path)


def test_observer_failure_is_visible(monkeypatch):
    def fail(*args, **kwargs):
        raise psycopg.OperationalError("test failure")

    monkeypatch.setattr(psycopg, "connect", fail)
    observer = ActivityObserver("unused", "test")
    observer.start()
    with pytest.raises(RuntimeError, match="observer failed"):
        observer.stop()

@pytest.mark.parametrize(("node", "expected"), [
    ("Bitmap Heap Scan", "high_filter_rejection"),
    ("Index Scan", "high_filter_rejection"),
    ("Seq Scan", "seq_scan_missing_index"),
])
def test_filtering_keeps_the_actual_scan_type(node, expected):
    from dbcheck.config.schema import ThresholdsConfig
    from dbcheck.suites.s2_scale_explain import _collect_plan_findings

    plans = [{"Query Text": "SELECT id FROM bookmarks WHERE archived", "Plan": {
        "Node Type": node, "Relation Name": "bookmarks", "Actual Rows": 199,
        "Rows Removed by Filter": 19801, "Actual Loops": 1,
    }}]
    findings = []
    _collect_plan_findings(findings, plans, "GET /archive/", "GET /archive/", "archived",
                           ThresholdsConfig(), None)
    assert [f.finding_class for f in findings] == [expected]
    assert findings[0].plan_node["node_type"] == node


def test_large_nonselective_scan_does_not_prove_missing_index():
    from dbcheck.analyze.explain_extract import find_bottlenecks

    doc = {"Plan": {"Node Type": "Seq Scan", "Relation Name": "entries",
                    "Actual Rows": 20001, "Rows Removed by Filter": 39999}}
    assert not find_bottlenecks(doc)
    assert find_bottlenecks(doc, rows_removed_ratio_threshold=0.6)
    tiny = {"Plan": {"Node Type": "Seq Scan", "Relation Name": "tags",
                     "Actual Rows": 1, "Rows Removed by Filter": 119}}
    assert not find_bottlenecks(tiny)
    assert find_bottlenecks(tiny, seq_scan_min_rows=100)


def test_temp_io_is_attributed_to_writer_not_parent():
    from dbcheck.analyze.explain_extract import find_bottlenecks, summarize_top_node

    def node(kind, writes, *children):
        return {"Node Type": kind, "Temp Written Blocks": writes, "Plans": children}

    window = node("WindowAgg", 1951, node("Index Scan", 0))
    doc = {"Plan": node("Limit", 1951, node("Sort", 1951, window))}
    culprit, = find_bottlenecks(doc)
    assert culprit["node_type"] == "WindowAgg"
    assert culprit["own_temp_written_blocks"] == 1951
    assert summarize_top_node(doc)[2] == 1951
    doc = {"Plan": node("Sort", 2100, window)}
    assert [n["own_temp_written_blocks"] for n in find_bottlenecks(doc)] == [1951, 149]


def test_unmeasured_query_metrics_are_null():
    from dbcheck.config.schema import EndpointMetric

    m = EndpointMetric(p50Ms=1, p95Ms=2, p99Ms=3)
    assert m.queries is m.shared_blocks is m.temp_written_blocks is None


def test_startup_work_separates_repeated_sql_from_transaction_control():
    from dbcheck.suites.flow_executor import startup_probe

    def stat(sql, n):
        return dict(query=sql, calls=n, total_exec_time=0, shared_blocks=0, temp_blks_written=0)

    sql = 'UPDATE "applications" SET token = $1'
    result = startup_probe("s2", {1: stat(sql, 5)}, {
        1: stat(sql, 2006), 2: stat("BEGIN", 2001), 3: stat("select * from plugin_confs", 2001),
        4: stat("select * from pg_class", 300), 5: stat("select * from other", 99)})
    assert result["repeated"] == [
        {"operation": "UPDATE", "relation": "applications", "calls": 2001},
        {"operation": "SELECT", "relation": "plugin_confs", "calls": 2001}]
    assert "token" not in str(result)
