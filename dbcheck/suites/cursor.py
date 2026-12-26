"""Cursor pagination page walker for keyset and token-based GET endpoints."""

from __future__ import annotations

import math
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlsplit

import httpx

from dbcheck.config.schema import FlowStep
from dbcheck.suites.flow_executor import check_status, set_query_param


class CursorConfig(Protocol):
    cursor_param: str
    cursor_path: str
    limit_param: str
    page_size: int
    max_pages: int
    results_path: str


def _validate_relative_path(step_id: str, path: str) -> None:
    if not isinstance(path, str) or not path.startswith("/") or path.startswith(("//", "/\\")):
        raise RuntimeError(f"{step_id}: cursor path must be a relative URL starting with '/'")
    parts = urlsplit(path)
    if parts.scheme or parts.netloc:
        raise RuntimeError(f"{step_id}: cursor path must not include scheme or host")


def _parse_json_path(step_id: str, path: str, label: str, *, allow_root: bool) -> list[str]:
    if not isinstance(path, str) or not path.strip():
        raise RuntimeError(f"{step_id}: invalid {label}")
    if path == "$":
        if allow_root:
            return []
        raise RuntimeError(f"{step_id}: invalid {label}")
    if path.startswith("$."):
        body = path[2:]
    elif path.startswith("$"):
        raise RuntimeError(f"{step_id}: invalid {label}")
    else:
        body = path
    segments = body.split(".")
    if any(not seg or seg != seg.strip() or any(ch.isspace() for ch in seg) for seg in segments):
        raise RuntimeError(f"{step_id}: invalid {label}")
    return segments


def _validate_config(step: FlowStep, cfg: CursorConfig) -> tuple[list[str], list[str]]:
    if step.method != "GET":
        raise RuntimeError(f"{step.id}: cursor pagination requires GET")
    if (
        not isinstance(cfg.cursor_param, str)
        or not cfg.cursor_param.strip()
        or not isinstance(cfg.limit_param, str)
        or not cfg.limit_param.strip()
    ):
        raise RuntimeError(f"{step.id}: cursor_param and limit_param cannot be blank")
    if cfg.cursor_param == cfg.limit_param:
        raise RuntimeError(f"{step.id}: limit_param and cursor_param must differ")
    if isinstance(cfg.page_size, bool) or not isinstance(cfg.page_size, int) or cfg.page_size < 1:
        raise RuntimeError(f"{step.id}: page_size must be a positive integer")
    if isinstance(cfg.max_pages, bool) or not isinstance(cfg.max_pages, int) or cfg.max_pages < 1:
        raise RuntimeError(f"{step.id}: max_pages must be a positive integer")
    results_segs = _parse_json_path(step.id, cfg.results_path, "results_path", allow_root=True)
    cursor_segs = _parse_json_path(step.id, cfg.cursor_path, "cursor_path", allow_root=False)
    return results_segs, cursor_segs


def _extract_path(
    step_id: str,
    payload: Any,
    segments: list[str],
    raw_path: str,
    label: str,
    page_idx: int,
) -> Any:
    cur = payload
    for seg in segments:
        if not isinstance(cur, dict) or seg not in cur:
            raise RuntimeError(f"{step_id}: {label} {raw_path!r} not found at page {page_idx}")
        cur = cur[seg]
    return cur


def _validate_cursor(
    step_id: str,
    value: Any,
    cursor_path: str,
    page_idx: int,
) -> tuple[bool, Any]:
    if value is None:
        return True, None
    if isinstance(value, bool):
        raise RuntimeError(
            f"{step_id}: cursor_path {cursor_path!r} must not be boolean at page {page_idx}"
        )
    if not isinstance(value, (str, int, float)) or (
        isinstance(value, float) and not math.isfinite(value)
    ):
        raise RuntimeError(
            f"{step_id}: cursor_path {cursor_path!r} expected scalar cursor "
            f"at page {page_idx}, got {type(value).__name__}"
        )
    if value == "" or (isinstance(value, (int, float)) and value == 0):
        return True, value
    return False, value


async def cursor_pages(
    client: httpx.AsyncClient,
    step: FlowStep,
    resolved_path: str,
    headers: dict[str, Any],
    called_endpoints: list[tuple[str, str]],
    cfg: CursorConfig,
) -> list[httpx.Response]:
    """Fetch up to cfg.max_pages responses using a scalar JSON cursor on resolved_path."""
    results_segs, cursor_segs = _validate_config(step, cfg)
    _validate_relative_path(step.id, resolved_path)

    base_path = set_query_param(resolved_path, cfg.limit_param, cfg.page_size)
    parts = urlsplit(base_path)
    seen_cursors = {
        v for k, v in parse_qsl(parts.query, keep_blank_values=True) if k == cfg.cursor_param
    }

    url = base_path
    responses: list[httpx.Response] = []
    for page_idx in range(cfg.max_pages):
        called_endpoints.append((step.method, url))
        resp = await client.get(url, headers=headers)
        check_status(step, resp)

        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(
                f"{step.id}: cursor response at page {page_idx} is not valid JSON"
            ) from exc

        results = _extract_path(
            step.id, payload, results_segs, cfg.results_path, "results_path", page_idx
        )
        if not isinstance(results, list):
            raise RuntimeError(
                f"{step.id}: results_path {cfg.results_path!r} expected list "
                f"at page {page_idx}, got {type(results).__name__}"
            )

        raw_cursor = _extract_path(
            step.id, payload, cursor_segs, cfg.cursor_path, "cursor_path", page_idx
        )
        is_terminal, next_cursor = _validate_cursor(step.id, raw_cursor, cfg.cursor_path, page_idx)
        responses.append(resp)
        if is_terminal:
            break

        cursor_key = str(next_cursor)
        if cursor_key in seen_cursors:
            raise RuntimeError(
                f"{step.id}: repeated cursor {next_cursor!r} at page {page_idx}"
            )
        seen_cursors.add(cursor_key)
        url = set_query_param(base_path, cfg.cursor_param, next_cursor)

    return responses
