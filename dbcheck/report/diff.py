"""Noise-aware regression diffing between a baseline RunReport and a head RunReport."""

from __future__ import annotations

from typing import Any

from dbcheck.config.schema import RunReport, ThresholdsConfig


def diff_reports(
    base: RunReport,
    head: RunReport,
    thresholds: ThresholdsConfig | None = None,
) -> list[dict[str, Any]]:
    cfg = thresholds or ThresholdsConfig()
    regressions: list[dict[str, Any]] = []

    for endpoint, h_met in head.metrics.items():
        b_met = base.metrics.get(endpoint)
        if b_met is None:
            continue

        # 1. Hard structural query count regression (immune to timing noise).
        if b_met.queries and h_met.queries is not None:
            q_delta = h_met.queries - b_met.queries
            q_pct = (q_delta / b_met.queries) * 100.0
            if q_delta >= 2 and q_pct >= 25.0:
                regressions.append(
                    {
                        "endpoint": endpoint,
                        "kind": "query_count_regression",
                        "base": b_met.queries,
                        "head": h_met.queries,
                        "delta": f"+{q_delta} ({q_pct:.0f}%)",
                    }
                )

        # 2. Plan flip regression: Index Scan -> Seq Scan.
        if (
            b_met.top_plan_node
            and b_met.top_plan_node.startswith("Index")
            and h_met.top_plan_node == "Seq Scan"
        ):
            regressions.append(
                {
                    "endpoint": endpoint,
                    "kind": "plan_regression",
                    "base": b_met.top_plan_node,
                    "head": h_met.top_plan_node,
                }
            )

        # 3. Latency regression: p95 must exceed both % and absolute ms thresholds.
        ms_delta = h_met.p95_ms - b_met.p95_ms
        pct_delta = ((ms_delta / b_met.p95_ms) * 100.0) if b_met.p95_ms > 0 else 0.0
        if ms_delta >= cfg.p95_min_abs_delta_ms and pct_delta >= cfg.p95_regression_pct:
            regressions.append(
                {
                    "endpoint": endpoint,
                    "kind": "p95_latency_regression",
                    "base": round(b_met.p95_ms, 2),
                    "head": round(h_met.p95_ms, 2),
                    "delta": f"+{ms_delta:.1f}ms ({pct_delta:.0f}%)",
                }
            )

        # 4. Buffer / temp spill regressions.
        if b_met.shared_blocks and h_met.shared_blocks is not None and h_met.shared_blocks >= b_met.shared_blocks * 2:
            regressions.append(
                {
                    "endpoint": endpoint,
                    "kind": "shared_blocks_doubled",
                    "base": b_met.shared_blocks,
                    "head": h_met.shared_blocks,
                }
            )
        if b_met.temp_written_blocks == 0 and h_met.temp_written_blocks:
            regressions.append(
                {
                    "endpoint": endpoint,
                    "kind": "new_temp_spill",
                    "base": 0,
                    "head": h_met.temp_written_blocks,
                }
            )

    return regressions
