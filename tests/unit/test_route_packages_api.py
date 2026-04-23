"""Tests for the route-packages HTTP API endpoints."""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from webarchiver.api.app import app
from webarchiver.api.routes_route_packages import (
    _serialize_package,
    activate_package,
    create_package,
    list_packages,
    reload_registry,
    review_package,
    rollback_package,
    CreatePackageRequest,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_package(**overrides):
    """Build a fake DomainRoutePackage-like namespace."""
    defaults = dict(
        id=1,
        apex_domain_id=7,
        folder_id=10,
        status="draft",
        version=1,
        reviewed_at=None,
        review_note=None,
        enabled_at=None,
        disabled_at=None,
        created_at=datetime(2026, 4, 23, 12, 0, 0, tzinfo=UTC),
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


# ---------------------------------------------------------------------------
# Mount check
# ---------------------------------------------------------------------------

class TestRouteMounts:
    def test_api_route_packages_endpoints_registered(self):
        paths = {route.path for route in app.router.routes}
        assert "/api/route-packages" in paths
        assert "/api/route-packages/{package_id}/review" in paths
        assert "/api/route-packages/{package_id}/activate" in paths
        assert "/api/route-packages/{package_id}/rollback" in paths
        assert "/api/route-packages/reload" in paths


# ---------------------------------------------------------------------------
# Serialization
# ---------------------------------------------------------------------------

class TestSerialize:
    def test_serialize_null_datetime_fields(self):
        pkg = _make_package()
        result = _serialize_package(pkg)
        assert result["reviewed_at"] is None
        assert result["enabled_at"] is None
        assert result["disabled_at"] is None
        assert result["created_at"] == "2026-04-23T12:00:00+00:00"

    def test_serialize_datetime_fields_when_present(self):
        now = datetime(2026, 4, 23, 14, 30, 0, tzinfo=UTC)
        pkg = _make_package(reviewed_at=now, enabled_at=now)
        result = _serialize_package(pkg)
        assert result["reviewed_at"] == now.isoformat()
        assert result["enabled_at"] == now.isoformat()


# ---------------------------------------------------------------------------
# GET /api/route-packages — list
# ---------------------------------------------------------------------------

class TestListPackages:
    def test_list_returns_all_packages(self):
        pkg = _make_package()
        mock_db = MagicMock()
        mock_db.query.return_value.order_by.return_value.all.return_value = [pkg]

        result = list_packages(db=mock_db)

        assert len(result) == 1
        assert result[0]["id"] == 1
        assert result[0]["apex_domain_id"] == 7
        assert result[0]["folder_id"] == 10
        assert result[0]["status"] == "draft"


# ---------------------------------------------------------------------------
# POST /api/route-packages — create
# ---------------------------------------------------------------------------

class TestCreatePackage:
    def test_create_draft_package(self):
        mock_db = MagicMock()
        # After refresh, the package has been populated with defaults
        def fake_refresh(obj):
            obj.id = 1
            obj.status = "draft"
            obj.version = 1
            obj.reviewed_at = None
            obj.review_note = None
            obj.enabled_at = None
            obj.disabled_at = None
            obj.created_at = datetime(2026, 4, 23, 12, 0, 0, tzinfo=UTC)
        mock_db.refresh.side_effect = fake_refresh

        body = CreatePackageRequest(apex_domain_id=7, folder_id=10)
        result = create_package(body=body, db=mock_db)

        assert result["status"] == "draft"
        assert result["apex_domain_id"] == 7
        assert result["folder_id"] == 10
        mock_db.add.assert_called_once()
        mock_db.commit.assert_called_once()


# ---------------------------------------------------------------------------
# POST /api/route-packages/{id}/review
# ---------------------------------------------------------------------------

class TestReviewPackage:
    def test_review_calls_service(self):
        reviewed_pkg = _make_package(status="reviewed", reviewed_at=datetime(2026, 4, 23, 14, 0, 0, tzinfo=UTC))
        mock_db = MagicMock()

        with patch("webarchiver.api.routes_route_packages._service") as mock_svc:
            mock_svc.review_package.return_value = reviewed_pkg
            result = review_package(package_id=1, db=mock_db)

        assert result["status"] == "reviewed"
        mock_svc.review_package.assert_called_once_with(mock_db, 1, review_note=None)

    def test_review_with_optional_note(self):
        reviewed_pkg = _make_package(status="reviewed", review_note="looks good")
        mock_db = MagicMock()

        with patch("webarchiver.api.routes_route_packages._service") as mock_svc:
            mock_svc.review_package.return_value = reviewed_pkg
            result = review_package(package_id=1, body=_make_review_request("looks good"), db=mock_db)

        assert result["status"] == "reviewed"
        mock_svc.review_package.assert_called_once_with(mock_db, 1, review_note="looks good")


def _make_review_request(note: str | None = None):
    from webarchiver.api.routes_route_packages import ReviewRequest
    return ReviewRequest(review_note=note)


# ---------------------------------------------------------------------------
# POST /api/route-packages/{id}/activate
# ---------------------------------------------------------------------------

class TestActivatePackage:
    def test_activate_calls_service_and_reloads_registry(self):
        active_pkg = _make_package(status="active", enabled_at=datetime(2026, 4, 23, 15, 0, 0, tzinfo=UTC))
        mock_db = MagicMock()

        with patch("webarchiver.api.routes_route_packages._service") as mock_svc, \
             patch("webarchiver.api.routes_route_packages._get_registry") as mock_get_reg:
            mock_svc.activate_package.return_value = active_pkg
            mock_reg = mock_get_reg.return_value

            result = activate_package(package_id=1, db=mock_db)

        assert result["status"] == "active"
        mock_svc.activate_package.assert_called_once_with(mock_db, 1, review_note=None)
        mock_reg.reload.assert_called_once_with(mock_db)


# ---------------------------------------------------------------------------
# POST /api/route-packages/{id}/rollback
# ---------------------------------------------------------------------------

class TestRollbackPackage:
    def test_rollback_calls_service_and_reloads_registry(self):
        rolled_pkg = _make_package(status="active", review_note="rollback")
        mock_db = MagicMock()

        with patch("webarchiver.api.routes_route_packages._service") as mock_svc, \
             patch("webarchiver.api.routes_route_packages._get_registry") as mock_get_reg:
            mock_svc.rollback.return_value = rolled_pkg
            mock_reg = mock_get_reg.return_value

            result = rollback_package(package_id=1, db=mock_db)

        assert result["status"] == "active"
        mock_svc.rollback.assert_called_once_with(mock_db, 1)
        mock_reg.reload.assert_called_once_with(mock_db)


# ---------------------------------------------------------------------------
# POST /api/route-packages/reload
# ---------------------------------------------------------------------------

class TestReloadRegistry:
    def test_reload_refreshes_in_memory_map(self):
        mock_db = MagicMock()

        with patch("webarchiver.api.routes_route_packages._get_registry") as mock_get_reg:
            mock_reg = mock_get_reg.return_value
            result = reload_registry(db=mock_db)

        assert result == {"status": "ok"}
        mock_reg.reload.assert_called_once_with(mock_db)


# ---------------------------------------------------------------------------
# Registry singleton exposed from route_packages module
# ---------------------------------------------------------------------------

class TestRegistrySingleton:
    def test_get_registry_returns_shared_instance(self):
        from webarchiver.route_packages import _get_registry

        a = _get_registry()
        b = _get_registry()
        assert a is b

    def test_get_registry_returns_route_package_registry(self):
        from webarchiver.route_packages import _get_registry
        from webarchiver.route_packages.registry import RoutePackageRegistry

        reg = _get_registry()
        assert isinstance(reg, RoutePackageRegistry)
