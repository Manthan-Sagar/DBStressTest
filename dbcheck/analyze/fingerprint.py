"""SQL normalization and deterministic finding fingerprinting."""

from __future__ import annotations

import hashlib
import re

import sqlglot
from sqlglot import exp

_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_STR_LIT_RE = re.compile(r"'(?:''|[^'])*'")
_NUM_LIT_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_PARAM_RE = re.compile(r"\$\d+")
_IN_LIST_RE = re.compile(r"\bin\s*\(\s*\$\?(?:\s*,\s*\$\?)+\s*\)", re.IGNORECASE)
_WS_RE = re.compile(r"\s+")


def normalize_sql(sql_text: str) -> str:
    """Normalize SQL by stripping comments, masking literals/params, and collapsing IN lists."""
    cleaned = _COMMENT_RE.sub(" ", sql_text).strip()
    if not cleaned:
        return ""
    try:
        parsed = sqlglot.parse_one(cleaned, read="postgres")
        for node in list(parsed.find_all(exp.Literal)):
            node.replace(exp.Parameter(this=exp.Var(this="?")))
        normalized = parsed.sql(dialect="postgres").lower()
    except Exception:
        normalized = cleaned.lower()
        normalized = _STR_LIT_RE.sub("$?", normalized)
        normalized = _PARAM_RE.sub("$?", normalized)
        normalized = _NUM_LIT_RE.sub("$?", normalized)

    normalized = _PARAM_RE.sub("$?", normalized)
    normalized = normalized.replace("$?", "$?")
    normalized = _IN_LIST_RE.sub("in (...)", normalized)
    return _WS_RE.sub(" ", normalized).strip()


def make_finding_id(finding_class: str, endpoint: str, normalized_sql: str = "") -> str:
    """Generate a stable 8-hex-suffixed finding identifier across commits."""
    payload = f"{finding_class}|{endpoint}|{normalized_sql}".encode("utf-8")
    digest = hashlib.sha1(payload).hexdigest()[:8]
    return f"{finding_class}_{digest}"
