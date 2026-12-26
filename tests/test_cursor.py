"""Unit tests for the cursor pagination page walker using httpx.MockTransport."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import pytest

from dbcheck.config.schema import FlowStep
from dbcheck.suites.cursor import cursor_pages


def _make_cfg(**overrides: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "cursor_param": "since",
        "cursor_path": "paging.since",
        "limit_param": "limit",
        "page_size": 2,
        "max_pages": 3,
        "results_path": "messages",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _make_step(
    *,
    step_id: str = "list_messages",
    method: str = "GET",
    path: str = "/message",
    expect_status: list[int] | None = None,
) -> FlowStep:
    return FlowStep(
        id=step_id,
        method=method,
        path=path,
        expect_status=[200] if expect_status is None else expect_status,
    )


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url="http://test.local",
        transport=httpx.MockTransport(handler),
    )


def _query_pairs(url: str) -> list[tuple[str, str]]:
    return parse_qsl(urlsplit(url).query, keep_blank_values=True)


@pytest.mark.asyncio
async def test_gotify_cursor_walk_orders_responses_bounds_pages_and_ignores_next_url() -> None:
    pages: dict[str | None, dict[str, Any]] = {
        None: {
            "messages": [{"id": 200}, {"id": 199}],
            "paging": {
                "since": 199,
                "next": "https://evil.example/steal?since=199&limit=999",
            },
        },
        "199": {
            "messages": [{"id": 198}, {"id": 197}],
            "paging": {
                "since": 197,
                "next": "//evil.example/other?since=197",
            },
        },
        "197": {
            "messages": [{"id": 196}, {"id": 195}],
            "paging": {
                "since": 195,
                "next": "/different?since=195",
            },
        },
    }
    seen_requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        assert request.url.host == "test.local"
        assert request.url.path == "/message"
        pairs = dict(_query_pairs(str(request.url)))
        assert pairs["limit"] == "2"
        return httpx.Response(200, json=pages[pairs.get("since")])

    called: list[tuple[str, str]] = []
    headers = {"X-Gotify-Key": "client-token"}
    cfg = _make_cfg(max_pages=3)
    async with _client(handler) as client:
        responses = await cursor_pages(client, _make_step(), "/message", headers, called, cfg)

    assert len(responses) == 3
    assert [[m["id"] for m in r.json()["messages"]] for r in responses] == [
        [200, 199],
        [198, 197],
        [196, 195],
    ]
    assert len(seen_requests) == 3
    assert all(r.headers.get("X-Gotify-Key") == "client-token" for r in seen_requests)
    assert called == [
        ("GET", "/message?limit=2"),
        ("GET", "/message?limit=2&since=199"),
        ("GET", "/message?limit=2&since=197"),
    ]


@pytest.mark.asyncio
async def test_preserves_initial_cursor_repeated_keys_blank_values_and_fragment() -> None:
    cursors = [50, 40, 0]
    idx = 0
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal idx
        seen_urls.append(str(request.url))
        since = cursors[idx]
        idx += 1
        return httpx.Response(200, json={"messages": [{"id": idx}], "paging": {"since": since}})

    resolved = "/message?tag=a&since=60&tag=b&flag=&limit=99#section"
    called: list[tuple[str, str]] = []
    async with _client(handler) as client:
        responses = await cursor_pages(client, _make_step(), resolved, {}, called, _make_cfg(max_pages=5))

    assert len(responses) == 3
    assert [_query_pairs(u) for u in seen_urls] == [
        [("tag", "a"), ("since", "60"), ("tag", "b"), ("flag", ""), ("limit", "2")],
        [("tag", "a"), ("tag", "b"), ("flag", ""), ("limit", "2"), ("since", "50")],
        [("tag", "a"), ("tag", "b"), ("flag", ""), ("limit", "2"), ("since", "40")],
    ]
    assert all(urlsplit(path).fragment == "section" for _, path in called)


@pytest.mark.asyncio
async def test_url_like_string_cursor_stays_encoded_in_query_param() -> None:
    seen_requests: list[httpx.Request] = []
    evil_cursor = "https://evil.example/next?x=1"

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        next_cursor = evil_cursor if len(seen_requests) == 1 else ""
        return httpx.Response(200, json={"messages": [], "paging": {"since": next_cursor}})

    async with _client(handler) as client:
        responses = await cursor_pages(
            client, _make_step(), "/message?tag=a&tag=b", {}, [], _make_cfg(max_pages=3)
        )

    assert len(responses) == 2
    assert seen_requests[1].url.host == "test.local"
    assert seen_requests[1].url.path == "/message"
    assert _query_pairs(str(seen_requests[1].url)) == [
        ("tag", "a"),
        ("tag", "b"),
        ("limit", "2"),
        ("since", evil_cursor),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", [0, 0.0, "", None])
async def test_terminal_cursors_stop_immediately(terminal: Any) -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"messages": [{"id": 1}], "paging": {"since": terminal}})

    async with _client(handler) as client:
        responses = await cursor_pages(
            client, _make_step(), "/message?since=0", {}, [], _make_cfg(max_pages=4)
        )

    assert calls == 1
    assert len(responses) == 1


@pytest.mark.asyncio
async def test_nested_dollar_paths_supported() -> None:
    payloads = [
        {"data": {"messages": [{"id": 10}]}, "meta": {"next_cursor": "tok-1"}},
        {"data": {"messages": [{"id": 9}]}, "meta": {"next_cursor": None}},
    ]
    idx = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal idx
        resp = httpx.Response(200, json=payloads[idx])
        idx += 1
        return resp

    cfg = _make_cfg(
        results_path="$.data.messages",
        cursor_path="$.meta.next_cursor",
        cursor_param="cursor",
        limit_param="per_page",
    )
    called: list[tuple[str, str]] = []
    async with _client(handler) as client:
        responses = await cursor_pages(client, _make_step(), "/items", {}, called, cfg)

    assert len(responses) == 2
    assert called == [
        ("GET", "/items?per_page=2"),
        ("GET", "/items?per_page=2&cursor=tok-1"),
    ]


@pytest.mark.asyncio
async def test_root_list_results_path_passes_results_lookup_before_cursor_lookup() -> None:
    async with _client(lambda _req: httpx.Response(200, json=[{"id": 1}])) as client:
        with pytest.raises(RuntimeError, match="cursor_path 'paging.since' not found"):
            await cursor_pages(
                client, _make_step(), "/message", {}, [], _make_cfg(results_path="$")
            )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("bad_cursor", "match"),
    [
        (True, "must not be boolean"),
        (False, "must not be boolean"),
        ({"id": 1}, "expected scalar cursor"),
        ([1], "expected scalar cursor"),
    ],
)
async def test_non_scalar_and_boolean_cursors_rejected(bad_cursor: Any, match: str) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"messages": [{"id": 1}], "paging": {"since": bad_cursor}})

    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match=match):
            await cursor_pages(client, _make_step(), "/message", {}, [], _make_cfg())


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_json", ['{"messages":[],"paging":{"since":NaN}}', '{"messages":[],"paging":{"since":Infinity}}'])
async def test_non_finite_float_cursors_rejected(raw_json: str) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=raw_json, headers={"content-type": "application/json"})

    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match="expected scalar cursor"):
            await cursor_pages(client, _make_step(), "/message", {}, [], _make_cfg())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("initial_path", "cursors"),
    [
        ("/message?since=50", [50]),
        ("/message?since=50", ["50"]),
        ("/message", [40, 40]),
        ("/message", [40, 30, 40]),
        ("/message", [40, "40"]),
    ],
)
async def test_repeated_cursors_rejected(initial_path: str, cursors: list[Any]) -> None:
    idx = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal idx
        since = cursors[idx]
        idx += 1
        return httpx.Response(200, json={"messages": [{"id": idx}], "paging": {"since": since}})

    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match="repeated cursor"):
            await cursor_pages(client, _make_step(), initial_path, {}, [], _make_cfg(max_pages=4))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "match"),
    [
        (httpx.Response(200, text="<html>err</html>"), "not valid JSON"),
        (httpx.Response(200, json={"messages": []}), "cursor_path 'paging.since' not found"),
        (httpx.Response(200, json={"messages": [], "paging": None}), "cursor_path 'paging.since' not found"),
        (httpx.Response(200, json={"messages": [], "paging": {}}), "cursor_path 'paging.since' not found"),
        (httpx.Response(200, json={"paging": {"since": 0}}), "results_path 'messages' not found"),
        (httpx.Response(200, json={"messages": {}, "paging": {"since": 0}}), "expected list"),
        (httpx.Response(200, json={"messages": None, "paging": {"since": 0}}), "expected list"),
    ],
)
async def test_missing_or_invalid_response_fields_raise(response: httpx.Response, match: str) -> None:
    async with _client(lambda _req: response) as client:
        with pytest.raises(RuntimeError, match=match):
            await cursor_pages(client, _make_step(), "/message", {}, [], _make_cfg())


@pytest.mark.asyncio
async def test_unexpected_status_checked_via_check_status() -> None:
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"messages": [{"id": 1}], "paging": {"since": 1}})
        return httpx.Response(500, text="boom")

    async with _client(handler) as client:
        with pytest.raises(RuntimeError, match=r"expected HTTP \[200\], got 500"):
            await cursor_pages(client, _make_step(), "/message", {}, [], _make_cfg())

    async with _client(lambda _req: httpx.Response(206, json={"messages": [], "paging": {"since": 0}})) as client:
        responses = await cursor_pages(
            client, _make_step(expect_status=[200, 206]), "/message", {}, [], _make_cfg()
        )
    assert [r.status_code for r in responses] == [206]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_path",
    [
        "http://evil.example/message",
        "https://evil.example/message",
        "//evil.example/message",
        "/\\evil.example/message",
        "message",
        "",
    ],
)
async def test_non_relative_paths_rejected(bad_path: str) -> None:
    async with _client(lambda _req: httpx.Response(200, json={"messages": [], "paging": {"since": 0}})) as client:
        with pytest.raises(RuntimeError, match="relative URL"):
            await cursor_pages(client, _make_step(), bad_path, {}, [], _make_cfg())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("step_kwargs", "cfg_overrides", "match"),
    [
        ({"method": "POST"}, {}, "requires GET"),
        ({}, {"cursor_param": ""}, "cannot be blank"),
        ({}, {"limit_param": "   "}, "cannot be blank"),
        ({}, {"cursor_param": "limit", "limit_param": "limit"}, "must differ"),
        ({}, {"page_size": 0}, "page_size"),
        ({}, {"page_size": True}, "page_size"),
        ({}, {"max_pages": 0}, "max_pages"),
        ({}, {"max_pages": False}, "max_pages"),
        ({}, {"cursor_path": ""}, "invalid cursor_path"),
        ({}, {"cursor_path": "$"}, "invalid cursor_path"),
        ({}, {"cursor_path": "$paging"}, "invalid cursor_path"),
        ({}, {"cursor_path": "$."}, "invalid cursor_path"),
        ({}, {"cursor_path": "paging..since"}, "invalid cursor_path"),
        ({}, {"cursor_path": "paging. since"}, "invalid cursor_path"),
        ({}, {"results_path": "data..messages"}, "invalid results_path"),
    ],
)
async def test_invalid_config_and_method_rejected(
    step_kwargs: dict[str, Any],
    cfg_overrides: dict[str, Any],
    match: str,
) -> None:
    async with _client(lambda _req: httpx.Response(200, json={"messages": [], "paging": {"since": 0}})) as client:
        with pytest.raises(RuntimeError, match=match):
            await cursor_pages(
                client, _make_step(**step_kwargs), "/message", {}, [], _make_cfg(**cfg_overrides)
            )
