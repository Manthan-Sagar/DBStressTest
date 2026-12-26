"""Suite S3: Connection pool, idle-in-transaction leak, and lock-queue observer."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import psycopg

from dbcheck.runtime.local_http import async_local_client
from dbcheck.analyze.fingerprint import make_finding_id, normalize_sql
from dbcheck.config.schema import Finding, FlowSpec, ThresholdsConfig
from dbcheck.suites.flow_executor import check_status, execute_step, resolve_template


class ActivityObserver:
    """Dedicated observer connection polling pg_stat_activity + pg_blocking_pids every 50 ms."""

    def __init__(self, dsn: str, dbname: str, interval_s: float = 0.05) -> None:
        self.dsn = dsn
        self.dbname = dbname
        self.interval_s = interval_s
        self._error: Exception | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.idle_in_tx_samples: list[dict[str, Any]] = []
        self.lock_wait_samples: list[dict[str, Any]] = []

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=4)
            if self._thread.is_alive():
                raise RuntimeError("Activity observer did not stop")
            if self._error is not None:
                raise RuntimeError("Activity observer failed") from self._error

    def _run(self) -> None:
        try:
            with psycopg.connect(self.dsn, autocommit=True, connect_timeout=3) as conn:
                while not self._stop.is_set():
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            SELECT
                                pid,
                                state,
                                wait_event_type,
                                wait_event,
                                EXTRACT(EPOCH FROM (now() - xact_start)) * 1000 AS xact_ms,
                                EXTRACT(EPOCH FROM (now() - state_change)) * 1000 AS state_ms,
                                pg_blocking_pids(pid) AS blockers,
                                LEFT(query, 240) AS query
                            FROM pg_stat_activity
                            WHERE datname = %s
                              AND pid <> pg_backend_pid()
                              AND application_name <> 'dbcheck_observer'
                            """,
                            (self.dbname,),
                        )
                        for pid, state, wet, we, xact_ms, state_ms, blockers, query in cur.fetchall():
                            qstr = str(query or "")
                            if state in ("idle in transaction", "idle in transaction (aborted)"):
                                self.idle_in_tx_samples.append(
                                    {
                                        "pid": int(pid),
                                        "state": str(state),
                                        "xact_ms": float(xact_ms or 0.0),
                                        "state_ms": float(state_ms or 0.0),
                                        "query": qstr,
                                    }
                                )
                            if blockers:
                                self.lock_wait_samples.append(
                                    {
                                        "pid": int(pid),
                                        "blockers": [int(b) for b in blockers],
                                        "wait_event": f"{wet}:{we}",
                                        "state_ms": float(state_ms or 0.0),
                                        "query": qstr,
                                    }
                                )
                    time.sleep(self.interval_s)
        except Exception as exc:
            self._error = exc


async def run_s3_pool_locks(
    base_url: str,
    dsn: str,
    dbname: str,
    flows: list[FlowSpec],
    thresholds: ThresholdsConfig,
    called_endpoints: list[tuple[str, str]],
    target_finding_id: str | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    async with async_local_client(base_url=base_url, timeout=15.0) as client:
        for flow in flows:
            for idx, step in enumerate(flow.steps):
                if step.attack is None or step.attack.mode != "pool_leak":
                    continue
                endpoint_key = f"{step.method} {step.path}"
                ctx: dict[str, Any] = {}
                for prev in flow.steps[:idx]:
                    await execute_step(client, prev, ctx, called_endpoints=called_endpoints)

                observer = ActivityObserver(dsn, dbname, interval_s=0.05)
                observer.start()
                try:
                    resolved_path = str(resolve_template(step.path, ctx))
                    headers = resolve_template(step.headers, ctx)
                    body = resolve_template(step.body, ctx) if step.body is not None else None
                    called_endpoints.append((step.method, resolved_path))
                    for _ in range(max(1, step.attack.repeat)):
                        kwargs: dict[str, Any] = {"headers": headers}
                        if body is not None and step.method in ("POST", "PUT", "PATCH"):
                            kwargs["json"] = body
                        check_status(step, await client.request(step.method, resolved_path, **kwargs))
                    await asyncio.sleep(max(1.2, step.attack.hold_ms / 1000.0))
                finally:
                    observer.stop()

                leaked = [
                    s
                    for s in observer.idle_in_tx_samples
                    if s["state_ms"] >= thresholds.idle_in_tx_max_ms
                ]
                if leaked:
                    worst = max(leaked, key=lambda s: s["state_ms"])
                    norm = normalize_sql(worst["query"]) if worst["query"] else endpoint_key
                    fid = make_finding_id("idle_in_tx_leak", endpoint_key, norm)
                    if not target_finding_id or target_finding_id == fid:
                        pids = sorted({s["pid"] for s in leaked})
                        findings.append(
                            Finding(
                                id=fid,
                                finding_class="idle_in_tx_leak",
                                suite="s3_pool_locks",
                                severity="high",
                                endpoint=endpoint_key,
                                trigger=f"{step.attack.repeat}x {step.method} {step.path} {step.body}",
                                evidence=(
                                    f"{len(pids)} session(s) stuck '{worst['state']}' "
                                    f"for {worst['state_ms']:.0f}ms (threshold={thresholds.idle_in_tx_max_ms}ms)"
                                ),
                                hot_sql=worst["query"].replace("\n", " ")[:160] or None,
                                status="CONFIRMED",
                                flow_id=flow.id,
                            )
                        )

                blocked = [
                    s
                    for s in observer.lock_wait_samples
                    if s["state_ms"] >= thresholds.lock_wait_max_ms
                ]
                if blocked:
                    worst_l = max(blocked, key=lambda s: s["state_ms"])
                    norm_l = normalize_sql(worst_l["query"]) if worst_l["query"] else endpoint_key
                    fid_l = make_finding_id("lock_wait_spike", endpoint_key, norm_l)
                    if not target_finding_id or target_finding_id == fid_l:
                        findings.append(
                            Finding(
                                id=fid_l,
                                finding_class="lock_wait_spike",
                                suite="s3_pool_locks",
                                severity="medium",
                                endpoint=endpoint_key,
                                trigger=f"{step.method} {step.path}",
                                evidence=(
                                    f"pid={worst_l['pid']} blocked by {worst_l['blockers']} "
                                    f"for {worst_l['state_ms']:.0f}ms ({worst_l['wait_event']})"
                                ),
                                hot_sql=worst_l["query"].replace("\n", " ")[:160] or None,
                                status="CONFIRMED",
                                flow_id=flow.id,
                            )
                        )
    return findings
