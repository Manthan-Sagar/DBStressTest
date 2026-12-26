"""Query growth must be measured against actual result counts."""
import httpx
import pytest

from dbcheck.config.schema import FlowStep
from dbcheck.suites.s2_scale_explain import _measure_growth


def probe(**options):
    return FlowStep(id="list", method="GET", path="/recipes",
                    attack={"mode": "dual_limit", **options})


def response(rows, key="items"):
    values = list(range(rows))
    return httpx.Response(200, json={key: values} if key else values)


@pytest.mark.parametrize("key", ["items", "orders", "results", None])
def test_growth_uses_returned_page_size(key):
    assert _measure_growth(probe(), response(5, key), response(12, key), (4, 11)) == (5, 12, 1)


def test_nested_results_and_explicit_wrong_path():
    def nested(n):
        return httpx.Response(200, json={"data": {"results": list(range(n))}})

    assert _measure_growth(probe(resultsPath="data.results"), nested(5), nested(50), (10, 10)) == (5, 50, 0)
    with pytest.raises(RuntimeError, match="resultsPath"):
        _measure_growth(probe(resultsPath="incorrect"), response(5), response(50), (0, 0))


@pytest.mark.parametrize("sizes", [(0, 0), (5, 5), (5, 3), (10, 20), (5, 51)])
def test_ignored_or_unmeasurable_limit_is_inconclusive(sizes):
    with pytest.raises(RuntimeError, match="inconclusive"):
        _measure_growth(probe(), response(sizes[0]), response(sizes[1]), (2, 2))


def test_inconclusive_growth_never_reports_pass(tmp_path):
    from dbcheck.config.schema import RunReport
    from dbcheck.report.packet import build_compact_packet
    report = RunReport(runId="demo", gitSha="123", schemaHash="abc", pgVersion="16",
                       scaleRows=100, durationMs=1, summary={}, metrics={},
                       coverage={"tablesHit": 1, "tablesTotal": 1,
                                 "routesHit": 1, "routesTotal": 1},
                       probes=[{"flow": "recipes", "inconclusive": "ignored limit"}])
    packet = build_compact_packet(report, tmp_path / "demo.json")
    assert packet["status"] == "INCONCLUSIVE"
    assert packet["inconclusive"][0]["flow"] == "recipes"


@pytest.mark.asyncio
async def test_empty_probe_preserves_other_probes_without_reusing_counts(monkeypatch):
    from dbcheck.config.schema import FlowSpec, PostgresConfig, ThresholdsConfig
    from dbcheck.suites import s2_scale_explain as s2
    transport = httpx.MockTransport(lambda r: response(0 if "empty" in r.url.path else int(r.url.params["limit"])))
    monkeypatch.setattr(s2, "async_local_client", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(s2, "snapshot_pg_stat_statements", lambda _: {})
    flows = [FlowSpec(id=k, steps=[probe().model_copy(update={"path": "/" + k})])
             for k in ("empty", "full", "empty_again")]
    probes = []
    await s2.run_s2_scale_explain("http://test", "", PostgresConfig(mode="existing"), "",
                                  flows, ThresholdsConfig(), [], probes=probes)
    assert probes[1]["returned"] == [5, 50]
    for p in (probes[0], probes[2]):
        assert "received 0/0" in p["inconclusive"] and "returned" not in p


def test_truncated_log_gets_one_bounded_retry(monkeypatch):
    from dbcheck.runtime import docker_pg as pg
    calls = []

    def read(name, start, end, tail):
        calls.append(tail)
        return "" if tail == 5000 else 'plan: {"Plan": {"Node Type": "Limit"}}'
    monkeypatch.setattr(pg, "log_segment", read)
    plan, = pg.read_logs_between_markers("local", "start", "end")
    assert calls == [5000, 150000]
    assert plan["Plan"]["Node Type"] == "Limit"
