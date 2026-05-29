"""Tests for RoutePackageService."""

import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from webarchiver.route_packages.repository import RoutePackageRepository
from webarchiver.route_packages.service import RoutePackageService, RoutePackageServiceError


def test_claim_trial_execution_requires_keyword_only_package_id() -> None:
    signature = inspect.signature(RoutePackageService.claim_trial_execution)

    assert signature.parameters["package_id"].kind is inspect.Parameter.KEYWORD_ONLY


def test_review_package_marks_draft_as_validated_when_router_contract_is_valid() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=1, reviewed_at=None, review_note=None)

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    loaded_router = SimpleNamespace(route_url=lambda _url: None)
    service = RoutePackageService()

    with patch("webarchiver.route_packages.service.get_script_root", return_value=Path("/tmp/scripts")), patch(
        "webarchiver.route_packages.service.load_script_module",
        return_value=loaded_router,
    ), patch("webarchiver.route_packages.service.load_manifest"), patch("pathlib.Path.exists", side_effect=[True, True]):
        result = service.review_package(db, package_id=5, review_note="looks good")

    assert result is package
    assert package.status == "validated"
    assert package.review_note == "looks good"
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(package)


def test_review_package_requires_lightweight_manifest(tmp_path) -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=9)

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    package_dir = tmp_path / "scripts" / "9"
    package_dir.mkdir(parents=True)
    (package_dir / "router.py").write_text("def route_url(url):\n    return None\n", encoding="utf-8")

    service = RoutePackageService()

    with patch("webarchiver.route_packages.service.get_script_root", return_value=tmp_path / "scripts"), pytest.raises(
        RoutePackageServiceError,
        match="route package manifest does not exist: scripts/9/manifest.json",
    ):
        service.review_package(db, package_id=5, review_note=None)


def test_review_package_raises_when_folder_is_missing() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=9)

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    service = RoutePackageService()

    with patch("webarchiver.route_packages.service.get_script_root", return_value=Path("/tmp/scripts")), patch(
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

    with patch("webarchiver.route_packages.service.get_script_root", return_value=Path("/tmp/scripts")), patch(
        "webarchiver.route_packages.service.load_manifest"
    ), patch(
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

    with patch("webarchiver.route_packages.service.get_script_root", return_value=Path("/tmp/scripts")), patch(
        "pathlib.Path.exists",
        side_effect=[True, True],
    ), patch("webarchiver.route_packages.service.load_manifest"), patch(
        "webarchiver.route_packages.service.load_script_module",
        return_value=SimpleNamespace(route_url=None),
    ), pytest.raises(RoutePackageServiceError, match="route package router is missing callable route_url"):
        service.review_package(db, package_id=5, review_note=None)


def test_activate_package_requires_validated_status() -> None:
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
    except RoutePackageServiceError as exc:
        assert "expected 'validated'" in str(exc)


def test_rollback_reactivates_target_and_marks_displaced_active_package_as_rolled_back() -> None:
    db = MagicMock()
    package = MagicMock()
    package.id = 7

    query = MagicMock()
    query.filter.return_value.one.return_value = package
    db.query.return_value = query

    repo = MagicMock()
    repo.rollback_to_package.return_value = package

    service = RoutePackageService()
    with patch.object(RoutePackageRepository, "__init__", lambda self, db: None):
        with patch.object(RoutePackageRepository, "rollback_to_package", repo.rollback_to_package):
            result = service.rollback(db, package_id=7)

    assert result is package
    repo.rollback_to_package.assert_called_once_with(package_id=7)


def test_start_trial_run_creates_running_trial_with_schema_and_namespace() -> None:
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=1, version=2)
    query = MagicMock()
    query.filter.return_value.with_for_update.return_value.one.return_value = package
    running_query = MagicMock()
    running_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = None
    db.query.side_effect = [query, running_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        staging.schema_name.return_value = "trial_pkg_5_run_1"
        staging.artifact_namespace.return_value = "trial-artifacts/5/1"

        def fake_flush():
            added = db.add.call_args.args[0]
            added.id = 1

        db.flush.side_effect = fake_flush
        result = service.start_trial_run(db, package_id=5, max_trial_urls=3)

    assert isinstance(result, RoutePackageTrialRun)
    assert package.status == "trial"
    assert result.package_id == 5
    assert result.max_trial_urls == 3
    assert result.successful_url_count == 0
    assert result.failed_url_count == 0
    assert result.acceptance_status == "not_evaluated"
    assert result.acceptance_reason == "no_trial_urls_executed"
    assert result.promotion_policy == "promote_all"
    assert result.schema_name == "trial_pkg_5_run_1"
    assert result.artifact_namespace == "trial-artifacts/5/1"
    staging.create_trial_schema.assert_called_once_with(db, schema_name="trial_pkg_5_run_1")
    query.filter.return_value.with_for_update.assert_called_once()
    running_query.filter.return_value.order_by.return_value.with_for_update.assert_called_once()
    db.commit.assert_called_once()


def test_start_trial_run_grants_trial_schema_access_when_trial_role_is_configured() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="draft", folder_id=1, version=2)
    query = MagicMock()
    query.filter.return_value.with_for_update.return_value.one.return_value = package
    running_query = MagicMock()
    running_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = None
    db.query.side_effect = [query, running_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls, patch(
        "webarchiver.route_packages.service.get_settings",
        return_value=SimpleNamespace(trial_db_role_name="webarchiver_trial"),
    ):
        staging = staging_cls.return_value
        staging.schema_name.return_value = "trial_pkg_5_run_1"
        staging.artifact_namespace.return_value = "trial-artifacts/5/1"

        def fake_flush():
            added = db.add.call_args.args[0]
            added.id = 1

        db.flush.side_effect = fake_flush
        result = service.start_trial_run(db, package_id=5, max_trial_urls=3)

    assert result.schema_name == "trial_pkg_5_run_1"
    staging.create_trial_schema.assert_called_once_with(db, schema_name="trial_pkg_5_run_1")
    staging.grant_trial_schema_access.assert_called_once_with(
        db,
        schema_name="trial_pkg_5_run_1",
        role_name="webarchiver_trial",
    )


def test_start_trial_run_defaults_to_ten_urls_and_allows_validated_package() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="validated", folder_id=1, version=2)
    query = MagicMock()
    query.filter.return_value.with_for_update.return_value.one.return_value = package
    running_query = MagicMock()
    running_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = None
    db.query.side_effect = [query, running_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        staging.schema_name.return_value = "trial_pkg_5_run_1"
        staging.artifact_namespace.return_value = "trial-artifacts/5/1"

        def fake_flush():
            added = db.add.call_args.args[0]
            added.id = 1

        db.flush.side_effect = fake_flush
        result = service.start_trial_run(db, package_id=5)

    assert package.status == "trial"
    assert result.max_trial_urls == 10
    assert result.promotion_policy == "promote_all"
    staging.create_trial_schema.assert_called_once_with(db, schema_name="trial_pkg_5_run_1")
    query.filter.return_value.with_for_update.assert_called_once()
    running_query.filter.return_value.order_by.return_value.with_for_update.assert_called_once()
    db.commit.assert_called_once()


def test_start_trial_run_allows_existing_trial_package() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial", folder_id=1, version=2)
    query = MagicMock()
    query.filter.return_value.with_for_update.return_value.one.return_value = package
    running_query = MagicMock()
    running_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = None
    db.query.side_effect = [query, running_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        staging.schema_name.return_value = "trial_pkg_5_run_2"
        staging.artifact_namespace.return_value = "trial-artifacts/5/2"

        def fake_flush():
            added = db.add.call_args.args[0]
            added.id = 2

        db.flush.side_effect = fake_flush
        result = service.start_trial_run(db, package_id=5, max_trial_urls=4)

    assert package.status == "trial"
    assert result.max_trial_urls == 4
    assert result.schema_name == "trial_pkg_5_run_2"
    query.filter.return_value.with_for_update.assert_called_once()
    running_query.filter.return_value.order_by.return_value.with_for_update.assert_called_once()
    db.commit.assert_called_once()


def test_start_trial_run_rejects_when_running_trial_already_exists() -> None:
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial", folder_id=1, version=2)
    existing_trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status="running",
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=1,
    )
    query = MagicMock()
    query.filter.return_value.with_for_update.return_value.one.return_value = package
    running_query = MagicMock()
    running_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = existing_trial
    db.query.side_effect = [query, running_query]

    service = RoutePackageService()

    with pytest.raises(RoutePackageServiceError, match="already has running trial run 9"):
        service.start_trial_run(db, package_id=5, max_trial_urls=4)

    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_start_trial_run_rejects_non_positive_max_trial_urls() -> None:
    db = MagicMock()
    service = RoutePackageService()

    with pytest.raises(RoutePackageServiceError, match="max_trial_urls must be at least 1"):
        service.start_trial_run(db, package_id=5, max_trial_urls=0)

    db.query.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()


def test_claim_trial_execution_blocks_when_quota_is_exhausted() -> None:
    from webarchiver.db.models import RoutePackageBlockedUrl, RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial")
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status="running",
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=2,
        successful_url_count=2,
        failed_url_count=0,
        acceptance_status="accepted",
        acceptance_reason="all_trial_urls_succeeded",
    )

    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    url_row = SimpleNamespace(id=30, original_url="https://example.com/a", last_error_kind=None)
    db.query.side_effect = [package_query, trial_query]
    db.get.return_value = url_row

    def fake_flush():
        blocked_url = db.add.call_args.args[0]
        blocked_url.id = 11

    db.flush.side_effect = fake_flush

    service = RoutePackageService()
    result = service.claim_trial_execution(db, package_id=5, url_id=30, url="https://example.com/a")

    assert result.allowed is False
    assert result.blocked_url is not None
    assert isinstance(result.blocked_url, RoutePackageBlockedUrl)
    assert result.blocked_url.url == "https://example.com/a"
    assert result.blocked_url.trial_run_id == 9
    assert result.blocked_url.id == 11
    assert url_row.last_error_kind == "blocked_trial_quota:11"
    db.add.assert_called_once()
    db.flush.assert_called_once()
    db.get.assert_called_once()
    db.commit.assert_called_once()


def test_claim_trial_execution_starts_trial_run_when_missing() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="validated", folder_id=1, version=2)

    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = None
    db.query.side_effect = [package_query, trial_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        staging.schema_name.return_value = "trial_pkg_5_run_10"
        staging.artifact_namespace.return_value = "trial-artifacts/5/10"

        def fake_flush():
            added = db.add.call_args.args[0]
            added.id = 10

        db.flush.side_effect = fake_flush
        result = service.claim_trial_execution(db, package_id=5, url="https://example.com/a")

    assert result.allowed is True
    assert result.trial_run is not None
    assert result.trial_run.package_id == 5
    assert result.trial_run.max_trial_urls == 10
    assert result.trial_run.executed_url_count == 1
    assert result.trial_run.schema_name == "trial_pkg_5_run_10"
    assert package.status == "trial"
    staging.create_trial_schema.assert_called_once_with(db, schema_name="trial_pkg_5_run_10")
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(result.trial_run)


def test_claim_trial_execution_does_not_call_public_start_trial_run_when_missing() -> None:
    db = MagicMock()
    package = SimpleNamespace(id=5, status="validated", folder_id=1, version=2)

    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = None
    db.query.side_effect = [package_query, trial_query]

    service = RoutePackageService()

    def fail_start_trial_run(*_args, **_kwargs):
        raise AssertionError("claim_trial_execution must not call public start_trial_run")

    with patch.object(service, "start_trial_run", side_effect=fail_start_trial_run), patch(
        "webarchiver.route_packages.service.RoutePackageTrialStaging"
    ) as staging_cls:
        staging = staging_cls.return_value
        staging.schema_name.return_value = "trial_pkg_5_run_11"
        staging.artifact_namespace.return_value = "trial-artifacts/5/11"

        def fake_flush():
            added = db.add.call_args.args[0]
            added.id = 11

        db.flush.side_effect = fake_flush
        result = service.claim_trial_execution(db, package_id=5, url="https://example.com/a")

    assert result.allowed is True
    assert result.trial_run is not None
    assert result.trial_run.executed_url_count == 1
    assert result.trial_run.schema_name == "trial_pkg_5_run_11"
    db.commit.assert_called_once()


def test_claim_trial_execution_locks_package_and_existing_running_trial() -> None:
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial")
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status="running",
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=1,
    )

    package_filter = MagicMock()
    package_filter.with_for_update.return_value.one.return_value = package
    package_query = MagicMock()
    package_query.filter.return_value = package_filter
    trial_order = MagicMock()
    trial_order.with_for_update.return_value.first.return_value = trial
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value = trial_order
    db.query.side_effect = [package_query, trial_query]

    service = RoutePackageService()
    result = service.claim_trial_execution(db, package_id=5, url="https://example.com/a")

    assert result.allowed is True
    package_filter.with_for_update.assert_called_once()
    trial_order.with_for_update.assert_called_once()
    db.commit.assert_called_once()


def test_claim_trial_execution_allows_and_refreshes_when_under_quota() -> None:
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial")
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status="running",
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=1,
    )

    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    db.query.side_effect = [package_query, trial_query]

    service = RoutePackageService()
    result = service.claim_trial_execution(db, package_id=5, url="https://example.com/a")

    assert result.allowed is True
    assert result.trial_run is trial
    assert result.blocked_url is None
    assert trial.executed_url_count == 2
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(trial)


def test_record_trial_execution_result_updates_counts_and_acceptance() -> None:
    from webarchiver.db.enums import RoutePackageTrialStatus
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=2,
        successful_url_count=0,
        failed_url_count=0,
        acceptance_status="not_evaluated",
        acceptance_reason="no_trial_urls_executed",
    )
    query = MagicMock()
    query.filter.return_value.with_for_update.return_value.one.return_value = trial
    db.query.return_value = query

    service = RoutePackageService()
    first = service.record_trial_execution_result(db, package_id=5, trial_run_id=9, success=True)
    second = service.record_trial_execution_result(
        db,
        package_id=5,
        trial_run_id=9,
        success=False,
        error_kind="RuntimeError",
    )

    assert first is trial
    assert second is trial
    assert trial.successful_url_count == 1
    assert trial.failed_url_count == 1
    assert trial.acceptance_status == "needs_review"
    assert trial.acceptance_reason == "trial_execution_failures"
    assert db.commit.call_count == 2
    assert db.refresh.call_args.args == (trial,)


def test_promote_trial_run_renames_schema_releases_blocked_urls_and_clears_frontier_marker() -> None:
    from webarchiver.db.enums import RoutePackageBlockedUrlStatus, RoutePackageTrialStatus
    from webarchiver.db.models import RoutePackageBlockedUrl, RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(
        id=5,
        apex_domain_id=7,
        status="trial",
        version=2,
        reviewed_at=None,
        review_note=None,
        enabled_at=None,
        disabled_at="old",
    )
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
        acceptance_status="accepted",
        acceptance_reason="all_trial_urls_succeeded",
    )
    blocked_rows = [
        RoutePackageBlockedUrl(id=1, package_id=5, trial_run_id=9, url="https://example.com/a"),
        RoutePackageBlockedUrl(id=2, package_id=5, trial_run_id=9, url="https://example.com/b"),
    ]
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.with_for_update.return_value.one.return_value = trial
    current_query = MagicMock()
    current_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    disable_active_query = MagicMock()
    blocked_query = MagicMock()
    blocked_query.filter.return_value.all.return_value = blocked_rows
    marker_query = MagicMock()
    released_query = MagicMock()
    db.query.side_effect = [
        package_query,
        trial_query,
        current_query,
        disable_active_query,
        blocked_query,
        marker_query,
        released_query,
    ]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        staging.promoted_schema_name.return_value = "pkg_5_v2"
        result = service.promote_trial_run(db, package_id=5, trial_run_id=9, review_note="accepted")

    assert result is trial
    assert package.status == "active"
    assert package.review_note == "accepted"
    assert package.reviewed_at is not None
    assert package.enabled_at == package.reviewed_at
    assert package.disabled_at is None
    assert trial.status is RoutePackageTrialStatus.PROMOTED
    assert trial.promoted_schema_name == "pkg_5_v2"
    assert trial.review_note == "accepted"
    assert trial.promoted_at is not None
    staging.promote_schema.assert_called_once_with(
        db,
        source_schema="trial_pkg_5_run_9",
        target_schema="pkg_5_v2",
    )
    package_query.filter.return_value.with_for_update.assert_called_once()
    trial_query.filter.return_value.with_for_update.assert_called_once()
    current_query.filter.return_value.order_by.return_value.with_for_update.assert_called_once()
    disable_active_query.filter.return_value.update.assert_called_once()
    marker_query.filter.return_value.update.assert_called_once_with(
        {"last_error_kind": None},
        synchronize_session=False,
    )
    marker_filter_args = marker_query.filter.call_args.args
    assert len(marker_filter_args) == 1
    assert "last_error_kind" in str(marker_filter_args[0])
    assert marker_filter_args[0].right.value == ["blocked_trial_quota:1", "blocked_trial_quota:2"]
    assert " OR " not in str(marker_filter_args[0])
    released_query.filter.return_value.update.assert_called_once()
    update_values = released_query.filter.return_value.update.call_args.args[0]
    assert update_values["status"] is RoutePackageBlockedUrlStatus.RELEASED
    assert update_values["released_at"] == trial.promoted_at
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(trial)


def test_promote_trial_run_requires_accepted_trial_run() -> None:
    from webarchiver.db.enums import RoutePackageTrialStatus
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, apex_domain_id=7, status="trial", version=2)
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=2,
        successful_url_count=1,
        failed_url_count=1,
        acceptance_status="needs_review",
        acceptance_reason="trial_execution_failures",
    )
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.with_for_update.return_value.one.return_value = trial
    current_query = MagicMock()
    current_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    db.query.side_effect = [package_query, trial_query, current_query]

    service = RoutePackageService()
    with pytest.raises(RoutePackageServiceError, match="acceptance_status 'needs_review', expected 'accepted'"):
        service.promote_trial_run(db, package_id=5, trial_run_id=9, review_note="accepted")

    db.commit.assert_not_called()


def test_reject_trial_run_drops_schema_releases_blocked_urls_and_clears_frontier_marker() -> None:
    from webarchiver.db.enums import RoutePackageBlockedUrlStatus, RoutePackageTrialStatus
    from webarchiver.db.models import RoutePackageBlockedUrl, RoutePackageTrialRun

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
    )
    blocked_rows = [
        RoutePackageBlockedUrl(id=11, package_id=5, trial_run_id=9, url="https://example.com/a"),
    ]
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.with_for_update.return_value.one.return_value = trial
    current_query = MagicMock()
    current_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    blocked_query = MagicMock()
    blocked_query.filter.return_value.all.return_value = blocked_rows
    marker_query = MagicMock()
    released_query = MagicMock()
    db.query.side_effect = [package_query, trial_query, current_query, blocked_query, marker_query, released_query]

    service = RoutePackageService()
    with patch("webarchiver.route_packages.service.RoutePackageTrialStaging") as staging_cls:
        staging = staging_cls.return_value
        result = service.reject_trial_run(db, package_id=5, trial_run_id=9, review_note="bad output")

    assert result is trial
    assert package.status == "rejected"
    assert trial.status is RoutePackageTrialStatus.REJECTED
    assert trial.review_note == "bad output"
    assert trial.rejected_at is not None
    staging.drop_schema.assert_called_once_with(db, schema_name="trial_pkg_5_run_9")
    package_query.filter.return_value.with_for_update.assert_called_once()
    trial_query.filter.return_value.with_for_update.assert_called_once()
    current_query.filter.return_value.order_by.return_value.with_for_update.assert_called_once()
    marker_query.filter.return_value.update.assert_called_once_with(
        {"last_error_kind": None},
        synchronize_session=False,
    )
    marker_filter_args = marker_query.filter.call_args.args
    assert len(marker_filter_args) == 1
    assert "last_error_kind" in str(marker_filter_args[0])
    assert marker_filter_args[0].right.value == ["blocked_trial_quota:11"]
    assert " OR " not in str(marker_filter_args[0])
    released_query.filter.return_value.update.assert_called_once()
    update_values = released_query.filter.return_value.update.call_args.args[0]
    assert update_values["status"] is RoutePackageBlockedUrlStatus.RELEASED
    assert update_values["released_at"] == trial.rejected_at
    db.commit.assert_called_once()
    db.refresh.assert_called_once_with(trial)


def test_promote_trial_run_rejects_stale_running_trial_when_newer_running_trial_exists() -> None:
    from webarchiver.db.enums import RoutePackageTrialStatus
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="trial")
    stale_trial = RoutePackageTrialRun(
        id=8,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        schema_name="trial_pkg_5_run_8",
        artifact_namespace="trial-artifacts/5/8",
        max_trial_urls=2,
        executed_url_count=1,
    )
    current_trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=0,
    )
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.with_for_update.return_value.one.return_value = stale_trial
    current_query = MagicMock()
    current_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = current_trial
    db.query.side_effect = [package_query, trial_query, current_query]

    service = RoutePackageService()

    with pytest.raises(RoutePackageServiceError, match="is not the current running trial run"):
        service.promote_trial_run(db, package_id=5, trial_run_id=8, review_note=None)

    db.commit.assert_not_called()


def test_reject_trial_run_requires_package_to_still_be_trial() -> None:
    from webarchiver.db.enums import RoutePackageTrialStatus
    from webarchiver.db.models import RoutePackageTrialRun

    db = MagicMock()
    package = SimpleNamespace(id=5, status="active")
    trial = RoutePackageTrialRun(
        id=9,
        package_id=5,
        status=RoutePackageTrialStatus.RUNNING,
        schema_name="trial_pkg_5_run_9",
        artifact_namespace="trial-artifacts/5/9",
        max_trial_urls=2,
        executed_url_count=1,
    )
    package_query = MagicMock()
    package_query.filter.return_value.with_for_update.return_value.one.return_value = package
    trial_query = MagicMock()
    trial_query.filter.return_value.with_for_update.return_value.one.return_value = trial
    current_query = MagicMock()
    current_query.filter.return_value.order_by.return_value.with_for_update.return_value.first.return_value = trial
    db.query.side_effect = [package_query, trial_query, current_query]

    service = RoutePackageService()

    with pytest.raises(RoutePackageServiceError, match="Package 5 has status 'active', expected 'trial'"):
        service.reject_trial_run(db, package_id=5, trial_run_id=9, review_note=None)

    db.commit.assert_not_called()
