"""Kahn's topological sort with two-pass nullable-cycle and self-FK handling."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from dbcheck.introspect.pg_catalog import ForeignKeyInfo, SchemaInfo


@dataclass
class DeferredFK:
    table: str
    fk: ForeignKeyInfo
    reason: str  # "self_reference" | "cycle_break"


@dataclass
class SeedPlan:
    order: list[str]
    deferred_fks: list[DeferredFK] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _fk_is_nullable(schema: SchemaInfo, table_name: str, fk: ForeignKeyInfo) -> bool:
    col_map = {c.name: c for c in schema.tables[table_name].columns}
    return all(not col_map[col].not_null for col in fk.columns if col in col_map)


def build_seed_plan(schema: SchemaInfo) -> SeedPlan:
    """Compute FK-safe insert order using Kahn's algorithm and nullable cycle breaking."""
    tables = sorted(schema.tables.keys())
    deferred: list[DeferredFK] = []
    warnings: list[str] = []

    # Active edges: list of (parent_table, child_table, fk)
    active_edges: list[tuple[str, str, ForeignKeyInfo]] = []
    for child_name in tables:
        tbl = schema.tables[child_name]
        for fk in tbl.foreign_keys:
            if fk.ref_table not in schema.tables:
                continue
            if fk.ref_table == child_name:
                deferred.append(DeferredFK(table=child_name, fk=fk, reason="self_reference"))
                continue
            active_edges.append((fk.ref_table, child_name, fk))

    placed: list[str] = []
    remaining: set[str] = set(tables)

    while remaining:
        # Compute in-degree strictly from remaining parents -> remaining children
        indegree: dict[str, int] = {t: 0 for t in remaining}
        adj: dict[str, list[str]] = {t: [] for t in remaining}
        for parent, child, _ in active_edges:
            if parent in remaining and child in remaining:
                indegree[child] += 1
                adj[parent].append(child)

        queue = deque(sorted(t for t, deg in indegree.items() if deg == 0))
        progressed = False
        while queue:
            node = queue.popleft()
            if node not in remaining:
                continue
            placed.append(node)
            remaining.remove(node)
            progressed = True
            for nxt in sorted(adj.get(node, [])):
                if nxt in remaining:
                    indegree[nxt] -= 1
                    if indegree[nxt] == 0:
                        queue.append(nxt)

        if not remaining:
            break

        if not progressed:
            # Break a cycle using a nullable FK inside the remaining subgraph.
            broken = False
            for idx, (parent, child, fk) in enumerate(active_edges):
                if parent in remaining and child in remaining and _fk_is_nullable(schema, child, fk):
                    deferred.append(DeferredFK(table=child, fk=fk, reason="cycle_break"))
                    active_edges.pop(idx)
                    broken = True
                    break
            if not broken:
                # Non-nullable cycle: emit explicit warning and fall back to alphabetical order.
                cycle_nodes = sorted(remaining)
                warnings.append(
                    f"NOT NULL FK cycle detected among {cycle_nodes}; "
                    "use seed.customSeedCommand or DEFERRABLE constraints."
                )
                placed.extend(cycle_nodes)
                break

    return SeedPlan(order=placed, deferred_fks=deferred, warnings=warnings)
