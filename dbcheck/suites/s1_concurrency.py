"""Suite S1: Barrier-synchronized race bursts, opposite-order deadlocks, and ddmin shrinking."""

from __future__ import annotations

import asyncio
import random
import re
import uuid
import statistics
import time
from typing import Any

import httpx
import psycopg

from dbcheck.runtime.local_http import async_local_client
from dbcheck.analyze.fingerprint import make_finding_id
from dbcheck.analyze.shrinker import shrink_concurrency
from dbcheck.config.schema import EndpointMetric, Finding, FlowSpec, FlowStep, PostgresConfig
from dbcheck.runtime.docker_pg import emit_log_marker, log_segment
from dbcheck.suites.flow_executor import (
    check_invariants,
    execute_step,
    resolve_template,
    run_setup_sql,
)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round((pct / 100.0) * (len(ordered) - 1))))
    return round(ordered[idx], 2)


async def _run_setup_steps(
    client: httpx.AsyncClient,
    dsn: str,
    flow: FlowSpec,
    target_step_idx: int,
    called_endpoints: list[tuple[str, str]],
) -> dict[str, Any]:
    ctx: dict[str, Any] = {}
    for prev in flow.steps[:target_step_idx]:
        if prev.setup_sql:
            run_setup_sql(dsn, prev.setup_sql, ctx)
        await execute_step(client, prev, ctx, called_endpoints=called_endpoints)
    step = flow.steps[target_step_idx]
    if step.setup_sql:
        run_setup_sql(dsn, step.setup_sql, ctx)
    return ctx


def _burst_requests(step: FlowStep, ctx: dict[str, Any], concurrency: int):
    """Keep a stable prefix of worker inputs as the reproducer shrinks."""
    cfg = step.attack
    assert cfg is not None
    if cfg.worker_vars and len(cfg.worker_vars) != cfg.concurrency:
        raise ValueError(f"{step.id}: expected one workerVars entry per worker")
    requests = []
    for i in range(concurrency if cfg.worker_vars else 1):
        local = {**ctx, **cfg.worker_vars[i]} if cfg.worker_vars else ctx
        path = str(resolve_template(step.path, local))
        if not path.startswith("/") or path.startswith(("//", "/\\")):
            raise ValueError("Expected a relative worker path")
        requests.append((path, resolve_template(step.headers, local), resolve_template(step.body, local)))
    return requests if cfg.worker_vars else requests * concurrency


async def _burst_trial(
    base_url: str,
    dsn: str,
    flow: FlowSpec,
    step_idx: int,
    concurrency: int,
    called_endpoints: list[tuple[str, str]],
) -> tuple[bool, dict[str, Any]]:
    step = flow.steps[step_idx]
    assert step.attack is not None
    limits = httpx.Limits(
        max_connections=max(20, concurrency + 10),
        max_keepalive_connections=max(20, concurrency + 10),
    )
    async with async_local_client(base_url=base_url, timeout=step.attack.timeout_ms / 1000, limits=limits) as client:
        ctx = await _run_setup_steps(client, dsn, flow, step_idx, called_endpoints)
        requests = _burst_requests(step, ctx, concurrency)
        called_endpoints.extend((step.method, path) for path, _, _ in requests)

        barrier = asyncio.Event()
        latencies: list[float] = []

        async def _worker(path, headers, body) -> tuple[int, str]:
            await barrier.wait()
            t0 = time.perf_counter()
            kwargs: dict[str, Any] = {"headers": headers}
            if body is not None and step.method in ("POST", "PUT", "PATCH"):
                kwargs["json"] = body
            resp = await client.request(step.method, path, **kwargs)
            latencies.append((time.perf_counter() - t0) * 1000.0)
            return resp.status_code, resp.text[:240]

        peak_active = 0

        def _sample_active() -> int:
            try:
                with psycopg.connect(dsn, autocommit=True) as conn:
                    return int(conn.execute(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid() AND state = 'active'"
                    ).fetchone()[0])
            except Exception:
                return 0

        async def _probe_active() -> None:
            nonlocal peak_active
            if not dsn:
                return
            for _ in range(3):
                await asyncio.sleep(0.01)
                peak_active = max(peak_active, await asyncio.to_thread(_sample_active))

        tasks = [asyncio.create_task(_worker(*request)) for request in requests]
        probe_task = asyncio.create_task(_probe_active())
        # Yield briefly so every task is awaiting the barrier before releasing simultaneously.
        await asyncio.sleep(0.02)
        barrier.set()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        await probe_task

        statuses: list[int] = []
        server_errors: list[str] = []
        for r in results:
            if isinstance(r, BaseException):
                server_errors.append(str(r)[:120])
                continue
            code, text = r
            statuses.append(code)
            if code >= 500 or "40P01" in text or "40001" in text or "deadlock" in text.lower():
                server_errors.append(f"HTTP {code}: {text}")

        ctx["concurrency"] = concurrency
        ctx["accepted"] = sum(200 <= status < 300 for status in statuses)
        violations = check_invariants(dsn, flow.invariants, ctx)
        if server_errors or any(c not in step.expect_status for c in statuses):
            raise RuntimeError(f"{step.id}: inconclusive burst, HTTP {statuses}, errors={server_errors[:2]}")
        failed = bool(violations)
        return failed, {
            "path": step.path,
            "body": step.body,
            "statuses": statuses,
            "server_errors": server_errors,
            "violations": violations,
            "latencies": latencies,
            "ctx": ctx,
            "peakActiveSessions": peak_active,
        }


def _deadlocks(dsn: str) -> int:
    # Each suite owns a disposable database. Read a fresh stats snapshot each time.
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(
            "SELECT deadlocks FROM pg_stat_database WHERE datname = current_database()"
        ).fetchone()[0]


def _session_pids(dsn: str) -> set[int]:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return {row[0] for row in conn.execute(
            "SELECT pid FROM pg_stat_activity WHERE datname = current_database()"
        )}


def _logged_deadlock(segment: str, pids: set[int]) -> bool:
    return any(int(pid) in pids for pid in re.findall(
        r"\[(\d+)\] ERROR:\s+deadlock detected\s*$", segment, re.MULTILINE
    ))


async def _deadlock_pair_trial(
    client: httpx.AsyncClient,
    dsn: str,
    flow: FlowSpec,
    step_idx: int,
    called_endpoints: list[tuple[str, str]],
    rng: random.Random,
    pg_cfg: PostgresConfig | None = None,
) -> tuple[bool, dict[str, Any]]:
    step = flow.steps[step_idx]
    assert step.attack is not None
    ctx = await _run_setup_steps(client, dsn, flow, step_idx, called_endpoints)
    path = str(resolve_template(step.path, ctx))
    headers = resolve_template(step.headers, ctx)
    body_a = resolve_template(step.attack.pair_body_a or step.body, ctx)
    body_b = resolve_template(step.attack.pair_body_b or step.body, ctx)
    called_endpoints.append((step.method, path))

    barrier = asyncio.Event()

    async def _send(payload: Any, jitter_ms: float) -> tuple[int, str]:
        await barrier.wait()
        if jitter_ms > 0:
            await asyncio.sleep(jitter_ms / 1000.0)
        resp = await client.request(step.method, path, headers=headers, json=payload)
        return resp.status_code, resp.text[:240]

    before = _deadlocks(dsn)
    if pg_cfg and pg_cfg.mode == "docker":
        marker = uuid.uuid4().hex
        pids = _session_pids(dsn)
        emit_log_marker(pg_cfg, marker + "_start")
    jitter = rng.uniform(0.0, 12.0)
    t_a = asyncio.create_task(_send(body_a, 0.0))
    t_b = asyncio.create_task(_send(body_b, jitter))
    await asyncio.sleep(0.01)
    barrier.set()
    res_a, res_b = await asyncio.gather(t_a, t_b, return_exceptions=True)

    errors: list[str] = []
    statuses: list[int] = []
    for res in (res_a, res_b):
        if isinstance(res, BaseException):
            errors.append(str(res)[:120])
            continue
        code, text = res
        statuses.append(code)
        if code not in step.expect_status:
            errors.append(f"HTTP {code}: {text}")

    violations = check_invariants(dsn, flow.invariants, ctx)
    stat_delta = _deadlocks(dsn) - before
    if stat_delta == 0 and (errors or any(code >= 500 for code in statuses)):
        await asyncio.sleep(0.3)
        stat_delta = _deadlocks(dsn) - before
    if pg_cfg and pg_cfg.mode == "docker":
        emit_log_marker(pg_cfg, marker + "_end")
        segment = log_segment(pg_cfg.container_name, marker + "_start", marker + "_end")
        log_hit = int(_logged_deadlock(segment, pids | _session_pids(dsn)))
        delta = stat_delta if stat_delta < 0 else max(stat_delta, log_hit)
    else:
        delta = stat_delta
        if errors and not delta:
            await asyncio.sleep(0.8)
            delta = _deadlocks(dsn) - before
    if delta < 0 or (not delta and (errors or violations)):
        raise RuntimeError(f"{path}: inconclusive pair, deadlocks={delta}, {errors}, {violations}")
    return delta > 0, {
        "path": path,
        "body_a": body_a,
        "body_b": body_b,
        "statuses": statuses,
        "errors": errors,
        "violations": violations,
    }


async def run_s1_concurrency(
    base_url: str,
    dsn: str,
    flows: list[FlowSpec],
    called_endpoints: list[tuple[str, str]],
    target_finding_id: str | None = None,
    pg_cfg: PostgresConfig | None = None,
    probes: list[dict[str, Any]] | None = None,
) -> tuple[list[Finding], dict[str, EndpointMetric]]:
    findings: list[Finding] = []
    metrics: dict[str, EndpointMetric] = {}
    rng = random.Random(42)

    for flow in flows:
        for idx, step in enumerate(flow.steps):
            if step.attack is None:
                continue
            endpoint_key = f"{step.method} {step.path}"

            if step.attack.mode == "same_key_burst":
                fid = make_finding_id(step.attack.invariant_class, endpoint_key, flow.id)
                if target_finding_id and fid != target_finding_id:
                    continue
                failed, detail = await _burst_trial(
                    base_url, dsn, flow, idx, step.attack.concurrency, called_endpoints
                )
                if probes is not None:
                    burst_probe: dict[str, Any] = {
                        "flow": flow.id, "step": step.id, "mode": "same_key_burst",
                        "concurrency": step.attack.concurrency,
                        "accepted": sum(200 <= c < 300 for c in detail["statuses"]),
                        "invariants": len(flow.invariants), "violations": len(detail["violations"]),
                    }
                    if step.attack.concurrency >= 2 and detail.get("peakActiveSessions", 0) < 2:
                        burst_probe["singleActiveSession"] = True
                    probes.append(burst_probe)
                lats = detail.get("latencies", [])
                metrics[endpoint_key] = EndpointMetric(
                    p50Ms=_percentile(lats, 50),
                    p95Ms=_percentile(lats, 95),
                    p99Ms=_percentile(lats, 99),
                )
                if failed:
                    shrink = await shrink_concurrency(
                        initial_concurrency=step.attack.concurrency,
                        trial_fn=lambda n, _f=flow, _i=idx: _burst_trial(
                            base_url, dsn, _f, _i, n, called_endpoints
                        ),
                        confirm_trials=3,
                        min_concurrency=2,
                    )
                    sdet = shrink.sample_detail or detail
                    ok_200 = sum(1 for c in sdet.get("statuses", []) if 200 <= c < 300)
                    viol_str = "; ".join(
                        f"{vid} (actual={act}, expect={exp})"
                        for vid, act, exp in sdet.get("violations", [])
                    )
                    err_str = "; ".join(sdet.get("server_errors", [])[:2])
                    ev_parts = [f"{ok_200}/{shrink.minimal_concurrency} returned 2xx"]
                    if viol_str:
                        ev_parts.append(viol_str)
                    if err_str:
                        ev_parts.append(err_str)
                    findings.append(
                        Finding(
                            id=fid,
                            finding_class=step.attack.invariant_class,
                            suite="s1_concurrency",
                            severity="high",
                            endpoint=endpoint_key,
                            trigger=f"{shrink.minimal_concurrency} concurrent {step.method} {step.path} {step.body}",
                            invariant=viol_str or None,
                            evidence="; ".join(ev_parts),
                            repro_confirm=f"{shrink.repro_hits}/{shrink.repro_trials}",
                            status=shrink.status,  # type: ignore[arg-type]
                            minimal_concurrency=shrink.minimal_concurrency,
                            flow_id=flow.id,
                            metrics={"medianMs": round(statistics.median(lats), 2) if lats else 0.0},
                        )
                    )

            elif step.attack.mode == "deadlock_pair":
                fid = make_finding_id("deadlock_40p01", endpoint_key, flow.id)
                if target_finding_id and fid != target_finding_id:
                    continue
                hits = 0
                last_det: dict[str, Any] = {}
                limits = httpx.Limits(max_connections=20, max_keepalive_connections=20)
                async with async_local_client(base_url=base_url, timeout=15.0, limits=limits) as client:
                    for _ in range(step.attack.trials):
                        failed, det = await _deadlock_pair_trial(
                            client, dsn, flow, idx, called_endpoints, rng, pg_cfg
                        )
                        if failed:
                            hits += 1
                            last_det = det
                if hits > 0:
                    status = "CONFIRMED" if hits >= 2 else "FLAKY_RACE"
                    err_msg = "; ".join(last_det.get("errors", [])[:2])
                    findings.append(
                        Finding(
                            id=fid,
                            finding_class="deadlock_40p01",
                            suite="s1_concurrency",
                            severity="high",
                            endpoint=endpoint_key,
                            trigger=(
                                f"Concurrent opposite-order {step.method} {step.path} "
                                f"({step.attack.pair_body_a} vs {step.attack.pair_body_b})"
                            ),
                            evidence=f"Reproduced {hits}/{step.attack.trials} trials with PostgreSQL deadlock evidence; {err_msg}",
                            repro_confirm=f"{hits}/{step.attack.trials}",
                            status=status,  # type: ignore[arg-type]
                            minimal_concurrency=2,
                            flow_id=flow.id,
                        )
                    )
    return findings, metrics
