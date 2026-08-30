from __future__ import annotations

from dataclasses import dataclass

import pytest
from sqlalchemy import text

from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.site_ai.workflow.delete.coordinator import PackageDeleteCoordinator
from aichiver.site_ai.workflow.delete.models import (
    DeleteCleanupPending,
    DeleteConflictsRemain,
    DeleteTicket,
)
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
from aichiver.site_ai.workflow.state import OP_DELETE, STATE_DRAINING, WorkflowConflict
from aichiver.site_ai.workflow.store.store import WorkflowStore
from tests.integration.site_ai.workflow.delete.support import (
    apex as _apex,
    database_state as _database_state,
    fence as _fence,
    package as _package,
    plan as _plan,
)


@dataclass
class _Assets:
    events: list[object]
    fail_deleted: bool = False

    def discard_superseded_workflow(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket,
    ) -> None:
        verify_ticket(ticket)
        self.events.append(("discard_workflow", ticket.package_id, ticket.job_id))

    def discard_deleted_package(
        self,
        ticket: DeleteTicket,
        *,
        verify_ticket,
    ) -> None:
        verify_ticket(ticket)
        self.events.append(("discard_package", ticket.package_id, ticket.job_id))
        if self.fail_deleted:
            raise OSError("injected cleanup failure")


@dataclass
class _Revisions:
    events: list[object]
    available: bool = True

    def require_available(self, package_id: int) -> None:
        self.events.append(("revision", package_id))
        if not self.available:
            raise RuntimeError("injected revision failure")


def _coordinator(database, events, *, assets=None, revisions=None):
    return PackageDeleteCoordinator(
        database,
        revisions=revisions or _Revisions(events),
        assets=assets or _Assets(events),
    )


def test_coordinator_resumes_durable_draining_intent_after_crash(database) -> None:
    _package(database, 1)
    _package(database, 2)
    apex_id = _apex(database, "resume.example", current=1)
    ticket = _fence(database, 1, {apex_id: 2}).ticket
    plan = _plan(database, ticket)
    events: list[object] = []

    outcome = _coordinator(database, events).advance(ticket)

    assert outcome.replacements == plan.replacements
    assert ("discard_workflow", 1, ticket.job_id) not in events
    assert events == [
        ("revision", 2),
        ("discard_package", 1, ticket.job_id),
    ]
    with database() as db:
        assert db.get(ApexDomain, apex_id).site_ai_package_id == 2
        assert db.get(SiteAiPackage, 1) is None


def test_coordinator_recovers_explicit_fencing_intent_after_crash(database) -> None:
    _package(database, 1)
    _package(database, 2)
    apex_id = _apex(database, "fenced-resume.example", current=1)
    events: list[object] = []
    ticket = (
        _coordinator(database, events)
        .request(
            1,
            {apex_id: 2},
        )
        .ticket
    )

    # A new coordinator has only durable DB state; no request-local mapping.
    outcome = _coordinator(database, events).advance(ticket)

    assert [
        (replacement.apex_domain_id, replacement.package_id)
        for replacement in outcome.replacements
    ] == [(apex_id, 2)]
    with database() as db:
        assert db.get(ApexDomain, apex_id).site_ai_package_id == 2
        assert db.get(SiteAiPackage, 1) is None


def test_revision_failure_leaves_complete_intent_for_retry(database) -> None:
    _package(database, 1)
    apex_id = _apex(database, "drain.example", current=1)
    events: list[object] = []
    coordinator = _coordinator(
        database,
        events,
        revisions=_Revisions(events, available=False),
    )
    ticket = coordinator.request(1).ticket

    with pytest.raises(RuntimeError, match="injected revision failure"):
        coordinator.advance(ticket)

    with database() as db:
        job = db.get(LlmJob, ticket.job_id)
        apex = db.get(ApexDomain, apex_id)
        assert job.state == STATE_DRAINING
        assert apex.site_ai_package_id == 1
        assert apex.pending_site_ai_package_id == 0
        assert apex.site_ai_package_waiting is True


def test_draining_recovery_rejects_pending_values_outside_durable_intent(
    database,
) -> None:
    _package(database, 1)
    _package(database, 2)
    apex_id = _apex(database, "tampered-intent.example", current=1)
    ticket = _fence(database, 1).ticket
    _plan(database, ticket)
    with database.begin() as db:
        db.get(ApexDomain, apex_id).pending_site_ai_package_id = 2

    with pytest.raises(WorkflowConflict, match="durable drain intent"):
        _coordinator(database, []).advance(ticket)

    with database() as db:
        assert db.get(SiteAiPackage, 1) is not None
        assert db.get(ApexDomain, apex_id).site_ai_package_id == 1


def test_fence_reports_every_conflict_without_poisoning_other_deletions(
    database,
) -> None:
    _package(database, 1)
    _package(database, 2)
    first_apex = _apex(database, "blocked-one.example", current=1)
    second_apex = _apex(database, "blocked-two.example", current=1)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        first = workflow.begin_apex_workflow(first_apex)
        second = workflow.begin_apex_workflow(second_apex)

    before = _database_state(database)
    with database.begin() as db:
        with pytest.raises(DeleteConflictsRemain) as caught:
            PackageDeleteStore(db).fence(1)
    assert caught.value.job_ids == (first.job_id, second.job_id)
    assert _database_state(database) == before

    unrelated = _fence(database, 2)
    with database() as db:
        assert db.get(SiteAiPackage, 1) is not None
        assert db.get(LlmJob, unrelated.ticket.job_id).operation == OP_DELETE


def test_post_commit_cleanup_failure_is_retryable_without_database_rows(
    database,
) -> None:
    _package(database, 1)
    _apex(database, "cleanup.example", current=1)
    events: list[object] = []
    assets = _Assets(events, fail_deleted=True)
    coordinator = _coordinator(database, events, assets=assets)
    ticket = coordinator.request(1).ticket

    with pytest.raises(DeleteCleanupPending) as error:
        coordinator.advance(ticket)
    assert error.value.ticket == ticket
    with database() as db:
        assert db.get(SiteAiPackage, 1) is None
        assert db.get(LlmJob, ticket.job_id) is None

    assets.fail_deleted = False
    retried = coordinator.advance(ticket)
    assert retried.already_committed is True


def test_new_reference_after_draining_rolls_back_final_delete(database) -> None:
    _package(database, 1)
    first = _apex(database, "stable.example", current=1)
    ticket = _fence(database, 1).ticket
    plan = _plan(database, ticket)
    late = _apex(database, "late.example", current=1)

    with database.begin() as db:
        with pytest.raises(WorkflowConflict, match="reference set"):
            PackageDeleteStore(db).finalize(
                plan,
                verified_replacement_package_ids=(0,),
            )

    with database() as db:
        assert db.get(SiteAiPackage, 1) is not None
        assert db.get(LlmJob, ticket.job_id) is not None
        assert db.get(ApexDomain, first).site_ai_package_id == 1
        assert db.get(ApexDomain, late).site_ai_package_id == 1


def test_delete_never_touches_business_tables_and_ids_are_not_reused(database) -> None:
    with database.begin() as db:
        package = SiteAiPackage(
            is_active=True,
            current_commit_oid="business-package-commit",
        )
        db.add(package)
        db.flush()
        package_id = int(package.id)
    _apex(database, "data.example", current=package_id)
    with database.begin() as db:
        db.execute(text("CREATE TABLE package_business_data (value TEXT NOT NULL)"))
        db.execute(text("INSERT INTO package_business_data (value) VALUES ('keep me')"))

    events: list[object] = []
    _coordinator(database, events).delete(package_id)

    with database.begin() as db:
        assert (
            db.execute(text("SELECT value FROM package_business_data")).scalar_one()
            == "keep me"
        )
        replacement = SiteAiPackage(is_active=False)
        db.add(replacement)
        db.flush()
        assert replacement.id > package_id
