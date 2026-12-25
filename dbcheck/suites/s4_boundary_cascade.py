"""Suite S4: Boundary input mutation (500/overflow/encoding) and DELETE cascade blast radius."""

from __future__ import annotations

import copy
from typing import Any

import httpx
import psycopg
from psycopg import sql

from dbcheck.analyze.fingerprint import make_finding_id
from dbcheck.config.schema import Finding, FlowSpec, ThresholdsConfig
from dbcheck.runtime.safety import MARKER_TABLE
from dbcheck.suites.flow_executor import execute_step, resolve_template


def _boundary_mutations_for_value(val: Any) -> list[tuple[str, Any]]:
    if isinstance(val, bool):
        return [("null", None)]
    if isinstance(val, int):
        return [
            ("negative", -5),
            ("zero", 0),
            ("int4_overflow", 2_147_483_648),
            ("null", None),
        ]
    if isinstance(val, float):
        return [
            ("negative", -0.01),
            ("zero", 0.0),
            ("rounding_edge", 0.005),
            ("huge", 1e18),
        ]
    if isinstance(val, str):
        return [
            ("empty", ""),
            ("whitespace", "   "),
            ("emoji", "😀🔥"),
            ("sqli_like", "' OR 1=1 --"),
            ("long_300", "a" * 300),
            ("null", None),
        ]
    return [("null", None), ("negative", -1)]


def _snapshot_exact_row_counts(dsn: str) -> dict[str, int]:
    """Read exact COUNT(*) for every public table (immune to pg_stat flush lag)."""
    counts: dict[str, int] = {}
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.relname
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relkind = 'r'
                  AND c.relname <> %s
                ORDER BY c.relname
                """,
                (MARKER_TABLE,),
            )
            tables = [str(r[0]) for r in cur.fetchall()]
            for tbl in tables:
                cur.execute(sql.SQL("SELECT COUNT(*) FROM public.{}").format(sql.Identifier(tbl)))
                row = cur.fetchone()
                counts[tbl] = int(row[0]) if row else 0
    return counts


async def run_s4_boundary_cascade(
    base_url: str,
    dsn: str,
    flows: list[FlowSpec],
    thresholds: ThresholdsConfig,
    called_endpoints: list[tuple[str, str]],
    target_finding_id: str | None = None,
) -> list[Finding]:
    findings: list[Finding] = []

    async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as client:
        for flow in flows:
            for idx, step in enumerate(flow.steps):
                if step.attack is None:
                    continue
                endpoint_key = f"{step.method} {step.path}"

                if step.attack.mode == "boundary":
                    ctx: dict[str, Any] = {}
                    for prev in flow.steps[:idx]:
                        await execute_step(client, prev, ctx, called_endpoints=called_endpoints)
                    resolved_path = str(resolve_template(step.path, ctx))
                    headers = resolve_template(step.headers, ctx)
                    base_body = resolve_template(step.body, ctx) if step.body is not None else {}
                    fields = step.attack.boundary_fields or list(base_body.keys())
                    called_endpoints.append((step.method, resolved_path))

                    crash_labels: list[str] = []
                    sample_err = ""
                    for field in fields:
                        orig = base_body.get(field)
                        for label, bad_val in _boundary_mutations_for_value(orig):
                            mut = copy.deepcopy(base_body)
                            mut[field] = bad_val
                            try:
                                resp = await client.request(
                                    step.method, resolved_path, headers=headers, json=mut
                                )
                            except httpx.TransportError:
                                # Servers often drop the keep-alive socket after an unhandled 500.
                                async with httpx.AsyncClient(base_url=base_url, timeout=15.0) as retry_client:
                                    try:
                                        resp = await retry_client.request(
                                            step.method, resolved_path, headers=headers, json=mut
                                        )
                                    except httpx.TransportError as exc:
                                        crash_labels.append(f"{field}={label} -> TransportError")
                                        if not sample_err:
                                            sample_err = str(exc)[:140]
                                        continue
                            if resp.status_code >= 500:
                                crash_labels.append(f"{field}={label} -> HTTP {resp.status_code}")
                                if not sample_err:
                                    sample_err = resp.text.replace("\n", " ")[:140]
                    if crash_labels:
                        fid = make_finding_id("boundary_500", endpoint_key, ",".join(sorted(fields)))
                        if not target_finding_id or target_finding_id == fid:
                            findings.append(
                                Finding(
                                    id=fid,
                                    finding_class="boundary_500",
                                    suite="s4_boundary_cascade",
                                    severity="high",
                                    endpoint=endpoint_key,
                                    trigger=f"{step.method} {step.path} mutations: {', '.join(crash_labels[:3])}",
                                    evidence=(
                                        f"{len(crash_labels)} mutation(s) returned 5xx; "
                                        f"sample='{sample_err}'"
                                    ),
                                    status="CONFIRMED",
                                    flow_id=flow.id,
                                )
                            )

                elif step.attack.mode == "cascade_delete":
                    ctx = {}
                    for prev in flow.steps[:idx]:
                        await execute_step(client, prev, ctx, called_endpoints=called_endpoints)
                    resolved_path = str(resolve_template(step.path, ctx))
                    headers = resolve_template(step.headers, ctx)
                    called_endpoints.append((step.method, resolved_path))

                    before = _snapshot_exact_row_counts(dsn)
                    resp = await client.request(step.method, resolved_path, headers=headers)
                    after = _snapshot_exact_row_counts(dsn)

                    deleted_by_table = {
                        t: before[t] - after.get(t, 0)
                        for t in before
                        if before[t] - after.get(t, 0) > 0
                    }
                    total_deleted = sum(deleted_by_table.values())
                    fid = make_finding_id("cascade_wipe", endpoint_key, "on_delete_cascade")
                    if (
                        resp.status_code < 400
                        and total_deleted >= thresholds.cascade_wipe_max_rows
                        and (not target_finding_id or target_finding_id == fid)
                    ):
                        breakdown = ", ".join(f"{t}={n}" for t, n in sorted(deleted_by_table.items()))
                        findings.append(
                            Finding(
                                id=fid,
                                finding_class="cascade_wipe",
                                suite="s4_boundary_cascade",
                                severity="high",
                                endpoint=endpoint_key,
                                trigger=f"{step.method} {resolved_path}",
                                evidence=(
                                    f"Single DELETE wiped {total_deleted} rows across tables "
                                    f"({breakdown}; threshold={thresholds.cascade_wipe_max_rows})"
                                ),
                                status="CONFIRMED",
                                flow_id=flow.id,
                                metrics={"totalDeleted": total_deleted, "byTable": deleted_by_table},
                            )
                        )
    return findings
