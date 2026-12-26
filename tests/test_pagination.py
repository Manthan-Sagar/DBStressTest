"""Unit tests for the pagination correctness detector using httpx.MockTransport."""

from __future__ import annotations

from dbcheck.config.schema import FlowStep, AttackSpec
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from dbcheck.analyze.fingerprint import make_finding_id
from dbcheck.suites.pagination import check_pagination


def _make_step(
    *,
    step_id: str = "list_bookmarks",
    method: str = "GET",
    path: str = "/api/bookmarks/",
    expect_status: list[int] | None = None,
    **attack_kwargs: Any,
) -> Any:
    attack = AttackSpec(mode="pagination", **attack_kwargs)
    return FlowStep(
        id=step_id,
        method=method,
        path=path,
        expect_status=[200] if expect_status is None else expect_status,
        attack=attack,
    )


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="http://test.local",
        transport=httpx.MockTransport(handler),
    )


def _params(request: httpx.Request) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for k, v in parse_qsl(request.url.query.decode("ascii"), keep_blank_values=True):
        grouped.setdefault(k, []).append(v)
    return grouped


@pytest.mark.asyncio
async def test_clean_disjoint_pages_bounded_requests() -> None:
    dataset = [{"id": i} for i in range(1, 50)]
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        p = _params(request)
        limit = int(p["limit"][0])
        offset = int(p["offset"][0])
        return httpx.Response(200, json={"results": dataset[offset : offset + limit]})

    called: list[tuple[str, str]] = []
    step = _make_step()  # defaults: results, id, page_size=10, max_pages=3, limit, offset
    probes = []
    async with _client(handler) as client:
        findings = await check_pagination(client, step, "bookmarks", "/api/bookmarks/", {}, called,
                                          probes=probes)

    assert findings == []
    assert probes == [{"flow": "bookmarks", "step": "list_bookmarks", "mode": "pagination",
                       "pageLengths": [10, 10, 10], "distinctIds": 30, "duplicateIds": 0, "positionParam": "offset",
                       "uniqueIds": False}]
    assert len(seen) == 3
    assert len(called) == 3
    assert [int(_params(r)["offset"][0]) for r in seen] == [0, 10, 20]
    assert all(int(_params(r)["limit"][0]) == 10 for r in seen)


@pytest.mark.asyncio
async def test_clean_short_final_page_stops_early() -> None:
    dataset = [{"id": i} for i in range(1, 16)]
    seen: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = _params(request)
        limit, offset = int(p["limit"][0]), int(p["offset"][0])
        seen.append(offset)
        return httpx.Response(200, json={"results": dataset[offset : offset + limit]})

    called: list[tuple[str, str]] = []
    step = _make_step(page_size=10, max_pages=5)
    async with _client(handler) as client:
        findings = await check_pagination(client, step, "bookmarks", "/api/bookmarks/", {}, called)

    assert findings == []
    assert seen == [0, 10]


@pytest.mark.asyncio
async def test_confirmed_overlap_emits_stable_finding_and_compact_evidence() -> None:
    # Mirrors Linkding: pages 0 and 1 share 7 IDs (4..10).
    pages = {
        0: [{"id": i} for i in range(1, 11)],
        10: [{"id": i} for i in range(4, 14)],
        20: [{"id": i} for i in range(14, 24)],
    }
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        offset = int(_params(request)["offset"][0])
        return httpx.Response(200, json={"results": pages[offset]})

    called: list[tuple[str, str]] = []
    step = _make_step(page_size=10, max_pages=3)
    async with _client(handler) as client:
        findings = await check_pagination(
            client, step, "bookmarks_page", "/api/bookmarks/", {"Authorization": "Token x"}, called
        )

    assert requests == 6  # 3 pages x 2 sweeps
    assert len(called) == 6
    assert len(findings) == 1
    f = findings[0]
    assert f.id == make_finding_id("pagination_overlap", "GET /api/bookmarks/", "bookmarks_page")
    assert f.finding_class == "pagination_overlap"
    assert f.suite == "s2_scale_explain"
    assert f.status == "CONFIRMED"
    assert f.repro_confirm == "2/2"
    assert f.flow_id == "bookmarks_page"
    assert f.endpoint == "GET /api/bookmarks/"
    assert "7 dup id" in f.evidence
    assert "23/30 unique" in f.evidence
    assert "offset 0&10" in f.evidence
    assert "repeat=2/2 (stable)" in f.evidence
    assert f.metrics["stableRepeat"] is True
    assert f.metrics["duplicateCount"] == 7
    assert f.metrics["sampleIds"] == [4, 5, 6, 7, 8]


@pytest.mark.asyncio
async def test_overlap_with_shifted_repeat_marks_shifted() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        offset = int(_params(request)["offset"][0])
        if calls <= 2:
            data = [1, 2, 3] if offset == 0 else [3, 4, 5]
        else:
            data = [1, 2, 3] if offset == 0 else [2, 3, 4]
        return httpx.Response(200, json={"results": [{"id": i} for i in data]})

    step = _make_step(page_size=3, max_pages=2)
    async with _client(handler) as client:
        findings = await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])

    assert len(findings) == 1
    assert findings[0].status == "FLAKY_RACE"
    assert findings[0].metrics["stableRepeat"] is False
    assert "shifted" in findings[0].evidence


@pytest.mark.asyncio
async def test_unreproduced_overlap_raises_instead_of_passing_or_confirming() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        offset = int(_params(request)["offset"][0])
        if calls <= 2:
            data = [1, 2, 3] if offset == 0 else [3, 4, 5]
        else:
            data = [1, 2, 3] if offset == 0 else [4, 5, 6]
        return httpx.Response(200, json={"results": [{"id": i} for i in data]})

    step = _make_step(page_size=3, max_pages=2)
    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match="did not reproduce"):
            await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])


@pytest.mark.asyncio
async def test_nested_path_custom_params_and_query_preservation() -> None:
    seen_urls: list[str] = []
    seen_headers: list[str] = []
    dataset = [{"uuid": f"u{i}"} for i in range(1, 7)]

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        seen_headers.append(request.headers.get("X-Test", ""))
        p = _params(request)
        assert p["tag"] == ["a", "b"]
        assert p["flag"] == [""]
        take = int(p["take"][0])
        skip = int(p["skip"][0])
        return httpx.Response(200, json={"data": {"items": dataset[skip : skip + take]}})

    step = _make_step(
        path="/api/items",
        results_path="data.items",
        identity="uuid",
        page_size=2,
        max_pages=3,
        limit_param="take",
        offset_param="skip",
    )
    called: list[tuple[str, str]] = []
    resolved = "/api/items?tag=a&take=99&tag=b&flag=&skip=7#section"
    async with _client(handler) as client:
        findings = await check_pagination(client, step, "items", resolved, {"X-Test": "ok"}, called)

    assert findings == []
    assert seen_headers == ["ok", "ok", "ok"]
    assert [parse_qsl(urlsplit(u).query, keep_blank_values=True) for u in seen_urls] == [
        [("tag", "a"), ("tag", "b"), ("flag", ""), ("take", "2"), ("skip", "0")],
        [("tag", "a"), ("tag", "b"), ("flag", ""), ("take", "2"), ("skip", "2")],
        [("tag", "a"), ("tag", "b"), ("flag", ""), ("take", "2"), ("skip", "4")],
    ]
    # httpx strips RFC 3986 fragments on the wire; called_endpoints retains the constructed URL.
    assert all(urlsplit(path).fragment == "section" for _, path in called)


@pytest.mark.asyncio
async def test_root_list_results_path_and_int_vs_str_ids() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(_params(request)["offset"][0])
        items = [{"id": 1}, {"id": 2}] if offset == 0 else [{"id": "1"}, {"id": "2"}]
        return httpx.Response(200, json=items)

    step = _make_step(results_path="$", page_size=2, max_pages=2)
    async with _client(handler) as client:
        findings = await check_pagination(client, step, "root", "/api/bookmarks/", {}, [])

    assert findings == []


@pytest.mark.asyncio
async def test_within_page_duplicates_do_not_report_pagination_overlap() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(_params(request)["offset"][0])
        items = [{"id": 1}, {"id": 1}, {"id": 2}] if offset == 0 else [{"id": 3}, {"id": 4}]
        return httpx.Response(200, json={"results": items})

    step = _make_step(page_size=3, max_pages=2)
    async with _client(handler) as client:
        findings = await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])

    assert findings == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "match"),
    [
        (httpx.Response(401, text="unauthorized"), "expected HTTP \\[200\\], got 401"),
        (httpx.Response(200, text="<html>login</html>"), "not valid JSON"),
        (httpx.Response(200, json={"items": []}), "not found"),
        (httpx.Response(200, json={"results": {"a": 1}}), "expected list"),
        (httpx.Response(200, json={"results": None}), "expected list"),
        (httpx.Response(200, json={"results": ["x"]}), "not an object"),
        (httpx.Response(200, json={"results": [{"other": 1}]}), "missing identity"),
        (httpx.Response(200, json={"results": [{"id": None}]}), "non-scalar identity"),
        (httpx.Response(200, json={"results": [{"id": True}]}), "non-scalar identity"),
        (httpx.Response(200, json={"results": [{"id": {"nested": 1}}]}), "non-scalar identity"),
    ],
)
async def test_malformed_or_rejected_payloads_raise(response: httpx.Response, match: str) -> None:
    step = _make_step(page_size=2, max_pages=2)
    async with _client(lambda _req: response) as client:
        with pytest.raises(RuntimeError, match=match):
            await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])


@pytest.mark.asyncio
async def test_ignored_limit_raises() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"id": i} for i in range(5)]})

    step = _make_step(page_size=2, max_pages=2)
    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match="limit ignored or misconfigured"):
            await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])


@pytest.mark.asyncio
async def test_capped_short_first_page_with_more_rows_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(_params(request)["offset"][0])
        items = [{"id": 1}, {"id": 2}] if offset == 0 else [{"id": 3}, {"id": 4}]
        return httpx.Response(200, json={"results": items})

    step = _make_step(page_size=10, max_pages=2)
    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match="limit ignored or capped"):
            await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])


@pytest.mark.asyncio
async def test_ignored_offset_raises() -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"results": [{"id": 1}, {"id": 2}]})

    step = _make_step(page_size=2, max_pages=2)
    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match="offset ignored or misconfigured"):
            await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "pages",
    [
        {0: [], 3: []},
        {0: [{"id": 1}, {"id": 2}], 3: []},
        {0: [{"id": 1}, {"id": 2}, {"id": 3}], 3: []},
    ],
)
async def test_insufficient_data_raises(pages: dict[int, list[dict[str, int]]]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(_params(request)["offset"][0])
        return httpx.Response(200, json={"results": pages.get(offset, [])})

    step = _make_step(page_size=3, max_pages=3)
    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match="insufficient data"):
            await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step_kwargs", "match"),
    [
        ({"method": "POST"}, "requires GET"),
        ({"page_size": 0}, "page_size"),
        ({"page_size": True}, "page_size"),
        ({"max_pages": 1}, "max_pages"),
        ({"max_pages": False}, "max_pages"),
        ({"limit_param": "p", "offset_param": "p"}, "must differ"),
        ({"results_path": "data..items"}, "results_path"),
        ({"identity": " "}, "identity"),
    ],
)
async def test_invalid_config_raises(step_kwargs: dict[str, Any], match: str) -> None:
    async with _client(lambda _req: httpx.Response(200, json={"results": []})) as client:
        with pytest.raises((ValueError, RuntimeError), match=match):
            step = _make_step(**step_kwargs)
            await check_pagination(client, step, "flow1", "/api/bookmarks/", {}, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [0, 1])
@pytest.mark.parametrize("strict", [False, True])
async def test_numbered_pages_and_opt_in_within_page_duplicates(first, strict):
    seen = []
    def handler(request):
        params = _params(request)
        assert "offset" not in params and params["per_page"] == ["3"]
        assert params["list_id"] == ["5", "7"]
        page = int(params["page"][0])
        seen.append(page)
        ids = [9, 9, 8] if page == first else [7, 6]
        return httpx.Response(200, json={"data": {"results": [{"id": n} for n in ids]}})

    step = _make_step(path="/subscribers?list_id=5&list_id=7&page=99", pageParam="page",
                      pageStart=first, limitParam="per_page", resultsPath="data.results",
                      pageSize=3, uniqueIds=strict)
    async with _client(handler) as client:
        findings = await check_pagination(client, step, "subscribers", step.path, {}, [])
    assert seen == [first, first + 1] * (2 if strict else 1)
    assert len(findings) == int(strict)
    if strict:
        finding, = findings
        assert finding.metrics["pages"] == [first, first + 1]
        assert finding.metrics["duplicateCount"] == 1
        assert "within page" in finding.evidence
        assert "offset" not in finding.trigger


@pytest.mark.asyncio
async def test_cursor_follows_returned_value_on_short_pages():
    seen = []

    def handler(request):
        cursor = int(request.url.params["since"])
        seen.append(cursor)
        ids, nxt = {100: ([99, 80], 80), 80: ([78, 51], 51), 51: ([51, 41], 0)}[cursor]
        return httpx.Response(200, json={"messages": [{"id": n} for n in ids], "paging": {"since": nxt}})

    step = _make_step(path="/message?since=100", cursorParam="since",
                      cursorPath="paging.since", resultsPath="messages", maxPages=10)
    probes = []
    async with _client(handler) as client:
        finding, = await check_pagination(client, step, "messages", step.path, {}, [], probes=probes)
    assert seen == [100, 80, 51] * 2
    assert finding.metrics["pages"] == [1, 2, 3]
    assert finding.metrics["overlapPairs"] == [[2, 3]]
    assert probes[0]["positionParam"] == "since"
