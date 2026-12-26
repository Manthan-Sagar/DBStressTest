"""Suite S2: Dual-limit N+1 detector and auto_explain JSON plan-tree analysis."""

from __future__ import annotations

import re
import time
import uuid
from typing import Any

import httpx

from dbcheck.runtime.local_http import async_local_client
from dbcheck.analyze.explain_extract import find_bottlenecks, summarize_top_node
from dbcheck.analyze.fingerprint import make_finding_id, normalize_sql
from dbcheck.config.schema import (
    EndpointMetric,
    Finding,
    FlowSpec,
    FlowStep,
    PostgresConfig,
    ThresholdsConfig,
)
from dbcheck.runtime.docker_pg import (
    emit_log_marker,
    explain_generic_queries,
    read_logs_between_markers,
    set_auto_explain_min_duration,
)
from dbcheck.suites.pagination import check_pagination
from dbcheck.suites.flow_executor import (
    check_status,
    diff_pg_stat_statements,
    execute_step,
    resolve_template,
    set_json_path,
    snapshot_pg_stat_statements,
    set_query_param,
)


async def _capture_auto_explain(
    pg_cfg: PostgresConfig,
    dbname: str,
    client: httpx.AsyncClient,
    method: str,
    path: str,
    headers: dict[str, Any],
    body: Any,
) -> list[dict[str, Any]]:
    if pg_cfg.mode != "docker" and not pg_cfg.log_file:
        return []
    tok = uuid.uuid4().hex[:8]
    start_marker = f"s2s_{tok}"
    end_marker = f"s2e_{tok}"
    set_auto_explain_min_duration(pg_cfg, "0ms")
    try:
        # Give pooled backends a moment to apply SIGHUP before the probe query executes.
        import asyncio
        await asyncio.sleep(0.05)
        emit_log_marker(pg_cfg, start_marker, dbname=dbname)
        kwargs: dict[str, Any] = {"headers": headers}
        if body is not None and method in ("POST", "PUT", "PATCH"):
            kwargs["json"] = body
        await client.request(method, path, **kwargs)
        emit_log_marker(pg_cfg, end_marker, dbname=dbname)
        return read_logs_between_markers(
            pg_cfg.container_name, start_marker, end_marker, log_file=pg_cfg.log_file
        )
    finally:
        set_auto_explain_min_duration(pg_cfg, "250ms")


def _response_size(step: FlowStep, response: httpx.Response) -> int:
    """Measure list length when specified or when the JSON shape is unambiguous."""
    cfg = step.attack
    assert cfg is not None
    explicit = "results_path" in cfg.model_fields_set
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(f"{step.id}: dual_limit requires a JSON list response") from exc
    if (
        isinstance(data, dict)
        and data.get("errors")
        and (not explicit or cfg.results_path.removeprefix("$.") != "errors")
    ):
        raise RuntimeError(f"{step.id}: response contained errors")
    if isinstance(data, list) and (not explicit or cfg.results_path == "$"):
        return len(data)
    if not explicit and isinstance(data, dict) and cfg.results_path not in data:
        lists = [v for v in data.values() if isinstance(v, list)]
        if len(lists) == 1:
            return len(lists[0])
    for part in cfg.results_path.removeprefix("$.").split("."):
        if not isinstance(data, dict) or part not in data:
            raise RuntimeError(f"{step.id}: set resultsPath to the list measured by dual_limit")
        data = data[part]
    if not isinstance(data, list):
        raise RuntimeError(f"{step.id}: resultsPath must select a list")
    return len(data)

def _measure_growth(step: FlowStep, small: httpx.Response, large: httpx.Response,
                    queries: tuple[int, int]) -> tuple[int, int, float]:
    cfg = step.attack
    assert cfg is not None
    low, high = _response_size(step, small), _response_size(step, large)
    if not (0 < low <= cfg.small_limit and low < high <= cfg.large_limit):
        raise RuntimeError(
            f"{step.id}: inconclusive dual_limit: requested {cfg.small_limit}/{cfg.large_limit}, "
            f"received {low}/{high}. Check limitParam, resultsPath and fixture size."
        )
    return low, high, (queries[1] - queries[0]) / (high - low)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return round(s[min(len(s) - 1, int(round((pct / 100.0) * (len(s) - 1))))], 2)


async def run_s2_scale_explain(
    base_url: str,
    dsn: str,
    pg_cfg: PostgresConfig,
    dbname: str,
    flows: list[FlowSpec],
    thresholds: ThresholdsConfig,
    called_endpoints: list[tuple[str, str]],
    target_finding_id: str | None = None,
    probes: list[dict[str, Any]] | None = None,
) -> tuple[list[Finding], dict[str, EndpointMetric]]:
    findings: list[Finding] = []
    metrics: dict[str, EndpointMetric] = {}

    async with async_local_client(base_url=base_url, timeout=20.0) as client:
        for flow in flows:
            for idx, step in enumerate(flow.steps):
                if step.attack is None or step.attack.mode not in ("dual_limit", "explain_probe", "pagination"):
                    continue
                ctx: dict[str, Any] = {}
                for prev in flow.steps[:idx]:
                    await execute_step(client, prev, ctx, called_endpoints=called_endpoints)

                endpoint_key = f"{step.method} {step.path}"
                resolved_path = str(resolve_template(step.path, ctx))
                headers = resolve_template(step.headers, ctx)
                body = resolve_template(step.body, ctx) if step.body is not None else None
                if step.attack.mode == "pagination":
                    findings.extend(await check_pagination(
                        client, step, flow.id, resolved_path, headers, called_endpoints,
                        probes=probes, dsn=dsn, base_body=body if isinstance(body, dict) else None,
                    ))
                    continue
                use_body_limit = (
                    step.attack.mode == "dual_limit"
                    and step.attack.limit_body_path is not None
                    and step.method in ("POST", "PUT", "PATCH")
                )

                def _req_kwargs(limit_val: int | None = None) -> dict[str, Any]:
                    kw: dict[str, Any] = {"headers": headers}
                    if step.method in ("POST", "PUT", "PATCH"):
                        payload = (
                            set_json_path(body, step.attack.limit_body_path, limit_val)
                            if use_body_limit and limit_val is not None and step.attack.limit_body_path
                            else body
                        )
                        if payload is not None:
                            kw["json"] = payload
                    return kw

                # Warm-up request so pool and catalog caches are primed.
                warm_path = (
                    resolved_path
                    if (step.attack.mode != "dual_limit" or use_body_limit)
                    else set_query_param(resolved_path, step.attack.limit_param, step.attack.small_limit)
                )
                check_status(step, await client.request(step.method, warm_path, **_req_kwargs(step.attack.small_limit)))

                if step.attack.mode == "dual_limit":
                    small_n = step.attack.small_limit
                    large_n = step.attack.large_limit
                    small_path = (
                        resolved_path if use_body_limit
                        else set_query_param(resolved_path, step.attack.limit_param, small_n)
                    )
                    large_path = (
                        resolved_path if use_body_limit
                        else set_query_param(resolved_path, step.attack.limit_param, large_n)
                    )
                    small_kw = _req_kwargs(small_n)
                    large_kw = _req_kwargs(large_n)
                    capture_body = large_kw.get("json")
                    called_endpoints.append((step.method, small_path))
                    called_endpoints.append((step.method, large_path))

                    # Small limit measurement
                    b_small = snapshot_pg_stat_statements(dsn)
                    resp_small = check_status(step, await client.request(step.method, small_path, **small_kw))
                    a_small = snapshot_pg_stat_statements(dsn)
                    q_small, _, _, _ = diff_pg_stat_statements(b_small, a_small)

                    # Large limit measurement + latency samples
                    latencies: list[float] = []
                    b_large = snapshot_pg_stat_statements(dsn)
                    t0 = time.perf_counter()
                    resp_large = check_status(step, await client.request(step.method, large_path, **large_kw))
                    latencies.append((time.perf_counter() - t0) * 1000.0)
                    a_large = snapshot_pg_stat_statements(dsn)
                    q_large, shared_large, temp_large, per_q = diff_pg_stat_statements(b_large, a_large)

                    try:
                        low, high, slope = _measure_growth(step, resp_small, resp_large, (q_small, q_large))
                    except RuntimeError as exc:
                        if probes is None:
                            raise
                        probes.append({"flow": flow.id, "step": step.id, "mode": "dual_limit",
                                       "requested": [small_n, large_n], "queries": [q_small, q_large],
                                       "inconclusive": str(exc)})
                        continue

                    for _ in range(2):
                        t1 = time.perf_counter()
                        check_status(step, await client.request(step.method, large_path, **large_kw))
                        latencies.append((time.perf_counter() - t1) * 1000.0)

                    # Capture EXPLAIN JSON plans via auto_explain, falling back to PG16 GENERIC_PLAN.
                    plans = await _capture_auto_explain(
                        pg_cfg, dbname, client, step.method, large_path, headers, capture_body
                    )
                    plan_source = "auto_explain" if plans else "none"
                    if not plans and per_q and dsn:
                        plans = explain_generic_queries(dsn, per_q)
                        if plans:
                            plan_source = "generic_explain"
                    top_node = None
                    max_ratio = 0.0
                    plan_shared = 0
                    plan_temp = 0
                    for p in plans:
                        tn, sh, tw, rr = summarize_top_node(p)
                        if tn == "Seq Scan" or top_node is None:
                            top_node = tn
                        plan_shared = max(plan_shared, sh)
                        plan_temp = max(plan_temp, tw)
                        max_ratio = max(max_ratio, rr)

                    metrics[endpoint_key] = EndpointMetric(
                        p50Ms=_percentile(latencies, 50),
                        p95Ms=_percentile(latencies, 95),
                        p99Ms=_percentile(latencies, 99),
                        queries=q_large,
                        sharedBlocks=max(shared_large, plan_shared),
                        tempWrittenBlocks=max(temp_large, plan_temp),
                        topPlanNode=top_node,
                        rowsRemovedRatio=round(max_ratio, 3) if max_ratio else None,
                    )

                    if probes is not None:
                        probe_entry: dict[str, Any] = {
                            "flow": flow.id, "step": step.id, "mode": "dual_limit",
                            "requested": [small_n, large_n], "returned": [low, high],
                            "queries": [q_small, q_large],
                            "slope": round(slope, 3), "plans": len(plans),
                            "planSource": plan_source,
                        }
                        if plan_source != "auto_explain" and per_q:
                            probe_entry["topQueries"] = [
                                {"calls": q["calls"], "sql": re.sub(r"\s+", " ", q["query"]).strip()[:140]}
                                for q in per_q[:5]
                            ]
                        probes.append(probe_entry)
                    hot_sql_raw = per_q[0]["query"] if per_q else ""
                    hot_sql_norm = normalize_sql(hot_sql_raw) if hot_sql_raw else ""
                    fid_n1 = make_finding_id("n_plus_one", endpoint_key, hot_sql_norm)
                    if slope >= thresholds.n_plus_one_slope and (
                        not target_finding_id or target_finding_id == fid_n1
                    ):
                        # Strip newlines for compact evidence.
                        compact_sql = re.sub(r"\s+", " ", hot_sql_raw).strip()[:160]
                        label = step.attack.limit_body_path if use_body_limit else step.attack.limit_param
                        findings.append(
                            Finding(
                                id=fid_n1,
                                finding_class="n_plus_one",
                                suite="s2_scale_explain",
                                severity="high",
                                endpoint=endpoint_key,
                                trigger=f"{step.method} {large_path} ({label}={large_n} vs {small_n})",
                                evidence=(
                                    f"{label}={small_n} -> {q_small}q; "
                                    f"{label}={large_n} -> {q_large}q "
                                    f"(rows={low}/{high}, slope={slope:.2f}); status={resp_large.status_code}; "
                                    f"p95={_percentile(latencies, 95)}ms"
                                ),
                                hot_sql=compact_sql or None,
                                status="CONFIRMED",
                                flow_id=flow.id,
                                metrics={
                                    "returned": [low, high],
                                    "qSmall": q_small,
                                    "qLarge": q_large,
                                    "slope": round(slope, 3),
                                },
                            )
                        )

                    # Also check plans captured during dual_limit for missing index/Seq Scan!
                    _collect_plan_findings(
                        findings,
                        plans,
                        endpoint_key,
                        f"{step.method} {large_path}",
                        flow.id,
                        thresholds,
                        target_finding_id,
                    )

                else:
                    # explain_probe mode
                    called_endpoints.append((step.method, resolved_path))
                    latencies = []
                    before = snapshot_pg_stat_statements(dsn)
                    t0 = time.perf_counter()
                    check_status(step, await client.request(step.method, resolved_path, **_req_kwargs()))
                    latencies.append((time.perf_counter() - t0) * 1000.0)
                    after = snapshot_pg_stat_statements(dsn)
                    q_count, shared_b, temp_b, _ = diff_pg_stat_statements(before, after)

                    plans = await _capture_auto_explain(
                        pg_cfg, dbname, client, step.method, resolved_path, headers, body
                    )
                    top_node = None
                    max_ratio = 0.0
                    plan_shared = 0
                    plan_temp = 0
                    for p in plans:
                        tn, sh, tw, rr = summarize_top_node(p)
                        if tn == "Seq Scan" or top_node is None:
                            top_node = tn
                        plan_shared = max(plan_shared, sh)
                        plan_temp = max(plan_temp, tw)
                        max_ratio = max(max_ratio, rr)

                    metrics[endpoint_key] = EndpointMetric(
                        p50Ms=_percentile(latencies, 50),
                        p95Ms=_percentile(latencies, 95),
                        p99Ms=_percentile(latencies, 99),
                        queries=q_count,
                        sharedBlocks=max(shared_b, plan_shared),
                        tempWrittenBlocks=max(temp_b, plan_temp),
                        topPlanNode=top_node,
                        rowsRemovedRatio=round(max_ratio, 3) if max_ratio else None,
                    )

                    _collect_plan_findings(
                        findings,
                        plans,
                        endpoint_key,
                        f"{step.method} {resolved_path}",
                        flow.id,
                        thresholds,
                        target_finding_id,
                    )
    return findings, metrics


def _collect_plan_findings(
    findings: list[Finding],
    plans: list[dict[str, Any]],
    endpoint_key: str,
    trigger: str,
    flow_id: str,
    thresholds: ThresholdsConfig,
    target_finding_id: str | None,
) -> None:
    seen_ids = {f.id for f in findings}
    for plan in plans:
        qtext = str(plan.get("Query Text") or "")
        low = qtext.lower()
        if "pg_stat" in low or "dbcheck_marker" in low or "pg_database" in low:
            continue
        bottlenecks = find_bottlenecks(
            plan,
            seq_scan_min_rows=thresholds.seq_scan_min_rows,
            rows_removed_ratio_threshold=thresholds.rows_removed_ratio,
        )
        for bn in bottlenecks:
            rel = bn.get("relation_name")
            location = bn["node_type"] + (f" on {rel}" if rel else "")
            if "temp_disk_spill" in bn["reasons"]:
                location += (f" (temp blocks written={bn['own_temp_written_blocks']}, "
                             f"read={bn['own_temp_read_blocks']})")
                fclass = "temp_disk_spill"
            elif "seq_scan_large_table" in bn["reasons"]:
                fclass = "seq_scan_missing_index"
                location += " (check index suitability)"
            else:
                fclass = "high_filter_rejection"
            norm = normalize_sql(qtext) if qtext else f"{bn['node_type']}:{rel}"
            fid = make_finding_id(fclass, endpoint_key, norm)
            if fid in seen_ids:
                continue
            if target_finding_id and fid != target_finding_id:
                continue
            seen_ids.add(fid)
            findings.append(
                Finding(
                    id=fid,
                    finding_class=fclass,
                    suite="s2_scale_explain",
                    severity="high" if fclass == "temp_disk_spill" else "medium",
                    endpoint=endpoint_key,
                    trigger=trigger,
                    evidence=(
                        f"{location}: actual_rows={bn['actual_rows']}, "
                        f"rows_removed={bn['rows_removed_by_filter']} "
                        f"(ratio={bn['rows_removed_ratio']}), "
                        f"shared_blocks={bn['shared_hit_blocks'] + bn['shared_read_blocks']}, "
                        f"time={bn['actual_total_time_ms']}ms"
                    ),
                    hot_sql=re.sub(r"\s+", " ", qtext).strip()[:160] or None,
                    plan_node=bn,
                    status="CONFIRMED",
                    flow_id=flow_id,
                )
            )
