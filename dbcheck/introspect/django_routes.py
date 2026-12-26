"""Static AST discovery for Django REST Framework router routes."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from dbcheck.introspect.routes import HTTP_METHODS, RouteInfo, source_files

SKIP_DIRS = {".venv", "venv", "__pycache__", "node_modules", "dbcheck", "tests", "tests_e2e", "migrations"}
DJANGO_URL_MODS = {"django.urls", "django.urls.conf", "django.conf.urls"}
ROUTER_MODS = {"rest_framework.routers", "rest_framework"}
VIEWSET_MODS = {"rest_framework.viewsets", "rest_framework"}
MIXIN_MODS = {"rest_framework.mixins", "rest_framework"}
ACTION_MODS = {"rest_framework.decorators", "rest_framework"}
ROUTER_CLASSES = {"SimpleRouter", "DefaultRouter"}
VIEWSET_BASES = {"ViewSet", "GenericViewSet", "ReadOnlyModelViewSet", "ModelViewSet"}

MIXIN_METHODS: dict[str, tuple[tuple[str, bool], ...]] = {
    "ListModelMixin": (("GET", False),),
    "CreateModelMixin": (("POST", False),),
    "RetrieveModelMixin": (("GET", True),),
    "UpdateModelMixin": (("PUT", True), ("PATCH", True)),
    "DestroyModelMixin": (("DELETE", True),),
    "ReadOnlyModelViewSet": (("GET", False), ("GET", True)),
    "ModelViewSet": (
        ("GET", False),
        ("POST", False),
        ("GET", True),
        ("PUT", True),
        ("PATCH", True),
        ("DELETE", True),
    ),
}
ACTION_METHOD_MAP: dict[str, tuple[str, bool]] = {
    "list": ("GET", False),
    "create": ("POST", False),
    "retrieve": ("GET", True),
    "update": ("PUT", True),
    "partial_update": ("PATCH", True),
    "destroy": ("DELETE", True),
}
_CONVERTER_RE = re.compile(r"<(?:[A-Za-z_][A-Za-z0-9_]*:)?([A-Za-z_][A-Za-z0-9_]*)>")
_REGEX_META_RE = re.compile(r"[\\.+*?()\[\]{}|]")


@dataclass
class _RouterDef:
    trailing_slash: bool = True
    registrations: list[tuple[str, tuple[str, str], int]] = field(default_factory=list)


@dataclass
class _ModuleInfo:
    name: str
    path: Path
    rel_path: str
    is_package: bool
    tree: ast.Module
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    classes: dict[str, ast.ClassDef] = field(default_factory=dict)
    routers: dict[str, _RouterDef] = field(default_factory=dict)


@dataclass(frozen=True)
class _RawRoute:
    method: str
    rel_path: str
    trailing_slash: bool
    source: str


def _str_const(node: ast.expr | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _bool_const(node: ast.expr | None) -> bool | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, bool) else None


def _str_seq(node: ast.expr | None) -> list[str] | None:
    if not isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return None
    out: list[str] = []
    for elt in node.elts:
        val = _str_const(elt)
        if val is None:
            return None
        out.append(val.lower())
    return out


def _convert_django_path(segment: str) -> str:
    return _CONVERTER_RE.sub(r"{\1}", segment)


def _join_url_path(parts: list[str], trailing_slash: bool) -> str:
    segs = [p.strip("/") for p in parts if p and p.strip("/")]
    if not segs:
        return "/"
    joined = "/" + "/".join(_convert_django_path(s) for s in segs)
    return f"{joined}/" if trailing_slash else joined


class _DjangoScanner:
    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root
        self._modules: dict[str, _ModuleInfo | None] = {}
        self._urlpatterns_cache: dict[str, list[_RawRoute]] = {}

    def _module_file(self, mod_name: str) -> tuple[Path, bool] | None:
        parts = mod_name.split(".")
        if not all(part.isidentifier() for part in parts):
            return None
        pkg_init = self.repo_root.joinpath(*parts, "__init__.py")
        if pkg_init.is_file():
            return pkg_init, True
        py_file = self.repo_root.joinpath(*parts[:-1], f"{parts[-1]}.py")
        if py_file.is_file():
            return py_file, False
        return None

    def _load_module(self, mod_name: str) -> _ModuleInfo | None:
        if mod_name in self._modules:
            return self._modules[mod_name]
        found = self._module_file(mod_name)
        if found is None:
            self._modules[mod_name] = None
            return None
        path, is_package = found
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        except (OSError, SyntaxError):
            self._modules[mod_name] = None
            return None
        rel_path = path.relative_to(self.repo_root).as_posix()
        info = _ModuleInfo(name=mod_name, path=path, rel_path=rel_path, is_package=is_package, tree=tree)
        self._index_imports_and_defs(info)
        self._modules[mod_name] = info
        self._index_routers(info)
        return info

    def _resolve_import_base(self, mod_name: str, is_package: bool, level: int, module: str | None) -> str:
        if level == 0:
            return module or ""
        pkg = mod_name.split(".") if is_package else mod_name.split(".")[:-1]
        up = level - 1
        base = pkg[: len(pkg) - up] if up > 0 else pkg
        return ".".join([*base, module]) if module else ".".join(base)

    def _index_imports_and_defs(self, info: _ModuleInfo) -> None:
        for node in info.tree.body:
            if isinstance(node, ast.ImportFrom):
                base = self._resolve_import_base(info.name, info.is_package, node.level, node.module)
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    local = alias.asname or alias.name
                    info.imports[local] = (base, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    local = alias.asname or alias.name.split(".")[0]
                    target = alias.name if alias.asname else alias.name.split(".")[0]
                    info.imports[local] = (target, None)
            elif isinstance(node, ast.ClassDef):
                info.classes[node.name] = node

    def _attr_chain(self, expr: ast.expr) -> list[str] | None:
        parts: list[str] = []
        cur: ast.expr = expr
        while isinstance(cur, ast.Attribute):
            parts.append(cur.attr)
            cur = cur.value
        if isinstance(cur, ast.Name):
            parts.append(cur.id)
            parts.reverse()
            return parts
        return None

    def _resolve_ref(self, info: _ModuleInfo, expr: ast.expr) -> tuple[str, str | None] | None:
        chain = self._attr_chain(expr)
        if not chain:
            return None
        head, rest = chain[0], chain[1:]
        if head in info.imports:
            mod, sym = info.imports[head]
            if sym is not None:
                if not rest:
                    return mod, sym
                # Handle `from pkg import submod as alias; alias.attr`.
                sub_mod = f"{mod}.{sym}" if mod else sym
                if self._module_file(sub_mod) is not None:
                    return self._walk_module_chain(sub_mod, rest)
                return sub_mod, ".".join(rest)
            return self._walk_module_chain(mod, rest)
        if not rest:
            return info.name, head
        return None

    def _walk_module_chain(self, mod: str, rest: list[str]) -> tuple[str, str | None]:
        cur = mod
        for idx, part in enumerate(rest):
            candidate = f"{cur}.{part}" if cur else part
            if self._module_file(candidate) is not None:
                cur = candidate
                continue
            return cur, ".".join(rest[idx:])
        return cur, None

    def _is_ref_in(self, info: _ModuleInfo, expr: ast.expr, mods: set[str], names: set[str]) -> bool:
        resolved = self._resolve_ref(info, expr)
        if resolved is None:
            return False
        mod, sym = resolved
        return mod in mods and sym in names

    def _index_routers(self, info: _ModuleInfo) -> None:
        for node in info.tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                val = node.value
                if isinstance(val, ast.Call) and self._is_ref_in(info, val.func, ROUTER_MODS, ROUTER_CLASSES):
                    trailing = True
                    for kw in val.keywords:
                        if kw.arg == "trailing_slash":
                            parsed = _bool_const(kw.value)
                            if parsed is not None:
                                trailing = parsed
                    info.routers[node.targets[0].id] = _RouterDef(trailing_slash=trailing)
            elif (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and isinstance(node.value.func, ast.Attribute)
                and node.value.func.attr == "register"
                and isinstance(node.value.func.value, ast.Name)
            ):
                router = info.routers.get(node.value.func.value.id)
                if router is None:
                    continue
                call = node.value
                kw_map = {kw.arg: kw.value for kw in call.keywords if kw.arg}
                prefix_node = call.args[0] if len(call.args) >= 1 else kw_map.get("prefix")
                vs_node = call.args[1] if len(call.args) >= 2 else kw_map.get("viewset")
                prefix = _str_const(prefix_node)
                if prefix is None or vs_node is None:
                    continue
                vs_ref = self._resolve_ref(info, vs_node)
                if vs_ref is None or vs_ref[1] is None or "." in vs_ref[1]:
                    continue
                router.registrations.append((prefix, (vs_ref[0], vs_ref[1]), call.lineno))

    def _resolve_symbol(self, mod_name: str, cls_name: str, seen: frozenset[tuple[str, str]]) -> tuple[_ModuleInfo, ast.ClassDef] | None:
        key = (mod_name, cls_name)
        if key in seen:
            return None
        info = self._load_module(mod_name)
        if info is None:
            return None
        if cls_name in info.classes:
            return info, info.classes[cls_name]
        imp = info.imports.get(cls_name)
        if imp is not None and imp[1] is not None:
            return self._resolve_symbol(imp[0], imp[1], seen | {key})
        return None

    def _inspect_viewset(
        self,
        mod_name: str,
        cls_name: str,
        seen: frozenset[tuple[str, str]] = frozenset(),
    ) -> tuple[bool, set[tuple[str, bool]], dict[str, tuple[list[str], bool, str, str]], str, str | None, dict[tuple[str, bool], str], set[str] | None]:
        """Collect ViewSet capability flags, mixin routes, @action routes, lookup param, and allowed methods."""
        empty_actions: dict[str, tuple[list[str], bool, str, str]] = {}
        target = self._resolve_symbol(mod_name, cls_name, seen)
        if target is None:
            return False, set(), empty_actions, "pk", None, {}, None
        info, cls_node = target
        seen_next = seen | {(info.name, cls_node.name)}

        is_viewset = False
        mixin_routes: set[tuple[str, bool]] = set()
        actions: dict[str, tuple[list[str], bool, str, str]] = {}
        lookup_kwarg: str | None = None
        lookup_field: str | None = None
        method_sources: dict[tuple[str, bool], str] = {}
        allowed_methods: set[str] | None = None

        # Merge base classes right-to-left so leftmost bases and the subclass win.
        for base in reversed(cls_node.bases):
            resolved = self._resolve_ref(info, base)
            if resolved is None:
                continue
            b_mod, b_sym = resolved
            if b_sym is None or "." in b_sym:
                continue
            if b_mod in VIEWSET_MODS and b_sym in VIEWSET_BASES:
                is_viewset = True
                mixin_routes.update(MIXIN_METHODS.get(b_sym, ()))
                continue
            if b_mod in MIXIN_MODS and b_sym in MIXIN_METHODS:
                mixin_routes.update(MIXIN_METHODS[b_sym])
                continue
            b_vs, b_mix, b_act, b_lf, b_lk, b_msrc, b_allow = self._inspect_viewset(b_mod, b_sym, seen_next)
            is_viewset = is_viewset or b_vs
            mixin_routes.update(b_mix)
            actions.update(b_act)
            method_sources.update(b_msrc)
            if b_lk is not None:
                lookup_kwarg = b_lk
            if b_lf != "pk":
                lookup_field = b_lf
            if b_allow is not None:
                allowed_methods = b_allow

        for stmt in cls_node.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                name = stmt.targets[0].id
                if name == "lookup_url_kwarg":
                    val = _str_const(stmt.value)
                    if val:
                        lookup_kwarg = val
                elif name == "lookup_field":
                    val = _str_const(stmt.value)
                    if val:
                        lookup_field = val
                elif name == "http_method_names":
                    seq = _str_seq(stmt.value)
                    if seq is not None:
                        allowed_methods = {m.upper() for m in seq if m in HTTP_METHODS}
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if stmt.name in ACTION_METHOD_MAP:
                    method_sources[ACTION_METHOD_MAP[stmt.name]] = f"{info.rel_path}:{stmt.lineno}"
                    if is_viewset:
                        mixin_routes.add(ACTION_METHOD_MAP[stmt.name])
                act = self._parse_action_decorator(info, stmt)
                if act is not None:
                    actions[stmt.name] = act

        final_lookup = lookup_kwarg or lookup_field or "pk"
        return is_viewset, mixin_routes, actions, final_lookup, lookup_kwarg, method_sources, allowed_methods

    def _parse_action_decorator(
        self, info: _ModuleInfo, fn: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> tuple[list[str], bool, str, str] | None:
        for dec in fn.decorator_list:
            if not isinstance(dec, ast.Call) or not self._is_ref_in(info, dec.func, ACTION_MODS, {"action"}):
                continue
            kw_map = {kw.arg: kw.value for kw in dec.keywords if kw.arg}
            detail = _bool_const(kw_map.get("detail"))
            if detail is None:
                return None
            methods_node = dec.args[0] if dec.args else kw_map.get("methods")
            if methods_node is None:
                methods = ["GET"]
            else:
                raw_methods = _str_seq(methods_node)
                if raw_methods is None:
                    return None
                methods = [m.upper() for m in raw_methods if m in HTTP_METHODS]
            url_path_node = kw_map.get("url_path")
            url_path = _str_const(url_path_node) if url_path_node is not None else fn.name
            if not url_path:
                return None
            return methods, detail, url_path, f"{info.rel_path}:{fn.lineno}"
        return None

    def _router_routes(self, info: _ModuleInfo, router: _RouterDef) -> list[_RawRoute]:
        routes: list[_RawRoute] = []
        for prefix, (vs_mod, vs_name), reg_lineno in router.registrations:
            is_vs, mixin_routes, actions, lookup, _, method_sources, allowed = self._inspect_viewset(vs_mod, vs_name)
            if not is_vs:
                continue
            target = self._resolve_symbol(vs_mod, vs_name, frozenset())
            fallback_src = f"{target[0].rel_path}:{target[1].lineno}" if target else f"{info.rel_path}:{reg_lineno}"
            for method, is_detail in sorted(mixin_routes, key=lambda item: (item[1], item[0])):
                if allowed is not None and method not in allowed:
                    continue
                segs = [prefix, f"{{{lookup}}}"] if is_detail else [prefix]
                rel = "/".join(s.strip("/") for s in segs if s.strip("/"))
                src = method_sources.get((method, is_detail), fallback_src)
                routes.append(_RawRoute(method=method, rel_path=rel, trailing_slash=router.trailing_slash, source=src))
            for methods, is_detail, url_path, src in actions.values():
                for method in methods:
                    if allowed is not None and method not in allowed:
                        continue
                    segs = [prefix, f"{{{lookup}}}", url_path] if is_detail else [prefix, url_path]
                    rel = "/".join(s.strip("/") for s in segs if s.strip("/"))
                    routes.append(_RawRoute(method=method, rel_path=rel, trailing_slash=router.trailing_slash, source=src))
        return routes

    def _prefix_routes(self, prefix: str, routes: list[_RawRoute]) -> list[_RawRoute]:
        if not prefix.strip("/"):
            return list(routes)
        out: list[_RawRoute] = []
        for r in routes:
            rel = "/".join(s.strip("/") for s in (prefix, r.rel_path) if s.strip("/"))
            out.append(_RawRoute(method=r.method, rel_path=rel, trailing_slash=r.trailing_slash, source=r.source))
        return out

    def _eval_pattern_list(
        self,
        info: _ModuleInfo,
        expr: ast.expr,
        env: dict[str, list[_RawRoute]],
        visited_mods: frozenset[str],
    ) -> list[_RawRoute]:
        if isinstance(expr, ast.List) or isinstance(expr, ast.Tuple):
            out: list[_RawRoute] = []
            for elt in expr.elts:
                out.extend(self._eval_pattern_item(info, elt, env, visited_mods))
            return out
        if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
            return self._eval_pattern_list(info, expr.left, env, visited_mods) + self._eval_pattern_list(
                info, expr.right, env, visited_mods
            )
        if isinstance(expr, ast.Name) and expr.id in env:
            return list(env[expr.id])
        if isinstance(expr, ast.Attribute) and expr.attr == "urls":
            return self._eval_urls_attr(info, expr.value, visited_mods)
        return []

    def _eval_urls_attr(self, info: _ModuleInfo, owner: ast.expr, visited_mods: frozenset[str]) -> list[_RawRoute]:
        resolved = self._resolve_ref(info, owner)
        if resolved is None:
            return []
        mod_name, sym = resolved
        if sym is not None:
            target = self._load_module(mod_name)
            if target is not None and sym in target.routers:
                return self._router_routes(target, target.routers[sym])
            sub_mod = f"{mod_name}.{sym}" if mod_name else sym
            if self._module_file(sub_mod) is not None:
                return self._scan_urlconf(sub_mod, visited_mods)
            return []
        return self._scan_urlconf(mod_name, visited_mods)

    def _eval_pattern_item(
        self,
        info: _ModuleInfo,
        node: ast.expr,
        env: dict[str, list[_RawRoute]],
        visited_mods: frozenset[str],
    ) -> list[_RawRoute]:
        if not isinstance(node, ast.Call):
            return []
        is_path = self._is_ref_in(info, node.func, DJANGO_URL_MODS, {"path"})
        is_re_path = self._is_ref_in(info, node.func, DJANGO_URL_MODS, {"re_path", "url"})
        if not (is_path or is_re_path):
            return []
        kw_map = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        route_node = node.args[0] if len(node.args) >= 1 else kw_map.get("route")
        view_node = node.args[1] if len(node.args) >= 2 else kw_map.get("view")
        prefix = _str_const(route_node)
        if prefix is None or view_node is None:
            return []
        if is_re_path:
            prefix = prefix.removeprefix("^").removesuffix("$")
            if _REGEX_META_RE.search(prefix):
                return []
        if not (isinstance(view_node, ast.Call) and self._is_ref_in(info, view_node.func, DJANGO_URL_MODS, {"include"})):
            return []
        if not view_node.args:
            return []
        target = view_node.args[0]
        if isinstance(target, ast.Tuple) and target.elts:
            target = target.elts[0]
        mod_str = _str_const(target)
        if mod_str is not None:
            sub_routes = self._scan_urlconf(mod_str, visited_mods)
        else:
            sub_routes = self._eval_pattern_list(info, target, env, visited_mods)
        return self._prefix_routes(prefix, sub_routes)

    def _scan_urlconf(self, mod_name: str, visited_mods: frozenset[str]) -> list[_RawRoute]:
        if mod_name in visited_mods:
            return []
        if mod_name in self._urlpatterns_cache:
            return self._urlpatterns_cache[mod_name]
        info = self._load_module(mod_name)
        if info is None:
            return []
        next_visited = visited_mods | {mod_name}
        env: dict[str, list[_RawRoute]] = {}
        for stmt in info.tree.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                name = stmt.targets[0].id
                if name == "urlpatterns" or isinstance(stmt.value, (ast.List, ast.Tuple, ast.BinOp)):
                    env[name] = self._eval_pattern_list(info, stmt.value, env, next_visited)
            elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.op, ast.Add) and isinstance(stmt.target, ast.Name):
                name = stmt.target.id
                if name in env:
                    env[name] = env[name] + self._eval_pattern_list(info, stmt.value, env, next_visited)
            elif (
                isinstance(stmt, ast.Expr)
                and isinstance(stmt.value, ast.Call)
                and isinstance(stmt.value.func, ast.Attribute)
                and isinstance(stmt.value.func.value, ast.Name)
                and stmt.value.func.value.id in env
                and stmt.value.args
            ):
                name = stmt.value.func.value.id
                if stmt.value.func.attr == "append":
                    env[name] = env[name] + self._eval_pattern_item(info, stmt.value.args[0], env, next_visited)
                elif stmt.value.func.attr == "extend":
                    env[name] = env[name] + self._eval_pattern_list(info, stmt.value.args[0], env, next_visited)
        routes = env.get("urlpatterns", [])
        self._urlpatterns_cache[mod_name] = routes
        return routes

    def discover(self) -> list[RouteInfo]:
        roots = self._find_root_urlconfs()
        raw: list[_RawRoute] = []
        for mod_name in roots:
            raw.extend(self._scan_urlconf(mod_name, frozenset()))
        return [
            RouteInfo(
                method=r.method,
                path=_join_url_path([r.rel_path], r.trailing_slash),
                source=r.source,
            )
            for r in raw
        ]

    def _find_root_urlconfs(self) -> list[str]:
        roots: list[str] = []
        fallback_urls: list[str] = []
        for py_file in sorted(source_files(self.repo_root, (".py",), SKIP_DIRS)):
            rel_path = py_file.relative_to(self.repo_root)
            if set(rel_path.parts) & SKIP_DIRS:
                continue
            if py_file.name == "settings.py" or "settings" in rel_path.parts[:-1]:
                try:
                    tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=str(py_file))
                except (OSError, SyntaxError):
                    continue
                for stmt in tree.body:
                    if (
                        isinstance(stmt, ast.Assign)
                        and len(stmt.targets) == 1
                        and isinstance(stmt.targets[0], ast.Name)
                        and stmt.targets[0].id == "ROOT_URLCONF"
                    ):
                        val = _str_const(stmt.value)
                        if val and val not in roots and self._module_file(val) is not None:
                            roots.append(val)
            elif py_file.name == "urls.py":
                mod = ".".join(rel_path.with_suffix("").parts)
                if mod not in fallback_urls:
                    fallback_urls.append(mod)
        return roots or fallback_urls


def scan_django_drf_routes(repo_root: Path) -> list[RouteInfo]:
    """Return DRF router routes discovered statically without importing or executing target code."""
    return _DjangoScanner(repo_root).discover()
