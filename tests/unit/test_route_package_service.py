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
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=2,
        successful_url_count=2,
        failed_url_count=0,
    )
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    db.query.side_effect = [package_query, trial_query]

    result = RoutePackageService().claim_trial_execution(db, package_id=5, url="https://example.com/a")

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
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=1,
        successful_url_count=1,
        failed_url_count=0,
    )
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    db.query.side_effect = [package_query, trial_query]

    result = RoutePackageService().claim_trial_execution(db, package_id=5, url="https://example.com/a")

    assert result.allowed is True
    assert result.trial_run is trial
    assert result.blocked_url is None
    assert trial.executed_url_count == 2
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(trial)


def test_start_trial_run_rejects_non_positive_max_trial_urls() -> None:
    db = MagicMock()

    with pytest.raises(RoutePackageServiceError, match="max_trial_urls must be at least 1"):
        RoutePackageService().start_trial_run(db, package_id=5, max_trial_urls=0)

    db.query.assert_not_called()
