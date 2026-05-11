from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from webarchiver.api.app import app
from webarchiver.api.deps import db_session
from webarchiver.db.models import DomainRoutePackage
from webarchiver.paths import DEFAULT_SCRIPTS_ROOT
from webarchiver.route_packages.manifest import load_manifest
from webarchiver.route_packages.registry import RoutePackageRegistry, RoutePackageSelection
from webarchiver.script_loader import load_script_module


class QueryStub:
    def __init__(self, db: "FakeDb", model_name: str, rows: list[object]):
        self._db = db
        self._model_name = model_name
        self._rows = rows
        self._filter_calls = 0

    def order_by(self, *_args, **_kwargs):
        return self

    def filter(self, *_args, **_kwargs):
        self._filter_calls += 1
        return self

    def update(self, values: dict[str, object], synchronize_session: bool = False):
        if self._model_name != "DomainRoutePackage":
            raise AssertionError("update only supported for DomainRoutePackage in this fake DB")
        for row in self._rows:
            if getattr(row, "status", None) == "active":
                for key, value in values.items():
                    setattr(row, key, value)
        return 1

    def all(self):
        return list(self._rows)

    def one(self):
        return self._rows[0]

    def one_or_none(self):
        return self._rows[0] if self._rows else None


class FakeDb:
    def __init__(self, *, apex_row: object, capture_script_row: object):
        self._packages: list[SimpleNamespace] = []
        self._next_id = 1
        self._apex_row = apex_row
        self._capture_script_row = capture_script_row
        self.commits = 0

    def add(self, obj):
        if isinstance(obj, DomainRoutePackage):
            obj.id = self._next_id
            self._next_id += 1
            if getattr(obj, "status", None) is None:
                obj.status = "draft"
            if getattr(obj, "version", None) is None:
                obj.version = 1
            obj.created_at = datetime(2026, 4, 24, 12, 0, 0, tzinfo=UTC)
            self._packages.append(obj)

    def commit(self):
        self.commits += 1

    def refresh(self, _obj):
        return None

    def query(self, model):
        name = getattr(model, "__name__", None)
        if name == "DomainRoutePackage":
            return QueryStub(self, name, self._packages)
        if name == "ApexDomain":
            return QueryStub(self, name, [self._apex_row])
        if name == "CrawlerScript":
            return QueryStub(self, name, [self._capture_script_row])
        raise AssertionError(f"Unexpected query model: {model}")


@pytest.fixture
def client_and_db():
    apex_row = SimpleNamespace(id=3, apex_hostname="example.com")
    capture_script_row = SimpleNamespace(id=10, script_path=str(DEFAULT_SCRIPTS_ROOT / "1" / "capture_detail.py"))
    db = FakeDb(apex_row=apex_row, capture_script_row=capture_script_row)

    def override_db_session():
        yield db

    app.dependency_overrides[db_session] = override_db_session
    client = TestClient(app)
    try:
        yield client, db
    finally:
        app.dependency_overrides.clear()


def test_scripts_1_router_routes_article_to_detail() -> None:
    router = load_script_module(str(DEFAULT_SCRIPTS_ROOT / "1" / "router.py"))
    result = router.route_url("https://example.com/article/42")
    assert result is not None
    assert result.endswith("capture_detail.py")


def test_scripts_1_route_package_manifest_matches_folder() -> None:
    manifest = load_manifest(DEFAULT_SCRIPTS_ROOT / "1", expected_folder_id=1)

    assert manifest.package_kind == "route_package"
    assert manifest.entrypoints == {"router": "router.py"}
    assert manifest.capabilities == ["route_url"]


def test_scripts_1_router_routes_root_to_listing() -> None:
    router = load_script_module(str(DEFAULT_SCRIPTS_ROOT / "1" / "router.py"))
    result = router.route_url("https://example.com/")
    assert result is not None
    assert result.endswith("capture_listing.py")


def test_scripts_1_router_routes_archive_to_listing() -> None:
    router = load_script_module(str(DEFAULT_SCRIPTS_ROOT / "1" / "router.py"))
    result = router.route_url("https://example.com/archive/2024")
    assert result is not None
    assert result.endswith("capture_listing.py")


def test_scripts_1_router_returns_none_for_unknown_path() -> None:
    router = load_script_module(str(DEFAULT_SCRIPTS_ROOT / "1" / "router.py"))
    result = router.route_url("https://example.com/unknown")
    assert result is None


def test_scripts_1_capture_scripts_are_loadable() -> None:
    detail = load_script_module(str(DEFAULT_SCRIPTS_ROOT / "1" / "capture_detail.py"))
    listing = load_script_module(str(DEFAULT_SCRIPTS_ROOT / "1" / "capture_listing.py"))
    assert callable(detail.capture_url)
    assert callable(listing.capture_url)


def test_http_create_review_activate_then_execute_url_full_stack_happy_path(client_and_db) -> None:
    from webarchiver.application.script_execution import ScriptExecutionService

    client, db = client_and_db
    registry = RoutePackageRegistry()

    create_response = client.post("/api/route-packages", json={"apex_domain_id": 3, "folder_id": 1})
    assert create_response.status_code == 200
    created = create_response.json()
    assert created["status"] == "draft"
    package_id = created["id"]

    with patch("webarchiver.api.routes_route_packages._get_registry", return_value=registry):
        review_response = client.post(f"/api/route-packages/{package_id}/review", json={"review_note": "ok"})
        assert review_response.status_code == 200
        assert review_response.json()["status"] == "validated"

        activate_response = client.post(f"/api/route-packages/{package_id}/activate")
        assert activate_response.status_code == 200
        assert activate_response.json()["status"] == "active"
        assert registry.resolve(3) == RoutePackageSelection(package_id=package_id, folder_id=1, status="active")

        service = ScriptExecutionService(registry_getter=lambda: registry)
        with patch.object(
            service,
            "execute_with_script",
            return_value=SimpleNamespace(capture_kind="get", capture_id=999, script_id=10),
        ) as mock_execute_with_script:
            result = service.execute_url(db, "https://example.com/article/42")

    assert result.capture_kind == "get"
    assert result.capture_id == 999
    assert result.script_id == 10
    mock_execute_with_script.assert_called_once_with(db, url="https://example.com/article/42", script_id=10)

    active_rows = [row for row in db._packages if row.status == "active"]
    assert len(active_rows) == 1
    assert active_rows[0].folder_id == 1
    assert review_response.json()["review_note"] == "ok"
