"""Render dbcheck.init.md briefing from live pg_catalog metadata and routes."""

from __future__ import annotations

from dbcheck.introspect.pg_catalog import SchemaInfo
from dbcheck.introspect.routes import RouteInfo

ON_DELETE_LABELS = {
    "a": "NO ACTION",
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}


def render_init_brief(schema: SchemaInfo, routes: list[RouteInfo]) -> str:
    lines: list[str] = [
        "# dbcheck.init.md",
        "",
        f"schemaHash: `{schema.schema_hash}`",
        f"postgresVersion: `{schema.pg_version}`",
        "",
        "## Tables",
    ]
    for name in sorted(schema.tables):
        tbl = schema.tables[name]
        lines.append(f"### `{name}`")
        for col in tbl.columns:
            flags: list[str] = []
            if col.not_null:
                flags.append("NOT NULL")
            if col.name in tbl.primary_key:
                flags.append("PK")
            if col.is_identity or col.is_serial:
                flags.append("AUTO")
            if col.default:
                flags.append(f"DEFAULT {col.default}")
            flag_str = f" ({', '.join(flags)})" if flags else ""
            lines.append(f"- `{col.name}`: `{col.data_type}`{flag_str}")
        for fk in tbl.foreign_keys:
            action = ON_DELETE_LABELS.get(fk.on_delete, fk.on_delete)
            lines.append(
                f"- FK `{','.join(fk.columns)}` -> `{fk.ref_table}({','.join(fk.ref_columns)})` ON DELETE {action}"
            )
        for uq in tbl.unique_sets:
            lines.append(f"- UNIQUE (`{', '.join(uq)}`)")
        for ck in tbl.checks:
            lines.append(f"- {ck.definition}")
        for ix in tbl.indexes:
            if ix.is_primary:
                continue
            uq_tag = "UNIQUE " if ix.is_unique else ""
            lines.append(f"- INDEX {uq_tag}`{ix.name}` ({', '.join(ix.columns)})")
        if tbl.triggers:
            lines.append(f"- TRIGGERS: {', '.join(tbl.triggers)}")
        lines.append("")

    lines.append("## Schema Lints")
    if not schema.lints:
        lines.append("- (none detected)")
    for lint in schema.lints:
        lines.append(f"- {lint}")
    lines.append("")

    lines.append("## Discovered HTTP Routes")
    if not routes:
        lines.append("- (no routes detected automatically)")
    for route in routes:
        lines.append(f"- `{route.method} {route.path}` (`{route.source}`)")

    lines.extend(
        [
            "",
            "## Checklist for `dbcheck.flows.json`",
            "- Copy `schemaHash` above verbatim into `dbcheck.flows.json`.",
            "- Cover every table and route listed above (or note why a route is excluded).",
            "- Add `invariants` SQL checks for balance, ledger conservation, stock, or status rules.",
            "- Attach `attack` modes where relevant: `same_key_burst`, `deadlock_pair`, `dual_limit`, `explain_probe`, `boundary`, `cascade_delete`, `pool_leak`.",
            '- For a burst invariant use "expect":"${accepted}" to match successful writes, or "${concurrency}" for all workers. Set workerVars to one dictionary per worker for distinct inputs. Use invariantClass="invariant_violation" for business rules other than lost updates.',
            '- For dual_limit set resultsPath to the returned array (e.g. "items", "data.results" or "$"). Both probes must return a positive and increasing number of items. For POST/PUT/PATCH endpoints reading the limit from JSON, set limitBodyPath (e.g. "limit" or "variables.first").',
            '- For stable offset lists with unique IDs use `"attack":{"mode":"pagination","resultsPath":"results","identity":"id","pageSize":10,"maxPages":3}`. Set limitParam and offsetParam for other parameter names. For scalar cursors use cursorParam and cursorPath (or cursorBodyPath + limitBodyPath on POST/GraphQL). For numbered pages use pageParam (or pageBodyPath on POST). Enable uniqueIds only if each entity may occur once, including within a page. Optionally set totalPath + totalSql to verify API totals and expectedIdsSql to verify ordered completeness (catching cursor skips and soft-delete leaks).',
            "- Verify routes and authentication against the app. Static discovery can miss dynamic registrations.",
            "- For migration-created data, configure seed.customSeedCommand to populate the managed template instead of generic COPY. The command must handle each requested DBCHECK_TEMPLATE (scale or boundary).",
        ]
    )
    return "\n".join(lines) + "\n"
