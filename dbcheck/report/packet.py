"""Render compact ~300-token JSON fix packets and 1-line PASS summaries."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from dbcheck.config.schema import RunReport


def build_compact_packet(report: RunReport, full_log_path: Path) -> dict[str, Any]:
    if not report.findings and not report.regressions and not report.inconclusive:
        return {
            "status": "PASS",
            "coverage": (
                f"{report.coverage.tables_hit}/{report.coverage.tables_total} tables, "
                f"{report.coverage.routes_hit}/{report.coverage.routes_total} routes"
            ),
            "full_log": str(full_log_path),
        }

    bugs: list[dict[str, Any]] = []
    for f in report.findings[:8]:
        item: dict[str, Any] = {
            "id": f.id,
            "suite": f.suite,
            "status": f.status,
            "endpoint": f.endpoint,
            "trigger": f.trigger,
            "evidence": f.evidence,
            "verify": f"dbcheck verify --id {f.id}",
        }
        if f.invariant:
            item["invariant"] = f.invariant
        if f.hot_sql:
            item["hot_sql"] = f.hot_sql[:180]
        if f.repro_confirm:
            item["repro_confirm"] = f.repro_confirm
        bugs.append(item)

    packet: dict[str, Any] = {
        "status": "FAIL" if report.findings or report.regressions else "INCONCLUSIVE",
        "bugs": bugs,
        "full_log": str(full_log_path),
    }
    if report.inconclusive:
        packet["inconclusive"] = [
            {"flow": p["flow"], "reason": p["inconclusive"]} for p in report.inconclusive[:3]
        ]
    if report.regressions:
        packet["regressions"] = report.regressions[:5]
    return packet


def format_output(report: RunReport, full_log_path: Path, as_json: bool = False) -> str:
    if as_json:
        return json.dumps(build_compact_packet(report, full_log_path), indent=2)
    if not report.findings and not report.regressions and not report.inconclusive:
        return (
            f"PASS: 0 bugs, 0 regressions, "
            f"{report.coverage.tables_hit}/{report.coverage.tables_total} tables, "
            f"{report.coverage.routes_hit}/{report.coverage.routes_total} routes. "
            f"Log: {full_log_path}"
        )
    return json.dumps(build_compact_packet(report, full_log_path), indent=2)
