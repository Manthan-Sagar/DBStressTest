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


@pytest.mark.parametrize(("old_class", "flow_class"), [
    ("lost_update", "invariant_violation"),
    ("invariant_violation", "lost_update"),
])
def test_verify_refuses_mismatched_invariant_class(tmp_path, monkeypatch, old_class, flow_class):
    import json
    from dbcheck import cli
    from dbcheck.config.schema import Finding, RunReport

    (tmp_path / "dbcheck.config.json").write_text(json.dumps({
        "app": {"startCommand": "noop"},
    }), encoding="utf-8")
    (tmp_path / "dbcheck.flows.json").write_text(json.dumps({
        "schemaHash": "abc",
        "flows": [{
            "id": "race",
            "steps": [{"id": "s", "method": "POST", "path": "/x",
                       "attack": {"mode": "same_key_burst", "invariantClass": flow_class}}],
            "invariants": [{"id": "inv", "sql": "SELECT 1", "expect": 1}],
        }],
    }), encoding="utf-8")
    runs = tmp_path / ".dbcheck" / "runs"
    runs.mkdir(parents=True)
    fid = f"{old_class}_deadbeef"
    report = RunReport(
        runId="r1", gitSha="123", schemaHash="abc", pgVersion="16",
        scaleRows=1, durationMs=1, summary={"bugs": 1},
        coverage={"tablesHit": 1, "tablesTotal": 1, "routesHit": 1, "routesTotal": 1},
        findings=[Finding(id=fid, finding_class=old_class, suite="s1_concurrency",
                          endpoint="POST /x", trigger="burst", evidence="bad", flow_id="race")],
    )
    (runs / "r1.json").write_text(report.model_dump_json(by_alias=True), encoding="utf-8")

    def fail_if_called(*args, **kwargs):
        raise AssertionError("_execute_suites must not run on mismatched invariantClass")

    monkeypatch.setattr(cli, "_execute_suites", fail_if_called)
    result = CliRunner().invoke(app, ["verify", "--id", fid, "--repo", str(tmp_path)])
    assert result.exit_code == 2
    assert "PASS" not in result.output


def test_verify_refuses_pass_when_burst_probe_did_not_execute(tmp_path, monkeypatch):
    import json
    from dbcheck import cli
    from dbcheck.config.schema import Finding, RunReport

    (tmp_path / "dbcheck.config.json").write_text(json.dumps({
        "app": {"startCommand": "noop"},
    }), encoding="utf-8")
    (tmp_path / "dbcheck.flows.json").write_text(json.dumps({
        "schemaHash": "abc",
        "flows": [{
            "id": "race",
            "steps": [{"id": "s", "method": "POST", "path": "/x",
                       "attack": {"mode": "same_key_burst", "invariantClass": "invariant_violation"}}],
            "invariants": [{"id": "inv", "sql": "SELECT 1", "expect": 1}],
        }],
    }), encoding="utf-8")
    runs = tmp_path / ".dbcheck" / "runs"
    runs.mkdir(parents=True)
    fid = "invariant_violation_deadbeef"
    empty = RunReport(
        runId="r1", gitSha="123", schemaHash="abc", pgVersion="16",
        scaleRows=1, durationMs=1, summary={"bugs": 0},
        coverage={"tablesHit": 1, "tablesTotal": 1, "routesHit": 1, "routesTotal": 1},
    )
    saved = empty.model_copy(update={
        "summary": {"bugs": 1},
        "findings": [Finding(id=fid, finding_class="invariant_violation", suite="s1_concurrency",
                             endpoint="POST /x", trigger="burst", evidence="bad", flow_id="race")],
    })
    (runs / "r1.json").write_text(saved.model_dump_json(by_alias=True), encoding="utf-8")
    monkeypatch.setattr(cli, "_execute_suites", lambda *a, **kw: (empty, None))
    result = CliRunner().invoke(app, ["verify", "--id", fid, "--repo", str(tmp_path)])
    assert result.exit_code == 2
    assert "PASS" not in result.output


def test_convert_pg_params_preserves_like_percent_literals():
    from dbcheck.suites.flow_executor import _convert_pg_params

    stmt, ordered = _convert_pg_params("SELECT count(*) FROM t WHERE code LIKE 'race-%'", [])
    assert stmt == "SELECT count(*) FROM t WHERE code LIKE 'race-%'"
    assert ordered == []

    stmt2, ordered2 = _convert_pg_params(
        "SELECT count(*) FROM t WHERE code LIKE 'race-%' AND tenant_id = $1", [7]
    )
    assert stmt2 == "SELECT count(*) FROM t WHERE code LIKE 'race-%%' AND tenant_id = %s"
    assert ordered2 == [7]


@pytest.mark.asyncio
async def test_deadlock_pair_catches_short_lived_connection_via_pg_stat_database(monkeypatch):
    import random
    from dbcheck.config.schema import FlowSpec
    from dbcheck.suites import s1_concurrency as s1

    counts = iter([0, 1])
    monkeypatch.setattr(s1, "_deadlocks", lambda _dsn: next(counts))
    monkeypatch.setattr(s1, "_session_pids", lambda _dsn: set())
    monkeypatch.setattr(s1, "emit_log_marker", lambda *a, **kw: None)
    monkeypatch.setattr(s1, "log_segment", lambda *a, **kw: "")

    import json
    transport = httpx.MockTransport(lambda req: httpx.Response(500 if json.loads(req.content)["src"] == 1 else 200))
    flow = FlowSpec(
        id="dl",
        steps=[FlowStep(
            id="t", method="POST", path="/transfer", expectStatus=[200, 500],
            attack={"mode": "deadlock_pair", "pairBodyA": {"src": 1}, "pairBodyB": {"src": 2}},
        )],
    )
    async with httpx.AsyncClient(base_url="http://test", transport=transport) as client:
        hit, detail = await s1._deadlock_pair_trial(
            client, "", flow, 0, [], random.Random(1), PostgresConfig(mode="docker")
        )
    assert hit is True
    assert sorted(detail["statuses"]) == [200, 500]


def test_pagination_total_mismatch_flags_discrepancy_and_passes_clean_control(monkeypatch):
    import psycopg
    from dbcheck.suites import pagination as pg

    class _FakeConn:
        def __init__(self, value):
            self.value = value
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return False
        def execute(self, sql, params=None):
            assert params is None
            return type("R", (), {"fetchone": lambda _s: (self.value,)})()

    step = FlowStep(
        id="p", method="GET", path="/items",
        attack={"mode": "pagination", "resultsPath": "results", "totalPath": "total",
                "totalSql": "SELECT count(*) FROM items WHERE name LIKE 'a-%'"},
    )
    monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: _FakeConn(10))
    assert pg._check_total_mismatch(step, "f", step.attack, {"total": 10}, "dsn") is None
    finding = pg._check_total_mismatch(step, "f", step.attack, {"total": 52}, "dsn")
    assert finding is not None and finding.finding_class == "total_mismatch"
    assert "52" in finding.evidence and "10" in finding.evidence
