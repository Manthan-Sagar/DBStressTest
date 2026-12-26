"""HTTP flow execution, variable interpolation, JSONPath-lite extraction, and SQL invariants."""

from __future__ import annotations

import copy
import random
import re
import string
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
import psycopg

from dbcheck.config.schema import FlowStep, InvariantSpec

_VAR_RE = re.compile(r"\$\{([A-Za-z0-9_.\-]+)\}")
_PG_PARAM_RE = re.compile(r"\$(\d+)")


def set_query_param(path: str, param: str, value: Any) -> str:
    parts = urlsplit(path)
    items = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != param]
    items.append((param, str(value)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(items), parts.fragment))


def _rand_token(length: int = 8) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))


def resolve_template(value: Any, ctx: dict[str, Any]) -> Any:
    """Recursively substitute ${var} placeholders using the flow context."""
    if isinstance(value, str):
        full = _VAR_RE.fullmatch(value)
        if full:
            key = full.group(1)
            if key == "rand":
                return _rand_token()
            if key in ctx:
                return ctx[key]
        def _repl(match: re.Match[str]) -> str:
            key = match.group(1)
            if key == "rand":
                return _rand_token()
            return str(ctx.get(key, match.group(0)))
        return _VAR_RE.sub(_repl, value)
    if isinstance(value, dict):
        return {k: resolve_template(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve_template(item, ctx) for item in value]
    return copy.deepcopy(value)


def extract_json_path(data: Any, expr: str) -> Any:
    """Extract a value via simple JSONPath expressions such as $.user.id or $.items[0].id."""
    if expr == "$":
        return data
    path = expr[2:] if expr.startswith("$.") else expr.lstrip("$")
    cur: Any = data
    for token in path.split("."):
        if not token:
            continue
        match = re.fullmatch(r"([A-Za-z0-9_\-]+)?(?:\[(\d+)\])?", token)
        if not match:
            return None
        field_name, index_str = match.group(1), match.group(2)
        if field_name:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(field_name)
        if index_str is not None:
            idx = int(index_str)
            if not isinstance(cur, list) or idx >= len(cur):
                return None
            cur = cur[idx]
    return cur


def set_json_path(body: Any, path: str, value: Any) -> dict[str, Any]:
    """Return a deep copy of body with a dotted JSON path set to value."""
    parts = [p.strip() for p in path.removeprefix("$.").split(".") if p.strip()]
    if not parts:
        raise ValueError(f"Invalid JSON body path: {path!r}")
    out = copy.deepcopy(body) if isinstance(body, dict) else {}
    cur: dict[str, Any] = out
    for seg in parts[:-1]:
        nxt = cur.get(seg)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[seg] = nxt
        cur = nxt
    cur[parts[-1]] = value
    return out


def _convert_pg_params(sql_text: str, params: list[Any]) -> tuple[str, list[Any]]:
    ordered: list[Any] = []

    def _repl(match: re.Match[str]) -> str:
        idx = int(match.group(1)) - 1
        ordered.append(params[idx] if 0 <= idx < len(params) else None)
        return "%s"

    # Escape literal '%' (e.g. LIKE 'race-%') before inserting '%s' placeholders so psycopg
    # treats them as literal characters when parameters are bound.
    escaped = sql_text.replace("%", "%%")
    converted = _PG_PARAM_RE.sub(_repl, escaped)
    if not ordered:
        return sql_text, []
    return converted, ordered


def check_status(step: FlowStep, response: httpx.Response) -> httpx.Response:
    if response.status_code not in step.expect_status:
        raise RuntimeError(
            f"{step.id}: expected HTTP {step.expect_status}, got {response.status_code}"
        )
    return response


async def execute_step(
    client: httpx.AsyncClient,
    step: FlowStep,
    ctx: dict[str, Any],
    override_body: dict[str, Any] | None = None,
    override_path: str | None = None,
    called_endpoints: list[tuple[str, str]] | None = None,
) -> httpx.Response:
    path = override_path if override_path is not None else resolve_template(step.path, ctx)
    headers = resolve_template(step.headers, ctx)
    body = (
        resolve_template(override_body, ctx)
        if override_body is not None
        else (resolve_template(step.body, ctx) if step.body is not None else None)
    )
    if called_endpoints is not None:
        called_endpoints.append((step.method, str(path)))

    kwargs: dict[str, Any] = {"headers": headers}
    if body is not None and step.method in ("POST", "PUT", "PATCH"):
        kwargs["json"] = body
    resp = await client.request(step.method, str(path), **kwargs)

    check_status(step, resp)
    if step.extract and resp.status_code < 400:
        try:
            payload = resp.json()
        except ValueError:
            payload = None
        if payload is not None:
            for var_name, jp in step.extract.items():
                val = extract_json_path(payload, jp)
                if val is not None:
                    ctx[var_name] = val
    return resp


def run_setup_sql(dsn: str, sql_text: str, ctx: dict[str, Any]) -> None:
    resolved = resolve_template(sql_text, ctx)
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(str(resolved))


def check_invariants(
    dsn: str,
    invariants: list[InvariantSpec],
    ctx: dict[str, Any],
) -> list[tuple[str, Any, Any]]:
    """Run SQL invariant checks. Returns list of (invariant_id, actual, expected) violations."""
    violations: list[tuple[str, Any, Any]] = []
    if not invariants:
        return violations
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            for inv in invariants:
                resolved_params = [resolve_template(p, ctx) for p in inv.params]
                stmt, ordered = _convert_pg_params(inv.sql, resolved_params)
                cur.execute(stmt, ordered or None)
                row = cur.fetchone()
                actual = row[0] if row else None
                expected = resolve_template(inv.expect, ctx)
                # Compare numerically when possible so Decimal("0.00") == 0.
                equal = False
                if actual == expected:
                    equal = True
                else:
                    try:
                        equal = float(actual) == float(expected)  # type: ignore[arg-type]
                    except (TypeError, ValueError):
                        equal = False
                if not equal:
                    violations.append((inv.id, actual, expected))
    return violations


def snapshot_pg_stat_statements(dsn: str) -> dict[int, dict[str, Any]]:
    """Read cumulative pg_stat_statements counters scoped strictly to the current database."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT
                    s.queryid,
                    s.calls,
                    s.total_exec_time,
                    s.shared_blks_hit + s.shared_blks_read AS shared_blocks,
                    s.temp_blks_written,
                    s.query
                FROM pg_stat_statements s
                JOIN pg_database d ON d.oid = s.dbid
                WHERE d.datname = current_database()
                """
            )
            snap: dict[int, dict[str, Any]] = {}
            for queryid, calls, total_ms, shared_blks, temp_blks, query in cur.fetchall():
                qstr = str(query)
                low = qstr.lower()
                if "pg_stat_statements" in low or "pg_stat_activity" in low or "pg_stat_user_tables" in low:
                    continue
                if "dbcheck_marker" in low or "_dbcheck_marker" in low or "pg_reload_conf" in low:
                    continue
                snap[int(queryid)] = {
                    "calls": int(calls),
                    "total_exec_time": float(total_ms),
                    "shared_blocks": int(shared_blks),
                    "temp_blks_written": int(temp_blks),
                    "query": qstr,
                }
            return snap


def diff_pg_stat_statements(
    before: dict[int, dict[str, Any]],
    after: dict[int, dict[str, Any]],
) -> tuple[int, int, int, list[dict[str, Any]]]:
    """Return (total_calls, total_shared_blocks, total_temp_written, per_query_deltas)."""
    deltas: list[dict[str, Any]] = []
    total_calls = 0
    total_shared = 0
    total_temp = 0
    for qid, aval in after.items():
        bval = before.get(qid, {})
        calls = aval["calls"] - bval.get("calls", 0)
        if calls <= 0:
            continue
        shared = aval["shared_blocks"] - bval.get("shared_blocks", 0)
        temp = aval["temp_blks_written"] - bval.get("temp_blks_written", 0)
        exec_ms = aval["total_exec_time"] - bval.get("total_exec_time", 0.0)
        total_calls += calls
        total_shared += max(0, shared)
        total_temp += max(0, temp)
        deltas.append(
            {
                "queryid": qid,
                "calls": calls,
                "exec_ms": round(max(0.0, exec_ms), 3),
                "shared_blocks": max(0, shared),
                "temp_written": max(0, temp),
                "query": aval["query"],
            }
        )
    deltas.sort(key=lambda d: (d["calls"], d["exec_ms"]), reverse=True)
    return total_calls, total_shared, total_temp, deltas


def startup_probe(suite: str, before: dict, after: dict) -> dict[str, Any]:
    """Record startup through readiness separately from endpoint measurements."""
    calls, _, _, deltas = diff_pg_stat_statements(before, after)
    repeated = []
    for query in deltas:
        if query["calls"] < 100:
            break
        # Keep operation and relation identifiers only. Never archive literals or
        # infer N+1 from repetition alone without an independent scale comparison.
        match = re.match(r'(?is)^\s*(SELECT\b.*?\bFROM|UPDATE|INSERT INTO|DELETE FROM)\s+"?([\w.]+)', query["query"])
        if match and not match[2].lower().startswith(("pg_", "information_schema")):
            repeated.append({"operation": match[1].split()[0].upper(),
                             "relation": match[2], "calls": query["calls"]})
        if len(repeated) == 5:
            break
    return {"mode": "startup", "suite": suite, "queries": calls, "repeated": repeated}
