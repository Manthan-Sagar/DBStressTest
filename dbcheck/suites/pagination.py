"""Pagination correctness detector: detects duplicate IDs on offset and numbered pages."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import httpx
import psycopg

from dbcheck.analyze.fingerprint import make_finding_id
from dbcheck.config.schema import AttackSpec, Finding, FlowStep
from dbcheck.suites.cursor import cursor_pages
from dbcheck.suites.flow_executor import (
    check_status,
    extract_json_path,
    set_json_path,
    set_query_param,
)

_MAX_SAMPLE_IDS = 5
_MAX_EVIDENCE_PAIRS = 3
_MAX_ID_STR_LEN = 32


@dataclass(frozen=True)
class _SweepResult:
    pages: list[tuple[int, list[tuple[tuple[str, Any], Any]]]]
    overlap_pairs: list[tuple[int, int]]
    duplicate_ids: list[Any]
    total_positions: int
    distinct_ids: int
    first_payload: Any = None

    @property
    def page_sequences(self) -> list[tuple[int, tuple[tuple[str, Any], ...]]]:
        return [(offset, tuple(key for key, _ in entries)) for offset, entries in self.pages]


def _extract_page_entries(
    step_id: str,
    response: httpx.Response,
    cfg: AttackSpec,
    offset: int,
) -> list[tuple[tuple[str, Any], Any]]:
    try:
        cur: Any = response.json()
    except ValueError as exc:
        raise RuntimeError(
            f"{step_id}: pagination response at {cfg.position_param}={offset} is not valid JSON"
        ) from exc

    path = cfg.results_path.removeprefix("$.")
    for seg in ([] if path == "$" else path.split(".")):
        if not isinstance(cur, dict) or seg not in cur:
            raise RuntimeError(
                f"{step_id}: pagination results_path {cfg.results_path!r} not found "
                f"at {cfg.position_param}={offset}"
            )
        cur = cur[seg]

    if not isinstance(cur, list):
        raise RuntimeError(
            f"{step_id}: pagination results_path {cfg.results_path!r} expected list "
            f"at {cfg.position_param}={offset}, got {type(cur).__name__}"
        )

    if len(cur) > cfg.page_size:
        raise RuntimeError(
            f"{step_id}: {cfg.limit_param}={cfg.page_size} returned {len(cur)} items "
            f"at {cfg.position_param}={offset} ({cfg.limit_param} ignored or misconfigured)"
        )

    entries: list[tuple[tuple[str, Any], Any]] = []
    for idx, item in enumerate(cur):
        if not isinstance(item, dict):
            raise RuntimeError(
                f"{step_id}: pagination item[{idx}] at {cfg.position_param}={offset} is not an object"
            )
        if cfg.identity not in item:
            raise RuntimeError(
                f"{step_id}: pagination item[{idx}] at {cfg.position_param}={offset} "
                f"missing identity {cfg.identity!r}"
            )
        raw_id = item[cfg.identity]
        if (
            isinstance(raw_id, bool)
            or not isinstance(raw_id, (str, int, float))
            or (isinstance(raw_id, float) and not math.isfinite(raw_id))
        ):
            raise RuntimeError(
                f"{step_id}: pagination item[{idx}] at {cfg.position_param}={offset} "
                f"has non-scalar identity {cfg.identity!r}={raw_id!r}"
            )
        entries.append(((type(raw_id).__name__, raw_id), raw_id))
    return entries


def _format_sample_ids(sample_ids: list[Any]) -> str:
    rendered: list[str] = []
    for val in sample_ids[:_MAX_SAMPLE_IDS]:
        text = repr(val)
        if len(text) > _MAX_ID_STR_LEN:
            text = text[: _MAX_ID_STR_LEN - 3] + "..."
        rendered.append(text)
    return "[" + ", ".join(rendered) + "]"


def _format_pairs(pairs: list[tuple[int, int]]) -> str:
    shown = ", ".join((f"{a}&{b}" if a != b else f"{a} (within page)") for a, b in pairs[:_MAX_EVIDENCE_PAIRS])
    if len(pairs) > _MAX_EVIDENCE_PAIRS:
        shown += f", +{len(pairs) - _MAX_EVIDENCE_PAIRS}"
    return shown


async def _sweep_pages(
    client: httpx.AsyncClient,
    step: FlowStep,
    resolved_path: str,
    headers: dict[str, Any],
    called_endpoints: list[tuple[str, str]],
    cfg: AttackSpec,
    base_body: dict[str, Any] | None = None,
) -> _SweepResult:
    pages: list[tuple[int, list[tuple[tuple[str, Any], Any]]]] = []
    first_seen: dict[tuple[str, Any], int] = {}
    dup_seen: set[tuple[str, Any]] = set()
    duplicate_ids: list[Any] = []
    overlap_pairs_seen: set[tuple[int, int]] = set()
    overlap_pairs: list[tuple[int, int]] = []
    prev_keys: list[tuple[str, Any]] | None = None
    prev_offset = 0
    first_payload: Any = None

    use_cursor = bool(cfg.cursor_param or cfg.cursor_body_path)
    use_body_pages = bool(cfg.page_body_path)
    cursor_responses = None
    if use_cursor:
        cursor_responses = await cursor_pages(
            client, step, resolved_path, headers, called_endpoints, cfg, base_body=base_body
        )
    for page_idx in range(len(cursor_responses) if cursor_responses is not None else cfg.max_pages):
        offset = cfg.position(page_idx)
        if cursor_responses is None:
            if use_body_pages:
                assert cfg.page_body_path and cfg.limit_body_path
                payload_body = set_json_path(base_body or {}, cfg.limit_body_path, cfg.page_size)
                payload_body = set_json_path(payload_body, cfg.page_body_path, offset)
                called_endpoints.append((step.method, resolved_path))
                resp = check_status(step, await client.post(resolved_path, headers=headers, json=payload_body))
            else:
                url = set_query_param(resolved_path, cfg.limit_param, cfg.page_size)
                url = set_query_param(url, cfg.position_param, offset)
                called_endpoints.append((step.method, url))
                resp = check_status(step, await client.get(url, headers=headers))
        else:
            resp = cursor_responses[page_idx]
        entries = _extract_page_entries(step.id, resp, cfg, offset)
        if page_idx == 0:
            first_payload = resp.json()

        if page_idx == 0 and not entries:
            raise RuntimeError(
                f"{step.id}: pagination probe saw 0 items at {cfg.position_param}={offset} "
                f"(insufficient data)"
            )

        # Probe one more page after a short first response to catch a silently capped limit.
        if not use_cursor and page_idx == 1 and len(pages[0][1]) < cfg.page_size:
            if entries:
                raise RuntimeError(
                    f"{step.id}: {cfg.position_param}={cfg.position(0)} returned {len(pages[0][1])}<{cfg.page_size} "
                    f"items but {cfg.position_param}={offset} returned {len(entries)} "
                    f"({cfg.limit_param} ignored or capped)"
                )
            raise RuntimeError(
                f"{step.id}: insufficient data for pagination check "
                f"({len(pages[0][1])} items at {cfg.position_param}={cfg.position(0)}, 0 at {cfg.position_param}={offset}; "
                f"lower page_size or seed more rows)"
            )

        if not entries:
            break

        page_keys = [key for key, _ in entries]
        if prev_keys is not None and page_keys == prev_keys:
            raise RuntimeError(
                f"{step.id}: identical ID sequence at {cfg.position_param}={prev_offset} "
                f"and {cfg.position_param}={offset} ({cfg.position_param} ignored or misconfigured)"
            )

        pages.append((offset, entries))
        for key, raw_id in entries:
            prev_page_offset = first_seen.get(key)
            if prev_page_offset is None:
                first_seen[key] = offset
            elif prev_page_offset != offset or cfg.unique_ids:
                pair = (prev_page_offset, offset)
                if pair not in overlap_pairs_seen:
                    overlap_pairs_seen.add(pair)
                    overlap_pairs.append(pair)
                if key not in dup_seen:
                    dup_seen.add(key)
                    duplicate_ids.append(raw_id)

        prev_keys = page_keys
        prev_offset = offset
        if not use_cursor and page_idx and len(entries) < cfg.page_size:
            break

    if len(pages) < 2:
        raise RuntimeError(
            f"{step.id}: insufficient data for pagination check "
            f"(1 page of {len(pages[0][1])} items, 0 at {cfg.position_param}={cfg.position(1)}; "
            f"lower page_size or seed more rows)"
        )

    total_positions = sum(len(entries) for _, entries in pages)
    return _SweepResult(
        pages=pages,
        overlap_pairs=overlap_pairs,
        duplicate_ids=duplicate_ids,
        total_positions=total_positions,
        distinct_ids=len(first_seen),
        first_payload=first_payload,
    )


def _check_total_mismatch(
    step: FlowStep,
    flow_id: str,
    cfg: AttackSpec,
    payload: Any,
    dsn: str | None,
) -> Finding | None:
    if not (cfg.total_path or cfg.total_sql):
        return None
    if not (cfg.total_path and cfg.total_sql and dsn):
        raise RuntimeError(f"{step.id}: totalPath and totalSql must be set together with a live database")
    api_total = extract_json_path(payload, cfg.total_path)
    if isinstance(api_total, bool) or not isinstance(api_total, int):
        raise RuntimeError(f"{step.id}: totalPath {cfg.total_path!r} expected int, got {api_total!r}")
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(cfg.total_sql, None).fetchone()
    sql_total = row[0] if row else None
    if isinstance(sql_total, bool) or not isinstance(sql_total, int):
        raise RuntimeError(f"{step.id}: totalSql expected int row, got {sql_total!r}")
    if api_total == sql_total:
        return None
    endpoint_key = f"{step.method} {step.path}"
    return Finding(
        id=make_finding_id("total_mismatch", endpoint_key, flow_id),
        finding_class="total_mismatch",
        suite="s2_scale_explain",
        severity="high",
        endpoint=endpoint_key,
        trigger=f"{step.method} {step.path} ({cfg.total_path} vs SQL)",
        evidence=f"API {cfg.total_path}={api_total} vs SQL={sql_total} (delta={api_total - sql_total:+d})",
        status="CONFIRMED",
        flow_id=flow_id,
        metrics={"apiTotal": api_total, "sqlTotal": sql_total},
    )


def _check_expected_ids(
    step: FlowStep,
    flow_id: str,
    cfg: AttackSpec,
    sweep: _SweepResult,
    dsn: str | None,
) -> Finding | None:
    if not cfg.expected_ids_sql:
        return None
    if not dsn:
        raise RuntimeError(f"{step.id}: expectedIdsSql requires a live database")
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(cfg.expected_ids_sql, None).fetchall()
    expected = [str(r[0]) for r in rows]
    actual = [str(raw_id) for _, entries in sweep.pages for _, raw_id in entries]
    expected_slice = expected[: len(actual)]
    if actual == expected_slice:
        return None
    missing = [x for x in expected_slice if x not in set(actual)]
    extra = [x for x in actual if x not in set(expected_slice)]
    order_only = not missing and not extra
    reason = "order mismatch" if order_only else f"missing={len(missing)}, extra={len(extra)}"
    endpoint_key = f"{step.method} {step.path}"
    return Finding(
        id=make_finding_id("pagination_mismatch", endpoint_key, flow_id),
        finding_class="pagination_mismatch",
        suite="s2_scale_explain",
        severity="high",
        endpoint=endpoint_key,
        trigger=f"{step.method} {step.path} (expectedIdsSql, {len(actual)} items)",
        evidence=(
            f"API vs expectedIdsSql mismatch ({reason}); "
            f"missing_sample={missing[:5]}, extra_sample={extra[:5]}"
        ),
        status="CONFIRMED",
        flow_id=flow_id,
        metrics={
            "actualCount": len(actual),
            "expectedSliceCount": len(expected_slice),
            "missingCount": len(missing),
            "extraCount": len(extra),
            "orderOnly": order_only,
        },
    )


async def check_pagination(
    client: httpx.AsyncClient,
    step: FlowStep,
    flow_id: str,
    resolved_path: str,
    headers: dict[str, Any],
    called_endpoints: list[tuple[str, str]],
    *,
    probes: list[dict[str, Any]] | None = None,
    dsn: str | None = None,
    base_body: dict[str, Any] | None = None,
) -> list[Finding]:
    """Check bounded pages for identity collisions, total mismatches, and SQL completeness."""
    cfg = step.attack
    use_body = bool(cfg and (cfg.cursor_body_path or cfg.page_body_path))
    if cfg is None or cfg.mode != "pagination":
        raise RuntimeError(f"{step.id}: pagination mode required")
    if use_body:
        if step.method != "POST":
            raise RuntimeError(f"{step.id}: body pagination requires POST")
        if cfg.cursor_body_path and cfg.page_body_path:
            raise RuntimeError(f"{step.id}: set cursorBodyPath or pageBodyPath, not both")
        if not cfg.limit_body_path:
            raise RuntimeError(f"{step.id}: body pagination requires limitBodyPath")
        if cfg.cursor_body_path and not cfg.cursor_path:
            raise RuntimeError(f"{step.id}: cursorBodyPath requires cursorPath")
    else:
        if step.method != "GET":
            raise RuntimeError(f"{step.id}: pagination requires GET")
        if not cfg.identity.strip() or not cfg.limit_param.strip() or not cfg.position_param.strip():
            raise RuntimeError(f"{step.id}: identity and parameter names cannot be blank")
        if bool(cfg.cursor_path) != bool(cfg.cursor_param) or (cfg.cursor_param and cfg.page_param):
            raise RuntimeError(f"{step.id}: use cursorParam and cursorPath together without pageParam")
        if cfg.limit_param == (cfg.cursor_param or cfg.position_param):
            raise RuntimeError(f"{step.id}: limit_param and offset_param must differ")
    if any(not part.strip() for part in cfg.results_path.split(".")):
        raise RuntimeError(f"{step.id}: invalid results_path")
    first = await _sweep_pages(
        client, step, resolved_path, headers, called_endpoints, cfg, base_body=base_body
    )
    if probes is not None:
        probes.append({"flow": flow_id, "step": step.id, "mode": "pagination",
                       "pageLengths": [len(entries) for _, entries in first.pages],
                       "distinctIds": first.distinct_ids, "duplicateIds": len(first.duplicate_ids),
                       "positionParam": cfg.cursor_body_path or cfg.page_body_path or cfg.cursor_param or cfg.position_param,
                       "uniqueIds": cfg.unique_ids})
    extra: list[Finding] = []
    total_finding = _check_total_mismatch(step, flow_id, cfg, first.first_payload, dsn)
    if total_finding is not None:
        extra.append(total_finding)
    expected_finding = _check_expected_ids(step, flow_id, cfg, first, dsn)
    if expected_finding is not None:
        extra.append(expected_finding)
    if not first.overlap_pairs:
        return extra

    second = await _sweep_pages(
        client, step, resolved_path, headers, called_endpoints, cfg, base_body=base_body
    )
    if not second.overlap_pairs:
        raise RuntimeError(
            f"{step.id}: pagination overlap at {cfg.position_param} "
            f"{_format_pairs(first.overlap_pairs)} did not reproduce on repeat sweep "
            f"(data changed or ordering is unstable)"
        )

    stable_repeat = first.page_sequences == second.page_sequences
    endpoint_key = f"{step.method} {step.path}"
    fid = make_finding_id("pagination_overlap", endpoint_key, flow_id)
    offsets = [off for off, _ in second.pages]
    last_offset = offsets[-1]
    dup_count = len(second.duplicate_ids)
    pairs_str = _format_pairs(second.overlap_pairs)
    sample_str = _format_sample_ids(second.duplicate_ids)
    repeat_label = "stable" if stable_repeat else "shifted"

    return [
        *extra,
        Finding(
            id=fid,
            finding_class="pagination_overlap",
            suite="s2_scale_explain",
            severity="high",
            endpoint=endpoint_key,
            trigger=(
                f"GET {resolved_path} ({cfg.limit_param}={cfg.page_size}, "
                f"{cfg.position_param}={cfg.position(0)}..{last_offset})"
            ),
            evidence=(
                f"{dup_count} dup {cfg.identity} "
                f"({second.distinct_ids}/{second.total_positions} unique) "
                f"at {cfg.position_param} {pairs_str}; "
                f"sample={sample_str}; repeat=2/2 ({repeat_label})"
            ),
            repro_confirm="2/2",
            status="CONFIRMED" if stable_repeat else "FLAKY_RACE",
            flow_id=flow_id,
            metrics={
                "pageSize": cfg.page_size,
                "pagesFetched": len(second.pages),
                ("pages" if cfg.page_param or cfg.cursor_param else "offsets"): offsets,
                "totalPositions": second.total_positions,
                "distinctIds": second.distinct_ids,
                "duplicateCount": dup_count,
                "overlapPairs": [[a, b] for a, b in second.overlap_pairs[:_MAX_EVIDENCE_PAIRS]],
                "sampleIds": second.duplicate_ids[:_MAX_SAMPLE_IDS],
                "stableRepeat": stable_repeat,
            },
        )
    ]
