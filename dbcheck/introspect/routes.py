"""Discover HTTP routes from OpenAPI files, FastAPI ASTs, or Express/Fastify regexes."""

from __future__ import annotations

import ast
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

HTTP_METHODS = ("get", "post", "put", "patch", "delete")


@dataclass(frozen=True)
class RouteInfo:
    method: str
    path: str
    source: str


def _openapi_routes_from_dict(data: dict, source: str) -> list[RouteInfo]:
    routes: list[RouteInfo] = []
    for route_path, methods in (data.get("paths") or {}).items():
        if not isinstance(methods, dict):
            continue
        for method in methods:
            if method.lower() in HTTP_METHODS:
                routes.append(RouteInfo(method=method.upper(), path=route_path, source=source))
    return routes


def _scan_openapi(
    repo_root: Path,
    openapi_file: str | None = None,
    openapi_url: str | None = None,
) -> list[RouteInfo]:
    routes: list[RouteInfo] = []
    candidates = [
        "openapi.json",
        "swagger.json",
        "docs/openapi.json",
        "api/openapi.json",
    ]
    if openapi_file:
        candidates.insert(0, openapi_file)
    seen_files: set[Path] = set()
    for filename in candidates:
        path = (repo_root / filename).resolve()
        if path in seen_files or not path.is_file():
            continue
        seen_files.add(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        routes.extend(_openapi_routes_from_dict(data, filename))
    if openapi_url:
        import httpx

        resp = httpx.get(openapi_url, timeout=10.0, trust_env=False)
        resp.raise_for_status()
        routes.extend(_openapi_routes_from_dict(resp.json(), openapi_url))
    return routes


def source_files(root: Path, suffixes: tuple[str, ...], skip: set[str]):
    """Prune dependency trees before walking them, including Windows junctions."""
    ignored = skip | {".git", ".dbcheck", ".venv", "node_modules", "__pycache__",
                      ".next", "vendor", ".tox", ".cache"}
    for base, dirs, files in os.walk(root):
        folder = Path(base)
        dirs[:] = [name for name in dirs if name not in ignored
                   and not getattr(os.path, "isjunction", lambda _: False)(folder / name)]
        for name in files:
            if name.endswith(suffixes):
                yield folder / name


def _scan_fastapi_ast(repo_root: Path) -> list[RouteInfo]:
    routes: list[RouteInfo] = []
    for py_file in sorted(source_files(repo_root, (".py",), {"dbcheck", "tests"})):
        rel_path = py_file.relative_to(repo_root)
        if set(rel_path.parts) & {".venv", "__pycache__", "node_modules", "dbcheck", "tests"}:
            continue
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except (OSError, SyntaxError):
            continue
        rel = rel_path.as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for dec in node.decorator_list:
                if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                    continue
                method = dec.func.attr.lower()
                if method not in HTTP_METHODS:
                    continue
                if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                    routes.append(
                        RouteInfo(
                            method=method.upper(),
                            path=dec.args[0].value,
                            source=f"{rel}:{node.lineno}",
                        )
                    )
    return routes


def _scan_js_routes(repo_root: Path) -> list[RouteInfo]:
    pattern = re.compile(r"\b(?:app|router)\.(get|post|put|patch|delete)\(\s*['\"]([^'\"]+)['\"]")
    routes: list[RouteInfo] = []
    for js_file in sorted(source_files(repo_root, (".js", ".ts", ".mjs"), {"dist", "build"})):
        rel_path = js_file.relative_to(repo_root)
        try:
            lines = js_file.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        rel = rel_path.as_posix()
        for idx, line in enumerate(lines, start=1):
            for match in pattern.finditer(line):
                routes.append(
                    RouteInfo(
                        method=match.group(1).upper(),
                        path=match.group(2),
                        source=f"{rel}:{idx}",
                    )
                )
    return routes


def discover_routes(
    repo_root: Path,
    *,
    openapi_file: str | None = None,
    openapi_url: str | None = None,
) -> list[RouteInfo]:
    """Return deduplicated HTTP routes discovered without importing target app code."""
    from dbcheck.introspect.django_routes import scan_django_drf_routes

    seen: set[tuple[str, str]] = set()
    all_routes = (
        _scan_openapi(repo_root, openapi_file=openapi_file, openapi_url=openapi_url)
        + _scan_fastapi_ast(repo_root)
        + _scan_js_routes(repo_root)
        + scan_django_drf_routes(repo_root)
    )
    unique: list[RouteInfo] = []
    for route in sorted(all_routes, key=lambda r: (r.path, r.method)):
        key = (route.method, route.path)
        if key not in seen:
            seen.add(key)
            unique.append(route)
    return unique
