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


@pytest.mark.asyncio
async def test_s2_sends_json_body_on_post_warmup_measure_and_capture(monkeypatch):
    import json
    from dbcheck.config.schema import FlowSpec, PostgresConfig, ThresholdsConfig
    from dbcheck.suites import s2_scale_explain as s2

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, req.content))
        if req.method == "POST" and "dual" in req.url.path:
            n = int(req.url.params["limit"])
            return response(n, "items")
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(s2, "async_local_client", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(s2, "snapshot_pg_stat_statements", lambda _: {})
    monkeypatch.setattr(s2, "set_auto_explain_min_duration", lambda *a, **kw: None)
    monkeypatch.setattr(s2, "emit_log_marker", lambda *a, **kw: None)
    monkeypatch.setattr(s2, "read_logs_between_markers", lambda *a, **kw: [])

    payload = {"query": "query Demo { items { id } }", "variables": {"k": 1}}
    flows = [
        FlowSpec(id="post_dual", steps=[FlowStep(id="d", method="POST", path="/dual", body=payload,
                                                 attack={"mode": "dual_limit"})]),
        FlowSpec(id="post_explain", steps=[FlowStep(id="e", method="POST", path="/explain", body=payload,
                                                    attack={"mode": "explain_probe"})]),
        FlowSpec(id="get_explain", steps=[FlowStep(id="g", method="GET", path="/get", body=payload,
                                                   attack={"mode": "explain_probe"})]),
    ]
    await s2.run_s2_scale_explain("http://test", "", PostgresConfig(mode="docker"), "dbcheck_tmp_x",
                                  flows, ThresholdsConfig(), [], probes=[])
    dual_bodies = [json.loads(c) for m, p, c in seen if p == "/dual"]
    explain_bodies = [json.loads(c) for m, p, c in seen if p == "/explain"]
    get_bodies = [c for m, p, c in seen if p == "/get"]
    assert len(dual_bodies) == 6 and all(b == payload for b in dual_bodies)
    assert len(explain_bodies) == 3 and all(b == payload for b in explain_bodies)
    assert len(get_bodies) == 3 and all(c == b"" for c in get_bodies)


def test_dual_limit_rejects_http_200_error_payloads():
    err_only = httpx.Response(200, json={"errors": [{"message": "boom"}]})
    with pytest.raises(RuntimeError, match="errors"):
        _measure_growth(probe(), err_only, err_only, (1, 1))
    partial = httpx.Response(200, json={"data": {"items": [1, 2, 3]}, "errors": [{"message": "partial"}]})
    with pytest.raises(RuntimeError, match="errors"):
        _measure_growth(probe(resultsPath="data.items"), partial, partial, (1, 1))
    # Explicit resultsPath="errors" still measures the list.
    e5 = httpx.Response(200, json={"errors": list(range(5))})
    e10 = httpx.Response(200, json={"errors": list(range(10))})
    assert _measure_growth(probe(resultsPath="errors"), e5, e10, (1, 6)) == (5, 10, 1.0)


@pytest.mark.asyncio
async def test_dual_limit_injects_json_body_limit_path(monkeypatch):
    import json
    from dbcheck.config.schema import FlowSpec, PostgresConfig, ThresholdsConfig
    from dbcheck.suites import s2_scale_explain as s2

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append((str(req.url), body))
        if req.url.path == "/search":
            return response(body["limit"], "results")
        return response(body["variables"]["first"], "results")

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(s2, "async_local_client", lambda **kw: httpx.AsyncClient(transport=transport, **kw))
    monkeypatch.setattr(s2, "snapshot_pg_stat_statements", lambda _: {})
    monkeypatch.setattr(s2, "set_auto_explain_min_duration", lambda *a, **kw: None)
    monkeypatch.setattr(s2, "emit_log_marker", lambda *a, **kw: None)
    monkeypatch.setattr(s2, "read_logs_between_markers", lambda *a, **kw: [])

    flows = [
        FlowSpec(id="flat", steps=[FlowStep(
            id="s", method="POST", path="/search", body={"limit": 10},
            attack={"mode": "dual_limit", "limitBodyPath": "limit", "resultsPath": "results",
                    "smallLimit": 5, "largeLimit": 25},
        )]),
        FlowSpec(id="gql", steps=[FlowStep(
            id="g", method="POST", path="/graphql",
            body={"query": "query { items { id } }", "variables": {"channel": "c", "first": 1}},
            attack={"mode": "dual_limit", "limitBodyPath": "variables.first", "resultsPath": "results",
                    "smallLimit": 5, "largeLimit": 20},
        )]),
    ]
    probes = []
    await s2.run_s2_scale_explain("http://test", "", PostgresConfig(mode="docker"), "dbcheck_tmp_x",
                                  flows, ThresholdsConfig(), [], probes=probes)
    flat_calls = [(u, b) for u, b in seen if u.endswith("/search")]
    gql_calls = [(u, b) for u, b in seen if u.endswith("/graphql")]
    assert len(flat_calls) == 6 and all("limit=" not in u for u, _ in flat_calls)
    assert [b["limit"] for _, b in flat_calls[:3]] == [5, 5, 25]
    assert len(gql_calls) == 6 and all("limit=" not in u for u, _ in gql_calls)
    assert [b["variables"]["first"] for _, b in gql_calls[:3]] == [5, 5, 20]
    assert all(b["variables"]["channel"] == "c" for _, b in gql_calls)
    assert [p["returned"] for p in probes] == [[5, 25], [5, 20]]
