"""Compute table and HTTP route coverage from live stats and executed flow paths."""

from __future__ import annotations

import re

from dbcheck.config.schema import CoverageReport
from dbcheck.introspect.pg_catalog import SchemaInfo
from dbcheck.introspect.routes import RouteInfo


def _route_to_regex(route_path: str) -> re.Pattern[str]:
    clean = route_path.split("?")[0]
    # Convert both FastAPI {param} and Express :param segments to wildcard matchers.
    pattern = re.sub(r"\{[^}]+\}|:[A-Za-z_][A-Za-z0-9_]*", r"[^/]+", clean)
    return re.compile(rf"^{pattern}/?$")


def compute_coverage(
    schema: SchemaInfo,
    routes: list[RouteInfo],
    table_deltas: dict[str, dict[str, int]],
    called_endpoints: list[tuple[str, str]],
) -> CoverageReport:
    all_tables = sorted(schema.tables.keys())
    hit_tables = sorted(t for t in all_tables if t in table_deltas)
    untested_tables = [t for t in all_tables if t not in table_deltas]

    route_keys = [f"{r.method} {r.path}" for r in routes]
    hit_routes: set[str] = set()
    # A literal action such as /bookmarks/shared/ also matches /bookmarks/{pk}/.
    # Attribute each request to the most specific matching route only.
    candidates = sorted(routes, key=lambda r: r.path.count("{") + r.path.count(":"))
    patterns = [(r, _route_to_regex(r.path)) for r in candidates]
    for method, raw_path in called_endpoints:
        path_only = raw_path.split("?")[0]
        for route, regex in patterns:
            if method.upper() == route.method.upper() and regex.match(path_only):
                hit_routes.add(f"{route.method} {route.path}")
                break
    untested_routes = [rk for rk in route_keys if rk not in hit_routes]

    return CoverageReport(
        tablesHit=len(hit_tables),
        tablesTotal=len(all_tables),
        untestedTables=untested_tables,
        routesHit=len(hit_routes),
        routesTotal=len(route_keys),
        untestedRoutes=untested_routes,
    )
