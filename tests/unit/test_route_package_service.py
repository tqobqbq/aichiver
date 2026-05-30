from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.db.enums import RoutePackageTrialStatus
from webarchiver.db.models import RoutePackageTrialRun
from webarchiver.route_packages.service import RoutePackageService, RoutePackageServiceError


def test_claim_trial_execution_blocks_in_memory_when_quota_is_exhausted() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial")
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        executed_url_count=2,
        successful_url_count=2,
        failed_url_count=0,
    )
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    db.query.side_effect = [package_query, trial_query]

    result = RoutePackageService(runtime_trial_url_limit=2).claim_trial_execution(
        db,
        package_id=5,
        url="https://example.com/a",
    )

    assert result.allowed is False
    assert result.trial_run is trial
    assert result.blocked_url == "https://example.com/a"
    db.add.assert_not_called()
    db.commit.assert_called_once()


def test_claim_trial_execution_increments_running_trial_count() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial")
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        executed_url_count=1,
        successful_url_count=1,
        failed_url_count=0,
    )
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    db.query.side_effect = [package_query, trial_query]

    result = RoutePackageService(runtime_trial_url_limit=2).claim_trial_execution(
        db,
        package_id=5,
        url="https://example.com/a",
    )

    assert result.allowed is True
    assert result.trial_run is trial
    assert result.blocked_url is None
    assert trial.executed_url_count == 2
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(trial)


def test_route_package_service_rejects_non_positive_runtime_trial_url_limit() -> None:
    with pytest.raises(RoutePackageServiceError, match="runtime_trial_url_limit must be at least 1"):
        RoutePackageService(runtime_trial_url_limit=0)


def test_route_package_service_derives_trial_paths_from_ids() -> None:
    trial = RoutePackageTrialRun(id=9, package_id=5, status=RoutePackageTrialStatus.RUNNING)
    service = RoutePackageService()

    assert service.trial_schema_name(trial) == "trial_pkg_5_run_9"
    assert service.trial_artifact_namespace(trial) == "trial-artifacts/5/9"
