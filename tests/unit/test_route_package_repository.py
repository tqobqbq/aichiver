"""Tests for RoutePackageRepository."""

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from webarchiver.db.models import DomainRoutePackage
from webarchiver.route_packages.repository import RoutePackageRepository


def test_load_active_map_returns_active_rows_as_dict() -> None:
    db = MagicMock()
    row_a = MagicMock()
    row_a.apex_domain_id = 10
    row_a.folder_id = 200
    row_b = MagicMock()
    row_b.apex_domain_id = 20
    row_b.folder_id = 300

    query = MagicMock()
    query.filter.return_value = query
    query.order_by.return_value = query
    query.all.return_value = [row_a, row_b]
    db.query.return_value = query

    repo = RoutePackageRepository(db)
    result = repo.load_active_map()

    assert result == {10: 200, 20: 300}
    db.query.assert_called_once_with(DomainRoutePackage)
    filter_args = query.filter.call_args[0]
    assert len(filter_args) == 1
    assert filter_args[0].compare(DomainRoutePackage.status == "active")
    order_args = query.order_by.call_args[0]
    assert order_args[0].compare(DomainRoutePackage.version.desc())
    assert order_args[1].compare(DomainRoutePackage.id.asc())


def test_activate_package_deactivates_prior_active() -> None:
    db = MagicMock()
    target_pkg = MagicMock()
    target_pkg.id = 5
    target_pkg.apex_domain_id = 42

    pkg_query = MagicMock()
    pkg_query.filter.return_value.one.return_value = target_pkg
    update_query = MagicMock()
    update_inner = MagicMock()
    update_inner.update.return_value = 1
    update_query.filter.return_value = update_inner
    db.query.side_effect = [pkg_query, update_query]

    repo = RoutePackageRepository(db)
    fixed_now = datetime(2025, 3, 1, tzinfo=UTC)

    with patch("webarchiver.route_packages.repository.datetime") as mock_datetime:
        mock_datetime.now.return_value = fixed_now
        result = repo.activate_package(package_id=target_pkg.id, review_note="approved")

    assert result is target_pkg
    mock_datetime.now.assert_called_once_with(UTC)
    assert target_pkg.status == "active"
    assert target_pkg.reviewed_at == fixed_now
    assert target_pkg.review_note == "approved"
    assert target_pkg.enabled_at == fixed_now
    assert target_pkg.disabled_at is None
    update_filter_args = update_query.filter.call_args[0]
    assert len(update_filter_args) == 3
    assert update_filter_args[0].compare(DomainRoutePackage.apex_domain_id == target_pkg.apex_domain_id)
    assert update_filter_args[1].compare(DomainRoutePackage.status == "active")
    assert update_filter_args[2].compare(DomainRoutePackage.id != target_pkg.id)
    update_inner.update.assert_called_once_with(
        {"status": "disabled", "disabled_at": fixed_now},
        synchronize_session=False,
    )
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(target_pkg)


def test_rollback_to_package_marks_displaced_active_package_as_rolled_back() -> None:
    db = MagicMock()
    target_pkg = MagicMock()
    target_pkg.id = 5
    target_pkg.apex_domain_id = 42

    pkg_query = MagicMock()
    pkg_query.filter.return_value.one.return_value = target_pkg
    update_query = MagicMock()
    update_inner = MagicMock()
    update_inner.update.return_value = 1
    update_query.filter.return_value = update_inner
    db.query.side_effect = [pkg_query, update_query]

    repo = RoutePackageRepository(db)
    fixed_now = datetime(2025, 3, 1, tzinfo=UTC)

    with patch("webarchiver.route_packages.repository.datetime") as mock_datetime:
        mock_datetime.now.return_value = fixed_now
        result = repo.rollback_to_package(package_id=target_pkg.id)

    assert result is target_pkg
    mock_datetime.now.assert_called_once_with(UTC)
    assert target_pkg.status == "active"
    assert target_pkg.reviewed_at == fixed_now
    assert target_pkg.review_note == "rollback"
    assert target_pkg.enabled_at == fixed_now
    assert target_pkg.disabled_at is None
    update_filter_args = update_query.filter.call_args[0]
    assert len(update_filter_args) == 3
    assert update_filter_args[0].compare(DomainRoutePackage.apex_domain_id == target_pkg.apex_domain_id)
    assert update_filter_args[1].compare(DomainRoutePackage.status == "active")
    assert update_filter_args[2].compare(DomainRoutePackage.id != target_pkg.id)
    update_inner.update.assert_called_once_with(
        {"status": "rolled_back", "review_note": "rollback", "disabled_at": fixed_now},
        synchronize_session=False,
    )
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(target_pkg)


def test_load_runtime_map_prefers_trial_over_active_for_same_domain() -> None:
    db = MagicMock()
    active = MagicMock()
    active.id = 1
    active.apex_domain_id = 10
    active.folder_id = 100
    active.status = "active"
    active.version = 1
    trial = MagicMock()
    trial.id = 2
    trial.apex_domain_id = 10
    trial.folder_id = 200
    trial.status = "trial"
    trial.version = 2

    query = MagicMock()
    query.filter.return_value = query
    query.order_by.return_value = query
    query.all.return_value = [trial, active]
    db.query.return_value = query

    repo = RoutePackageRepository(db)
    result = repo.load_runtime_map()

    assert result[10].package_id == 2
    assert result[10].folder_id == 200
    assert result[10].status == "trial"
    order_args = query.order_by.call_args[0]
    assert order_args[0].compare(DomainRoutePackage.apex_domain_id.asc())
    assert order_args[1].compare(DomainRoutePackage.status.desc())
    assert order_args[2].compare(DomainRoutePackage.version.desc())
    assert order_args[3].compare(DomainRoutePackage.id.asc())
