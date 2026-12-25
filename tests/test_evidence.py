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
