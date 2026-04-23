"""Tests for RoutePackageService."""

from unittest.mock import MagicMock, patch

from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.route_packages.service import RoutePackageService, RoutePackageServiceError


def test_activate_package_requires_reviewed_status() -> None:
    db = MagicMock()
    package = MagicMock()
    package.status = "draft"

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    service = RoutePackageService()
    try:
        service.activate_package(db, package_id=1, review_note=None)
        assert False, "Expected RoutePackageServiceError"
    except RoutePackageServiceError:
        pass


def test_rollback_reactivates_previous_package() -> None:
    db = MagicMock()
    package = MagicMock()
    package.id = 7

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    repo = MagicMock()
    repo.activate_package.return_value = package

    service = RoutePackageService()
    with patch.object(RoutePackageRepository, "__init__", lambda self, db: None):
        with patch.object(RoutePackageRepository, "activate_package", repo.activate_package):
            result = service.rollback(db, package_id=7)

    assert result is package
    repo.activate_package.assert_called_once_with(package_id=7, review_note="rollback")
