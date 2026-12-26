"""Tests for static Django REST Framework route discovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from dbcheck.introspect.coverage import _route_to_regex
from dbcheck.introspect.django_routes import scan_django_drf_routes
from dbcheck.introspect.routes import discover_routes

REPO_ROOT = Path(__file__).resolve().parents[1]
LINKDING_ROOT = REPO_ROOT.parent / "dbcheck-linkding"

EXPECTED_LINKDING_ROUTES = {
    ("GET", "/api/bookmarks/"),
    ("POST", "/api/bookmarks/"),
    ("GET", "/api/bookmarks/{pk}/"),
    ("PUT", "/api/bookmarks/{pk}/"),
    ("PATCH", "/api/bookmarks/{pk}/"),
    ("DELETE", "/api/bookmarks/{pk}/"),
    ("GET", "/api/bookmarks/archived/"),
    ("GET", "/api/bookmarks/shared/"),
    ("POST", "/api/bookmarks/{pk}/archive/"),
    ("POST", "/api/bookmarks/{pk}/unarchive/"),
    ("GET", "/api/bookmarks/check/"),
    ("POST", "/api/bookmarks/singlefile/"),
    ("GET", "/api/bookmarks/{bookmark_id}/assets/"),
    ("GET", "/api/bookmarks/{bookmark_id}/assets/{pk}/"),
    ("DELETE", "/api/bookmarks/{bookmark_id}/assets/{pk}/"),
    ("GET", "/api/bookmarks/{bookmark_id}/assets/{pk}/download/"),
    ("POST", "/api/bookmarks/{bookmark_id}/assets/upload/"),
    ("GET", "/api/tags/"),
    ("POST", "/api/tags/"),
    ("GET", "/api/tags/{pk}/"),
    ("DELETE", "/api/tags/{pk}/"),
    ("GET", "/api/bundles/"),
    ("POST", "/api/bundles/"),
    ("GET", "/api/bundles/{pk}/"),
    ("PUT", "/api/bundles/{pk}/"),
    ("PATCH", "/api/bundles/{pk}/"),
    ("DELETE", "/api/bundles/{pk}/"),
    ("GET", "/api/user/profile/"),
}


@pytest.mark.skipif(not LINKDING_ROOT.is_dir(), reason="sibling ../dbcheck-linkding fixture absent")
def test_linkding_v147_drf_routes_exact() -> None:
    routes = discover_routes(LINKDING_ROOT)
    pairs = {(r.method, r.path) for r in routes}
    assert pairs == EXPECTED_LINKDING_ROUTES
    assert len(routes) == len(EXPECTED_LINKDING_ROUTES)

    by_key = {(r.method, r.path): r for r in routes}
    assert by_key[("GET", "/api/bookmarks/archived/")].source.startswith("bookmarks/api/routes.py:")
    assert by_key[("GET", "/api/bookmarks/shared/")].source.startswith("bookmarks/api/routes.py:")
    assert by_key[("GET", "/api/tags/")].source.startswith("bookmarks/api/routes.py:")

    # Normalized {param} segments match existing coverage regex without modifying coverage.py.
    assert _route_to_regex("/api/bookmarks/{bookmark_id}/assets/").match("/api/bookmarks/42/assets/")
    assert _route_to_regex("/api/bookmarks/{pk}/archive/").match("/api/bookmarks/42/archive/")


def test_similar_drf_project_routers_inheritance_and_guards(tmp_path: Path) -> None:
    pkg = tmp_path / "shop"
    api = pkg / "api"
    api.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (api / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "settings.py").write_text('ROOT_URLCONF = "shop.urls"\n', encoding="utf-8")
    (api / "views.py").write_text(
        """
from rest_framework import viewsets
from rest_framework.decorators import action

class BaseItemViewSet(viewsets.ModelViewSet):
    lookup_field = "slug"

class ItemViewSet(BaseItemViewSet):
    http_method_names = ["get", "post", "head"]

    @action(detail=True, url_path="publish-now")
    def publish(self, request, slug=None):
        pass

    @action(methods=["post"], detail=False)
    def bulk_sync(self, request):
        pass

    @action(detail=False, url_path=DYNAMIC_PATH)
    def dynamic(self, request):
        pass

class ReportViewSet(viewsets.ReadOnlyModelViewSet):
    pass

class FakeHelper:
    def list(self):
        pass
""",
        encoding="utf-8",
    )
    (api / "urls.py").write_text(
        """
from rest_framework.routers import DefaultRouter
from .views import FakeHelper, ItemViewSet, ReportViewSet

router = DefaultRouter(trailing_slash=False)
router.register("items", ItemViewSet)
router.register("reports", ReportViewSet)
router.register("fake", FakeHelper)
urlpatterns = router.urls
""",
        encoding="utf-8",
    )
    (pkg / "urls.py").write_text(
        """
from django.urls import include, path, re_path

urlpatterns = [
    path("api/v1/", include("shop.api.urls")),
    re_path(r"^api/v2/", include("shop.api.urls")),
    re_path(r"^api/v\\d+/", include("shop.api.urls")),
    path("html/", lambda r: None),
]
if True:
    urlpatterns.append(path("debug/", include("shop.api.urls")))
""",
        encoding="utf-8",
    )

    routes = scan_django_drf_routes(tmp_path)
    pairs = {(r.method, r.path) for r in routes}
    assert pairs == {
        ("GET", "/api/v1/items"),
        ("POST", "/api/v1/items"),
        ("GET", "/api/v1/items/{slug}"),
        ("GET", "/api/v1/items/{slug}/publish-now"),
        ("POST", "/api/v1/items/bulk_sync"),
        ("GET", "/api/v1/reports"),
        ("GET", "/api/v1/reports/{pk}"),
        ("GET", "/api/v2/items"),
        ("POST", "/api/v2/items"),
        ("GET", "/api/v2/items/{slug}"),
        ("GET", "/api/v2/items/{slug}/publish-now"),
        ("POST", "/api/v2/items/bulk_sync"),
        ("GET", "/api/v2/reports"),
        ("GET", "/api/v2/reports/{pk}"),
    }


def test_discover_routes_preserves_openapi_fastapi_and_js(tmp_path: Path) -> None:
    (tmp_path / "openapi.json").write_text(
        '{"paths": {"/openapi/ping": {"get": {}}}}',
        encoding="utf-8",
    )
    (tmp_path / "app.py").write_text(
        '@app.post("/fastapi/items")\ndef create_item(): pass\n',
        encoding="utf-8",
    )
    (tmp_path / "server.js").write_text(
        'router.delete("/js/items/:id", handler);\n',
        encoding="utf-8",
    )
    routes = discover_routes(tmp_path)
    assert {(r.method, r.path) for r in routes} == {
        ("GET", "/openapi/ping"),
        ("POST", "/fastapi/items"),
        ("DELETE", "/js/items/:id"),
    }

def test_literal_action_does_not_count_as_retrieve():
    from dbcheck.introspect.coverage import compute_coverage
    from dbcheck.introspect.pg_catalog import SchemaInfo
    from dbcheck.introspect.routes import RouteInfo

    routes = [RouteInfo("GET", "/api/items/{pk}/", "router"),
              RouteInfo("GET", "/api/items/shared/", "router")]
    result = compute_coverage(SchemaInfo({}, "sample", "16"), routes, {},
                              [("GET", "/api/items/shared/?limit=10")])
    assert result.routes_hit == 1
    assert result.untested_routes == ["GET /api/items/{pk}/"]


def test_generated_package_trees_are_pruned(tmp_path):
    from dbcheck.introspect.routes import discover_routes
    for folder in ("src", ".dbcheck/cache", "client/node_modules/sub", ".next"):
        path = tmp_path / folder
        path.mkdir(parents=True, exist_ok=True)
        (path / "routes.js").write_text(f'app.get("/{folder}", fn)')
    assert [r.path for r in discover_routes(tmp_path)] == ["/src"]
