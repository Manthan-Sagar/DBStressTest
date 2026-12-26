"""Extract compact bottleneck nodes from EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) plans."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass
class BottleneckNode:
    node_type: str
    relation_name: str | None
    actual_rows: float
    rows_removed_by_filter: float
    rows_removed_ratio: float
    shared_hit_blocks: int
    shared_read_blocks: int
    temp_read_blocks: int
    temp_written_blocks: int
    actual_total_time_ms: float
    own_temp_read_blocks: int
    own_temp_written_blocks: int
    filter_expr: str | None = None
    index_cond: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _walk_plan(node: dict[str, Any], out: list[BottleneckNode]) -> None:
    actual_rows = float(node.get("Actual Rows", 0) or 0)
    removed = float(node.get("Rows Removed by Filter", 0) or 0)
    loops = float(node.get("Actual Loops", 1) or 1)
    total_rows = actual_rows * loops
    total_removed = removed * loops
    denom = total_rows + total_removed
    ratio = (total_removed / denom) if denom > 0 else 0.0

    # PostgreSQL includes child buffer counters in the parent's totals.
    children = [c for c in node.get("Plans") or [] if isinstance(c, dict)]

    def exclusive(counter: str) -> int:
        inherited = sum(int(c.get(counter) or 0) for c in children)
        return max(0, int(node.get(counter) or 0) - inherited)

    out.append(
        BottleneckNode(
            node_type=str(node.get("Node Type", "Unknown")),
            relation_name=node.get("Relation Name"),
            actual_rows=round(total_rows, 1),
            rows_removed_by_filter=round(total_removed, 1),
            rows_removed_ratio=round(ratio, 3),
            shared_hit_blocks=int(node.get("Shared Hit Blocks", 0) or 0),
            shared_read_blocks=int(node.get("Shared Read Blocks", 0) or 0),
            temp_read_blocks=int(node.get("Temp Read Blocks", 0) or 0),
            temp_written_blocks=int(node.get("Temp Written Blocks", 0) or 0),
            actual_total_time_ms=round(float(node.get("Actual Total Time", 0) or 0), 3),
            own_temp_read_blocks=exclusive("Temp Read Blocks"),
            own_temp_written_blocks=exclusive("Temp Written Blocks"),
            filter_expr=node.get("Filter"),
            index_cond=node.get("Index Cond"),
        )
    )
    for child in children:
        _walk_plan(child, out)


def extract_plan_nodes(explain_doc: dict[str, Any]) -> list[BottleneckNode]:
    """Flatten an EXPLAIN JSON object (auto_explain or direct EXPLAIN FORMAT JSON)."""
    root = explain_doc.get("Plan")
    if not isinstance(root, dict):
        return []
    nodes: list[BottleneckNode] = []
    _walk_plan(root, nodes)
    return nodes


def find_bottlenecks(
    explain_doc: dict[str, Any],
    seq_scan_min_rows: int = 5000,
    rows_removed_ratio_threshold: float = 0.85,
) -> list[dict[str, Any]]:
    """Return offending EXPLAIN nodes with reason tags."""
    nodes = extract_plan_nodes(explain_doc)
    flagged: list[dict[str, Any]] = []
    for n in nodes:
        reasons: list[str] = []
        scanned = n.actual_rows + n.rows_removed_by_filter
        # A scan returning a large fraction of a relation can be the cheapest plan.
        selective = n.rows_removed_ratio >= rows_removed_ratio_threshold and n.rows_removed_by_filter >= 100
        if n.node_type == "Seq Scan" and scanned >= seq_scan_min_rows and selective:
            reasons.append("seq_scan_large_table")
        # Do not reintroduce small sequential scans under a second finding class.
        if selective and (n.node_type != "Seq Scan" or scanned >= seq_scan_min_rows):
            reasons.append("high_rows_removed_ratio")
        if n.own_temp_read_blocks or n.own_temp_written_blocks:
            reasons.append("temp_disk_spill")
        if reasons:
            entry = n.to_dict()
            entry["reasons"] = reasons
            if explain_doc.get("Query Text"):
                entry["query_text"] = str(explain_doc["Query Text"])
            flagged.append(entry)
    flagged.sort(
        key=lambda x: (
            x["own_temp_written_blocks"],
            x["own_temp_read_blocks"],
            x["node_type"] == "Seq Scan",
            x["rows_removed_by_filter"],
            x["actual_total_time_ms"],
        ),
        reverse=True,
    )
    return flagged[:2]


def summarize_top_node(explain_doc: dict[str, Any]) -> tuple[str | None, int, int, float]:
    """Return (top_node_type, shared_blocks, temp_written_blocks, max_rows_removed_ratio)."""
    nodes = extract_plan_nodes(explain_doc)
    if not nodes:
        return None, 0, 0, 0.0
    root = nodes[0]
    shared = root.shared_hit_blocks + root.shared_read_blocks
    temp_w = max(n.temp_written_blocks for n in nodes)
    max_ratio = max(n.rows_removed_ratio for n in nodes)
    # Prefer reporting Seq Scan if present anywhere inside the plan.
    seq = next((n for n in nodes if n.node_type == "Seq Scan"), root)
    return seq.node_type, shared, temp_w, max_ratio
