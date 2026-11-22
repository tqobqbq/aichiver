from __future__ import annotations
from tests.helpers.routing import route
from tests.helpers.crawl import HeldLeadership

import pytest
from sqlalchemy import event, select

from aichiver.application.domains.service import _domain_item
from aichiver.authoring.policy import AuthoringPolicyRepository
from aichiver.crawl.frontier.runner import FrontierRunner
from aichiver.db.models import (
    ApexDomain, FullDomain, GetUrl, GetUrlState, AuthoringWorkflow, SiteAiAuthoringPolicy, SiteAiPackage,
)
from aichiver.packages.contracts import PackageCallFailed
from aichiver.url_identity import path_digest
from site_package_sdk import ProcessUrlResult


class _Runtime:
    failure = None

    def call(self, *_args, **_kwargs):
        _kwargs["observations"].http_status = 200
        if self.failure is not None:
            raise self.failure
        return ProcessUrlResult.completed()


def _seed(sessions, *, package_id=0, successes=0, failures=0):
    with sessions.begin() as db:
        db.add(SiteAiPackage(id=0))
        if package_id != 0:
            db.add(SiteAiPackage(id=package_id, current_commit_oid="a" * 40))
        db.add(SiteAiAuthoringPolicy(
            id=1, success_weight=5, failure_weight=5, thresholds=[10], global_notes_auto=True,
        ))
        db.add(ApexDomain(
            id=1, apex_hostname="example.com", site_ai_package_id=package_id,
            success_count=successes, failure_count=failures,
        ))
        db.flush()
        db.add(FullDomain(id=1, apex_domain_id=1))
        db.flush()
        for identity in range(1, 6):
            path = f"/item/{identity}"
            db.add(GetUrl(id=identity, full_domain_id=1, is_https=True, path=path, path_digest=path_digest(path)))
            db.add(GetUrlState(url_id=identity))


@pytest.mark.parametrize("successes,automatic_count", [(1, 0), (2, 1)])
def test_automatic_authoring_reads_only_policy_when_threshold_is_not_due(
    postgres_session_factory, successes, automatic_count,
):
    from aichiver.authoring.store import AuthoringJobRepository

    sessions = postgres_session_factory
    _seed(sessions, successes=successes)
    with sessions.begin() as db:
        db.get(ApexDomain, 1).automatic_authoring_count = automatic_count
    with sessions() as db:
        apex = db.get(ApexDomain, 1, with_for_update=True)
        connection = db.connection()
        statements = []

        def executed(connection, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(connection, "before_cursor_execute", executed)
        try:
            assert AuthoringJobRepository(db).maybe_create_automatic(apex) is None
        finally:
            event.remove(connection, "before_cursor_execute", executed)
        assert len(statements) == 1
        assert SiteAiAuthoringPolicy.__tablename__ in statements[0]
        assert apex.automatic_authoring_count == automatic_count


@pytest.mark.parametrize("error_kind", ["ReadTimeout", "ContentDecodingError", "AssertionError"])
def test_zero_failures_never_select_and_later_success_uses_only_success_threshold(
    postgres_session_factory, error_kind,
):
    sessions = postgres_session_factory
    _seed(sessions)
    runtime = _Runtime()
    runtime.failure = PackageCallFailed(error_kind, "observed failure", "source frame")
    runner = FrontierRunner(leadership=HeldLeadership(), package_runtime=runtime, session_factory=sessions, min_sweep_interval_seconds=3600)
    with sessions() as db:
        for _ in range(3):
            result = runner.run_next(db)
            assert result["status"] == "failed"
            assert "automatic_authoring_job_id" not in result
            assert db.scalar(select(AuthoringWorkflow.id)) is None
        apex = db.get(ApexDomain, 1, populate_existing=True)
        assert (apex.success_count, apex.failure_count, apex.automatic_authoring_count) == (0, 3, 0)
        assert _domain_item(
            apex, AuthoringPolicyRepository().read(db), route(apex), has_writer=False, blacklisted=False,
        )["score"] == 0

        runtime.failure = None
        first_success = runner.run_next(db)
        assert first_success["status"] == "completed"
        assert "automatic_authoring_job_id" not in first_success
        assert db.scalar(select(AuthoringWorkflow.id)) is None
        apex = db.get(ApexDomain, 1, populate_existing=True)
        assert (apex.success_count, apex.failure_count) == (1, 3)
        assert _domain_item(
            apex, AuthoringPolicyRepository().read(db), route(apex), has_writer=False, blacklisted=False,
        )["score"] == 5

        threshold_success = runner.run_next(db)
        assert threshold_success["status"] == "completed"
        job = db.get(AuthoringWorkflow, threshold_success["automatic_authoring_job_id"])
        assert job.operation == "select" and job.target_package_id is None
        apex = db.get(ApexDomain, 1, populate_existing=True)
        assert (apex.success_count, apex.failure_count, apex.automatic_authoring_count) == (2, 3, 1)
        assert _domain_item(
            apex, AuthoringPolicyRepository().read(db), route(apex), has_writer=False, blacklisted=False,
        )["score"] == 10


@pytest.mark.parametrize("error_kind", ["ReadTimeout", "AssertionError"])
def test_zero_failed_call_does_not_select_even_when_successes_already_meet_threshold(
    postgres_session_factory, error_kind,
):
    sessions = postgres_session_factory
    _seed(sessions, successes=2)
    runtime = _Runtime()
    runtime.failure = PackageCallFailed(error_kind, "failed", "source frame")
    runner = FrontierRunner(leadership=HeldLeadership(), package_runtime=runtime, session_factory=sessions)
    with sessions() as db:
        assert runner.run_next(db)["status"] == "failed"
        assert db.scalar(select(AuthoringWorkflow.id)) is None
        apex = db.get(ApexDomain, 1, populate_existing=True)
        assert (apex.success_count, apex.failure_count, apex.automatic_authoring_count) == (2, 1, 0)


def test_nonzero_failure_keeps_weighted_automatic_selection(postgres_session_factory):
    sessions = postgres_session_factory
    _seed(sessions, package_id=1, failures=1)
    runtime = _Runtime()
    runtime.failure = PackageCallFailed("AssertionError", "failed", "source frame")
    runner = FrontierRunner(leadership=HeldLeadership(), package_runtime=runtime, session_factory=sessions)
    with sessions() as db:
        result = runner.run_next(db)
        assert result["status"] == "failed"
        job = db.get(AuthoringWorkflow, result["automatic_authoring_job_id"])
        assert job.operation == "select"
        apex = db.get(ApexDomain, 1, populate_existing=True)
        assert (apex.success_count, apex.failure_count, apex.automatic_authoring_count) == (0, 2, 1)
        assert _domain_item(
            apex, AuthoringPolicyRepository().read(db), route(apex), has_writer=False, blacklisted=False,
        )["score"] == 10
