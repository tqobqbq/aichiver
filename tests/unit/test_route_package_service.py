"""Tests for RoutePackageService."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.route_packages.service import RoutePackageService, RoutePackageServiceError


def test_review_package_marks_draft_as_reviewed_when_router_contract_is_valid() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=1, reviewed_at=None, review_note=None)

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    loaded_router = SimpleNamespace(route_url=lambda _url: None)
    service = RoutePackageService()

    with patch("webarchiver.route_packages.service.SCRIPT_ROOT", Path("/tmp/scripts")), patch(
        "webarchiver.route_packages.service.load_script_module",
        return_value=loaded_router,
    ), patch("pathlib.Path.exists", side_effect=[True, True]):
        result = service.review_package(db, package_id=5, review_note="looks good")

    assert result is package
    assert package.status == "reviewed"
    assert package.review_note == "looks good"
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(package)


def test_review_package_raises_when_folder_is_missing() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=9)

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    service = RoutePackageService()

    with patch("webarchiver.route_packages.service.SCRIPT_ROOT", Path("/tmp/scripts")), patch(
        "pathlib.Path.exists",
        return_value=False,
    ), pytest.raises(RoutePackageServiceError, match="route package folder does not exist: scripts/9"):
        service.review_package(db, package_id=5, review_note=None)


def test_review_package_raises_when_router_is_missing() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=9)

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    service = RoutePackageService()

    with patch("webarchiver.route_packages.service.SCRIPT_ROOT", Path("/tmp/scripts")), patch(
        "pathlib.Path.exists",
        side_effect=[True, False],
    ), pytest.raises(RoutePackageServiceError, match="route package router does not exist: scripts/9/router.py"):
        service.review_package(db, package_id=5, review_note=None)


def test_review_package_raises_when_router_is_missing_callable_route_url() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=9)

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    service = RoutePackageService()

    with patch("webarchiver.route_packages.service.SCRIPT_ROOT", Path("/tmp/scripts")), patch(
        "pathlib.Path.exists",
        side_effect=[True, True],
    ), patch(
        "webarchiver.route_packages.service.load_script_module",
        return_value=SimpleNamespace(route_url=None),
    ), pytest.raises(RoutePackageServiceError, match="route package router is missing callable route_url"):
        service.review_package(db, package_id=5, review_note=None)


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
