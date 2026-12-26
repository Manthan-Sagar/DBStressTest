"""Unit tests for v2 detector upgrades on feat/v2-detectors."""
from __future__ import annotations

import json

import httpx
import psycopg
import pytest

from dbcheck.config.schema import FlowSpec, FlowStep, PostgresConfig, ThresholdsConfig
from dbcheck.introspect.init_brief import render_init_brief
from dbcheck.introspect.pg_catalog import SchemaInfo
from dbcheck.introspect.routes import discover_routes
from dbcheck.runtime.docker_pg import read_logs_between_markers
from dbcheck.suites import pagination as pg_suite
from dbcheck.suites import s2_scale_explain as s2


@pytest.mark.asyncio
async def test_post_body_cursor_and_page_pagination():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append((req.url.path, body))
        if req.url.path == "/gql":
            after = body["variables"].get("after")
            if after is None:
                return httpx.Response(200, json={"results": [{"id": 1}, {"id": 2}], "next": "c2"})
            return httpx.Response(200, json={"results": [{"id": 3}, {"id": 4}], "next": None})
        page = body["page"]
        items = [{"id": 1}, {"id": 2}] if page == 1 else [{"id": 3}, {"id": 4}]
        return httpx.Response(200, json={"results": items})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(base_url="http://test", transport=transport) as client:
        gql = FlowStep(
            id="g", method="POST", path="/gql",
            body={"query": "q", "variables": {"channel": "main"}},
            attack={
                "mode": "pagination", "cursorBodyPath": "variables.after",
                "cursorPath": "next", "limitBodyPath": "variables.first",
                "resultsPath": "results", "identity": "id", "uniqueIds": True,
                "pageSize": 2, "maxPages": 3,
            },
        )
        assert await pg_suite.check_pagination(client, gql, "gql", "/gql", {}, [], base_body=gql.body) == []

        rpc = FlowStep(
            id="r", method="POST", path="/rpc",
            body={"filter": "all"},
            attack={
                "mode": "pagination", "pageBodyPath": "page",
                "limitBodyPath": "limit", "resultsPath": "results",
                "identity": "id", "uniqueIds": True, "pageSize": 2, "maxPages": 2,
            },
        )
        assert await pg_suite.check_pagination(client, rpc, "rpc", "/rpc", {}, [], base_body=rpc.body) == []

    gql_calls = [b["variables"] for p, b in seen if p == "/gql"]
    assert gql_calls == [{"channel": "main", "first": 2}, {"channel": "main", "first": 2, "after": "c2"}]
    rpc_calls = [b for p, b in seen if p == "/rpc"]
    assert rpc_calls == [{"filter": "all", "limit": 2, "page": 1}, {"filter": "all", "limit": 2, "page": 2}]


def test_expected_ids_sql_catches_skips_leaks_and_order(monkeypatch):
    class _FakeConn:
        def __init__(self, rows):
            self.rows = rows
        def __enter__(self):
            return self
        def __exit__(self, *_a):
            return False
        def execute(self, sql, params=None):
            assert params is None
            return type("R", (), {"fetchall": lambda _s: self.rows})()

    step = FlowStep(
        id="p", method="GET", path="/items",
        attack={"mode": "pagination", "resultsPath": "results", "expectedIdsSql": "SELECT id FROM items"},
    )
    sweep = pg_suite._SweepResult(
        pages=[(0, [(("int", 1), 1), (("int", 3), 3)])],
        overlap_pairs=[], duplicate_ids=[], total_positions=2, distinct_ids=2,
    )
    monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: _FakeConn([(1,), (2,), (3,)]))
    f = pg_suite._check_expected_ids(step, "f1", step.attack, sweep, "dsn")
    assert f is not None and f.finding_class == "pagination_mismatch"
    assert f.metrics["missingCount"] == 1 and f.metrics["extraCount"] == 1

    monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: _FakeConn([(1,), (3,)]))
    assert pg_suite._check_expected_ids(step, "f1", step.attack, sweep, "dsn") is None

    monkeypatch.setattr(psycopg, "connect", lambda *a, **kw: _FakeConn([(3,), (1,)]))
    f_ord = pg_suite._check_expected_ids(step, "f1", step.attack, sweep, "dsn")
    assert f_ord is not None and f_ord.metrics["orderOnly"] is True


def test_local_log_file_plan_extraction(tmp_path):
    log = tmp_path / "pg.log"
    log.write_text(
        "LOG:  dbcheck_marker:s1\n"
        "LOG:  duration: 1.25 ms  plan:\n"
        '\t{"Plan": {"Node Type": "Seq Scan"}}\n'
        "LOG:  dbcheck_marker:e1\n",
        encoding="utf-8",
    )
    plans = read_logs_between_markers("unused", "s1", "e1", log_file=str(log))
    assert len(plans) == 1 and plans[0]["Plan"]["Node Type"] == "Seq Scan"
    assert plans[0]["DurationMs"] == 1.25


def test_openapi_file_and_nested_docs_discovery(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "openapi.json").write_text(json.dumps({"paths": {"/items": {"get": {}}}}), encoding="utf-8")
    custom = tmp_path / "custom_spec.json"
    custom.write_text(json.dumps({"paths": {"/orders": {"post": {}}}}), encoding="utf-8")
    found = [(r.method, r.path) for r in discover_routes(tmp_path, openapi_file="custom_spec.json")]
    assert ("GET", "/items") in found and ("POST", "/orders") in found


def test_init_brief_renders_schema_lints():
    schema = SchemaInfo(tables={}, schema_hash="sha256:x", pg_version="16.16",
                        lints=["UNIQUE_NULLS_DISTINCT: `short_urls.u` (code, domain_id) allows duplicate NULLs on (domain_id)"])
    md = render_init_brief(schema, [])
    assert "## Schema Lints" in md and "UNIQUE_NULLS_DISTINCT" in md


@pytest.mark.asyncio
async def test_dual_limit_uses_generic_explain_fallback_when_logs_empty(monkeypatch):
    def handler(req: httpx.Request) -> httpx.Response:
        n = int(req.url.params["limit"])
        return httpx.Response(200, json={"items": list(range(n))})

    calls = iter([{}, {1: {"calls": 1, "total_exec_time": 1.0, "shared_blocks": 5, "temp_blks_written": 0, "query": "SELECT 1"}},
                  {}, {1: {"calls": 10, "total_exec_time": 5.0, "shared_blocks": 50, "temp_blks_written": 0, "query": "SELECT * FROM items"}}])
    monkeypatch.setattr(s2, "async_local_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(s2, "snapshot_pg_stat_statements", lambda _: next(calls))
    monkeypatch.setattr(s2, "set_auto_explain_min_duration", lambda *a, **kw: None)
    monkeypatch.setattr(s2, "emit_log_marker", lambda *a, **kw: None)
    monkeypatch.setattr(s2, "read_logs_between_markers", lambda *a, **kw: [])
    monkeypatch.setattr(
        s2, "explain_generic_queries",
        lambda dsn, pq: [{"Query Text": pq[0]["query"], "Plan": {"Node Type": "Seq Scan", "Actual Rows": 10, "Rows Removed by Filter": 0, "Shared Hit Blocks": 5, "Shared Read Blocks": 0}}],
    )
    probes = []
    flows = [FlowSpec(id="f", steps=[FlowStep(id="s", method="GET", path="/items", attack={"mode": "dual_limit"})])]
    await s2.run_s2_scale_explain("http://test", "dsn", PostgresConfig(mode="docker"), "dbcheck_tmp_x",
                                  flows, ThresholdsConfig(), [], probes=probes)
    assert probes[0]["planSource"] == "generic_explain"
    assert probes[0]["plans"] == 1
    assert probes[0]["topQueries"][0]["calls"] == 10
