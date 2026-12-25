"""Bounded sqlglot parser for simple PostgreSQL CHECK constraints."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp


@dataclass
class ColumnDomain:
    min_value: float | None = None
    max_value: float | None = None
    min_inclusive: bool = True
    max_inclusive: bool = True
    allowed_values: list[Any] = field(default_factory=list)


def _extract_literal(node: exp.Expression) -> Any | None:
    if isinstance(node, exp.Literal):
        if node.is_int:
            return int(node.this)
        if node.is_number:
            return float(node.this)
        return str(node.this)
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and node.this.is_number:
        return -float(node.this.this) if "." in node.this.this else -int(node.this.this)
    return None


def _unwrap_cast(node: exp.Expression) -> exp.Expression:
    while isinstance(node, (exp.Cast, exp.Paren)):
        node = node.this
    return node


def _walk_check_expr(
    node: exp.Expression,
    domains: dict[str, ColumnDomain],
    warnings: list[str],
    raw_sql: str,
) -> None:
    node = _unwrap_cast(node)
    if isinstance(node, exp.And):
        _walk_check_expr(node.left, domains, warnings, raw_sql)
        _walk_check_expr(node.right, domains, warnings, raw_sql)
        return

    if isinstance(node, exp.In):
        col_expr = _unwrap_cast(node.this)
        if isinstance(col_expr, exp.Column):
            vals = []
            for item in node.expressions:
                lit = _extract_literal(_unwrap_cast(item))
                if lit is not None:
                    vals.append(lit)
            if vals:
                domains.setdefault(col_expr.name, ColumnDomain()).allowed_values = vals
                return

    if isinstance(node, exp.EQ) and isinstance(_unwrap_cast(node.left), exp.Column):
        col = _unwrap_cast(node.left).name
        if isinstance(_unwrap_cast(node.right), exp.Array):
            vals = [
                _extract_literal(_unwrap_cast(e))
                for e in _unwrap_cast(node.right).expressions
            ]
            vals = [v for v in vals if v is not None]
            if vals:
                domains.setdefault(col, ColumnDomain()).allowed_values = vals
                return

    if isinstance(node, exp.EQ) and node.right.key == "array":
        return

    if isinstance(node, (exp.GTE, exp.GT, exp.LTE, exp.LT)):
        left = _unwrap_cast(node.left)
        right = _unwrap_cast(node.right)
        lit = _extract_literal(right)
        if isinstance(left, exp.Column) and isinstance(lit, (int, float)):
            dom = domains.setdefault(left.name, ColumnDomain())
            if isinstance(node, (exp.GTE, exp.GT)):
                dom.min_value = float(lit)
                dom.min_inclusive = isinstance(node, exp.GTE)
            else:
                dom.max_value = float(lit)
                dom.max_inclusive = isinstance(node, exp.LTE)
            return

    # Postgres emits `status = ANY (ARRAY['a'::text, 'b'::text])`
    if isinstance(node, exp.EQ) and isinstance(_unwrap_cast(node.right), exp.Any):
        col_expr = _unwrap_cast(node.left)
        any_expr = _unwrap_cast(node.right)
        inner = _unwrap_cast(any_expr.this)
        if isinstance(col_expr, exp.Column) and isinstance(inner, exp.Array):
            vals = []
            for item in inner.expressions:
                lit = _extract_literal(_unwrap_cast(item))
                if lit is not None:
                    vals.append(lit)
            if vals:
                domains.setdefault(col_expr.name, ColumnDomain()).allowed_values = vals
                return

    # Fallback: warn instead of looping on complex CHECK expressions.
    warnings.append(f"Complex CHECK not fully modeled: {raw_sql}")


def parse_table_checks(check_defs: list[str]) -> tuple[dict[str, ColumnDomain], list[str]]:
    domains: dict[str, ColumnDomain] = {}
    warnings: list[str] = []
    for raw in check_defs:
        inner = raw.strip()
        if inner.upper().startswith("CHECK"):
            inner = inner[5:].strip()
        try:
            expr = sqlglot.parse_one(inner, read="postgres")
        except Exception:
            warnings.append(f"Could not parse CHECK expression: {raw}")
            continue
        _walk_check_expr(expr, domains, warnings, raw)
    return domains, warnings
