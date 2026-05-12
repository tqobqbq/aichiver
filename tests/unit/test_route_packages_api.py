"""Tests for the route-packages HTTP API endpoints."""
from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient

from webarchiver.api.app import app
from webarchiver.api.deps import db_session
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
from webarchiver.route_packages.service import RoutePackageServiceError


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
        assert "/api/route-packages/{package_id}/trial-runs" in paths
        assert "/api/route-packages/{package_id}/trial-runs/{trial_run_id}/promote" in paths
        assert "/api/route-packages/{package_id}/trial-runs/{trial_run_id}/reject" in paths
        assert "/api/route-packages/{package_id}/blocked-urls" in paths
        assert "/api/route-packages/reload" in paths

        trial_run_methods = set()
        for route in app.router.routes:
            if route.path == "/api/route-packages/{package_id}/trial-runs":
                trial_run_methods.update(route.methods or set())
        assert {"GET", "POST"} <= trial_run_methods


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
        pkg = _make_package(apex_domain_id=7, folder_id=10)

        body = CreatePackageRequest(apex_domain_id=7, folder_id=10)
        with patch("webarchiver.api.routes_route_packages.service.create_package", return_value=pkg) as mock_create:
            result = create_package(body=body, db=mock_db)

        assert result["status"] == "draft"
        assert result["apex_domain_id"] == 7
        assert result["folder_id"] == 10
        mock_create.assert_called_once_with(mock_db, apex_domain_id=7, folder_id=10)

    def test_create_package_delegates_manifest_creation_to_service(self):
        mock_db = MagicMock()
        pkg = _make_package(apex_domain_id=7, folder_id=10)

        body = CreatePackageRequest(apex_domain_id=7, folder_id=10)
        with patch("webarchiver.api.routes_route_packages.service.create_package", return_value=pkg) as mock_create:
            result = create_package(body=body, db=mock_db)

        mock_create.assert_called_once_with(mock_db, apex_domain_id=7, folder_id=10)
        assert result["id"] == 1
        assert result["folder_id"] == 10

    def test_create_package_maps_service_errors_to_structured_400(self):
        mock_db = MagicMock()
        body = CreatePackageRequest(apex_domain_id=7, folder_id=10)

        with patch(
            "webarchiver.api.routes_route_packages.service.create_package",
            side_effect=RoutePackageServiceError("route package folder does not exist: scripts/10"),
        ):
            try:
                create_package(body=body, db=mock_db)
            except Exception as exc:
                assert getattr(exc, "status_code") == 400
                assert getattr(exc, "detail") == {
                    "error": "route_package_service_error",
                    "message": "route package folder does not exist: scripts/10",
                }
            else:
                raise AssertionError("expected 400")


# ---------------------------------------------------------------------------
# POST /api/route-packages/{id}/review
# ---------------------------------------------------------------------------

class TestReviewPackage:
    def test_review_calls_service(self):
        validated_pkg = _make_package(status="validated", reviewed_at=datetime(2026, 4, 23, 14, 0, 0, tzinfo=UTC))
        mock_db = MagicMock()

        with patch("webarchiver.api.routes_route_packages.service") as mock_svc:
            mock_svc.review_package.return_value = validated_pkg
            result = review_package(package_id=1, db=mock_db)

        assert result["status"] == "validated"
        mock_svc.review_package.assert_called_once_with(mock_db, 1, review_note=None)

    def test_review_with_optional_note(self):
        validated_pkg = _make_package(status="validated", review_note="looks good")
        mock_db = MagicMock()

        with patch("webarchiver.api.routes_route_packages.service") as mock_svc:
            mock_svc.review_package.return_value = validated_pkg
            result = review_package(package_id=1, body=_make_review_request("looks good"), db=mock_db)

        assert result["status"] == "validated"
        mock_svc.review_package.assert_called_once_with(mock_db, 1, review_note="looks good")

    def test_review_package_maps_service_errors_to_structured_400(self):
        mock_db = MagicMock()

        with patch("webarchiver.api.routes_route_packages.service") as mock_svc:
            mock_svc.review_package.side_effect = RoutePackageServiceError(
                "Package 1 has status 'active', expected 'draft'"
            )
            try:
                review_package(package_id=1, db=mock_db)
            except Exception as exc:
                assert getattr(exc, "status_code") == 400
                assert getattr(exc, "detail") == {
                    "error": "route_package_service_error",
                    "message": "Package 1 has status 'active', expected 'draft'",
                }
            else:
                raise AssertionError("expected 400")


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

        with patch("webarchiver.api.routes_route_packages.service") as mock_svc, \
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

        with patch("webarchiver.api.routes_route_packages.service") as mock_svc, \
             patch("webarchiver.api.routes_route_packages._get_registry") as mock_get_reg:
            mock_svc.rollback.return_value = rolled_pkg
            mock_reg = mock_get_reg.return_value

            result = rollback_package(package_id=1, db=mock_db)

        assert result["status"] == "active"
        mock_svc.rollback.assert_called_once_with(mock_db, 1)
        mock_reg.reload.assert_called_once_with(mock_db)


class TestTrialRunEndpoints:
    def test_trial_run_request_rejects_non_positive_limit(self):
        from webarchiver.api.routes_route_packages import TrialRunRequest

        with pytest.raises(ValidationError):
            TrialRunRequest(max_trial_urls=0)

    def test_start_trial_run_calls_service_and_reloads_registry(self):
        from webarchiver.api.routes_route_packages import TrialRunRequest, start_trial_run

        trial = _make_trial_run(max_trial_urls=3)
        mock_db = MagicMock()
        with patch("webarchiver.api.routes_route_packages.service") as mock_svc, patch(
            "webarchiver.api.routes_route_packages._get_registry"
        ) as mock_get_registry:
            mock_svc.start_trial_run.return_value = trial
            result = start_trial_run(package_id=5, body=TrialRunRequest(max_trial_urls=3), db=mock_db)

        assert result["id"] == 9
        assert result["status"] == "running"
        assert result["max_trial_urls"] == 3
        assert result["successful_url_count"] == 0
        assert result["failed_url_count"] == 0
        assert result["acceptance_status"] == "not_evaluated"
        mock_svc.start_trial_run.assert_called_once_with(mock_db, 5, max_trial_urls=3)
        mock_get_registry.return_value.reload.assert_called_once_with(mock_db)

    def test_start_trial_run_maps_service_errors_to_structured_400_without_reload(self):
        from webarchiver.api.routes_route_packages import TrialRunRequest, start_trial_run

        mock_db = MagicMock()
        with patch("webarchiver.api.routes_route_packages.service") as mock_svc, patch(
            "webarchiver.api.routes_route_packages._get_registry"
        ) as mock_get_registry:
            mock_svc.start_trial_run.side_effect = RoutePackageServiceError(
                "Package 5 already has running trial run 9"
            )
            try:
                start_trial_run(package_id=5, body=TrialRunRequest(max_trial_urls=3), db=mock_db)
            except Exception as exc:
                assert getattr(exc, "status_code") == 400
                assert getattr(exc, "detail") == {
                    "error": "route_package_service_error",
                    "message": "Package 5 already has running trial run 9",
                }
            else:
                raise AssertionError("expected 400")

        mock_get_registry.return_value.reload.assert_not_called()

    def test_list_trial_runs_returns_package_history(self):
        from webarchiver.api.routes_route_packages import list_trial_runs

        trial = _make_trial_run(id=12, executed_url_count=4, successful_url_count=3, failed_url_count=1)
        mock_db = MagicMock()
        query = mock_db.query.return_value
        query.filter.return_value.order_by.return_value.limit.return_value.all.return_value = [trial]

        result = list_trial_runs(package_id=5, limit=10, db=mock_db)

        assert result == {
            "items": [
                {
                    "id": 12,
                    "package_id": 5,
                    "status": "running",
                    "schema_name": "trial_pkg_5_run_9",
                    "artifact_namespace": "trial-artifacts/5/9",
                    "max_trial_urls": 10,
                    "executed_url_count": 4,
                    "successful_url_count": 3,
                    "failed_url_count": 1,
                    "acceptance_status": "not_evaluated",
                    "acceptance_reason": "no_trial_urls_executed",
                    "promotion_policy": "promote_all",
                    "promoted_schema_name": None,
                    "review_note": None,
                    "promoted_at": None,
                    "rejected_at": None,
                    "created_at": "2026-04-25T12:00:00+00:00",
                    "updated_at": "2026-04-25T12:00:00+00:00",
                }
            ]
        }
        query.filter.assert_called_once()
        query.filter.return_value.order_by.return_value.limit.assert_called_once_with(10)

    def test_promote_trial_run_calls_service_and_reloads_registry(self):
        from webarchiver.api.routes_route_packages import TrialReviewRequest, promote_trial_run

        trial = _make_trial_run(
            status=SimpleNamespace(value="promoted"),
            promoted_schema_name="pkg_5_v1",
            review_note="accepted",
            promoted_at=datetime(2026, 4, 25, 13, 0, 0, tzinfo=UTC),
        )
        mock_db = MagicMock()
        with patch("webarchiver.api.routes_route_packages.service") as mock_svc, patch(
            "webarchiver.api.routes_route_packages._get_registry"
        ) as mock_get_registry:
            mock_svc.promote_trial_run.return_value = trial
            result = promote_trial_run(
                package_id=5,
                trial_run_id=9,
                body=TrialReviewRequest(review_note="accepted"),
                db=mock_db,
            )

        assert result["status"] == "promoted"
        assert result["promoted_schema_name"] == "pkg_5_v1"
        assert result["review_note"] == "accepted"
        mock_svc.promote_trial_run.assert_called_once_with(
            mock_db,
            package_id=5,
            trial_run_id=9,
            review_note="accepted",
        )
        mock_get_registry.return_value.reload.assert_called_once_with(mock_db)

    def test_reject_trial_run_calls_service_and_reloads_registry(self):
        from webarchiver.api.routes_route_packages import TrialReviewRequest, reject_trial_run

        trial = _make_trial_run(
            status=SimpleNamespace(value="rejected"),
            review_note="bad output",
            rejected_at=datetime(2026, 4, 25, 13, 0, 0, tzinfo=UTC),
        )
        mock_db = MagicMock()
        with patch("webarchiver.api.routes_route_packages.service") as mock_svc, patch(
            "webarchiver.api.routes_route_packages._get_registry"
        ) as mock_get_registry:
            mock_svc.reject_trial_run.return_value = trial
            result = reject_trial_run(
                package_id=5,
                trial_run_id=9,
                body=TrialReviewRequest(review_note="bad output"),
                db=mock_db,
            )

        assert result["status"] == "rejected"
        assert result["rejected_at"] == "2026-04-25T13:00:00+00:00"
        mock_svc.reject_trial_run.assert_called_once_with(
            mock_db,
            package_id=5,
            trial_run_id=9,
            review_note="bad output",
        )
        mock_get_registry.return_value.reload.assert_called_once_with(mock_db)

    def test_list_blocked_urls_returns_currently_blocked_rows(self):
        from webarchiver.api.routes_route_packages import list_blocked_urls

        blocked = SimpleNamespace(
            id=11,
            package_id=5,
            trial_run_id=9,
            url="https://example.com/a",
            status=SimpleNamespace(value="blocked_trial_quota"),
            blocked_reason="trial_quota_exhausted",
            created_at=datetime(2026, 4, 25, 12, 30, 0, tzinfo=UTC),
        )
        mock_db = MagicMock()
        mock_db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [blocked]

        result = list_blocked_urls(package_id=5, db=mock_db)

        assert result == {
            "items": [
                {
                    "id": 11,
                    "package_id": 5,
                    "trial_run_id": 9,
                    "url": "https://example.com/a",
                    "status": "blocked_trial_quota",
                    "blocked_reason": "trial_quota_exhausted",
                    "created_at": "2026-04-25T12:30:00+00:00",
                }
            ]
        }

    def test_http_start_trial_run_accepts_missing_body_and_uses_default_limit(self):
        trial = _make_trial_run(max_trial_urls=10)
        mock_db = MagicMock()

        def override_db_session():
            yield mock_db

        app.dependency_overrides[db_session] = override_db_session
        client = TestClient(app)
        try:
            with patch("webarchiver.api.routes_route_packages.service") as mock_svc, patch(
                "webarchiver.api.routes_route_packages._get_registry"
            ) as mock_get_registry:
                mock_svc.start_trial_run.return_value = trial
                response = client.post("/api/route-packages/5/trial-runs")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json()["max_trial_urls"] == 10
        mock_svc.start_trial_run.assert_called_once_with(mock_db, 5, max_trial_urls=10)
        mock_get_registry.return_value.reload.assert_called_once_with(mock_db)

    def test_http_reload_route_remains_reachable_after_dynamic_trial_routes(self):
        mock_db = MagicMock()

        def override_db_session():
            yield mock_db

        app.dependency_overrides[db_session] = override_db_session
        client = TestClient(app)
        try:
            with patch("webarchiver.api.routes_route_packages._get_registry") as mock_get_registry:
                response = client.post("/api/route-packages/reload")
        finally:
            app.dependency_overrides.clear()

        assert response.status_code == 200
        assert response.json() == {"status": "ok"}
        mock_get_registry.return_value.reload.assert_called_once_with(mock_db)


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


def _make_trial_run(**overrides):
    defaults = dict(
        id=9,
        package_id=5,
        status=SimpleNamespace(value="running"),
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=10,
        executed_url_count=0,
        successful_url_count=0,
        failed_url_count=0,
        acceptance_status="not_evaluated",
        acceptance_reason="no_trial_urls_executed",
        promotion_policy="promote_all",
        promoted_schema_name=None,
        review_note=None,
        promoted_at=None,
        rejected_at=None,
        created_at=datetime(2026, 4, 25, 12, 0, 0, tzinfo=UTC),
        updated_at=datetime(2026, 4, 25, 12, 0, 0, tzinfo=UTC),
    )
    defaults.update(overrides)
    return SimpleNamespace(**defaults)
