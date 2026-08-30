from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import text

from aichiver.db.models import (
    ApexDomain,
    FrontendReleaseManifest,
    LlmJob,
    SiteAiPackage,
)
from aichiver.site_ai.extensions.frontend import (
    FrontendRegistrationIdentity,
    frontend_revision_token,
)
from aichiver.site_ai.workflow.delete.models import DeleteConflictsRemain
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
from aichiver.site_ai.workflow.state import (
    ClaimToken,
    OP_DELETE,
    OP_REPAIR,
    STATE_ABORTING,
    STATE_ACTIVATED,
    STATE_ACTIVATION_FAILED,
    STATE_CANCELING,
    STATE_DRAINING,
    STATE_FENCING,
    STATE_GENERATING,
    WorkflowConflict,
    WorkflowInvariantError,
)
from aichiver.site_ai.workflow.store.store import WorkflowStore
from tests.integration.site_ai.workflow.delete.support import (
    NOW,
    apex as _apex,
    claim as _claim,
    database_state as _database_state,
    fence as _fence,
    package as _package,
    plan as _plan,
)


def test_package_zero_cannot_enter_delete_workflow(database) -> None:
    with database.begin() as db:
        with pytest.raises(WorkflowInvariantError, match="package 0"):
            PackageDeleteStore(db).fence(0)

    with database() as db:
        assert db.get(SiteAiPackage, 0).is_active is True
        assert db.query(LlmJob).count() == 0


def test_delete_fence_persists_canonical_bounded_replacement_intent(database) -> None:
    _package(database, 1)

    fence = _fence(database, 1, {10: 0, 2: 0})

    with database() as db:
        job = db.get(LlmJob, fence.ticket.job_id)
        assert job.review_instruction == '{"2":0,"10":0}'
        assert PackageDeleteStore(db).replacement_intent(fence.ticket) == {
            2: 0,
            10: 0,
        }

    _package(database, 2)
    oversized = {apex_id: 0 for apex_id in range(1, 3_000)}
    with database.begin() as db:
        with pytest.raises(WorkflowInvariantError, match="byte limit"):
            PackageDeleteStore(db).fence(2, oversized)
    with database() as db:
        assert db.get(SiteAiPackage, 2).is_active is True
        assert db.query(LlmJob).filter(LlmJob.target_package_id == 2).count() == 0


def test_same_delete_intent_is_idempotent_before_and_after_drain(database) -> None:
    _package(database, 1)
    _package(database, 2)
    apex_id = _apex(database, "idempotent-intent.example", current=1)

    first = _fence(database, 1, {apex_id: 2})
    retried = _fence(database, 1, {apex_id: 2})
    assert retried.ticket == first.ticket
    assert retried.job.claim_epoch == first.job.claim_epoch
    assert retried.job.review_instruction == first.job.review_instruction

    _plan(database, first.ticket)
    draining_retry = _fence(database, 1, {apex_id: 2})
    assert draining_retry.ticket == first.ticket
    assert draining_retry.job.state == STATE_DRAINING
    assert draining_retry.job.claim_epoch == first.job.claim_epoch


@pytest.mark.parametrize(
    "replacements",
    (
        {True: 0},
        {-(1 << 31) - 1: 0},
        {1 << 31: 0},
        {1: True},
        {(1 << 63): 0},
        {1: (1 << 63)},
    ),
)
def test_delete_fence_rejects_non_database_integer_intent(
    database,
    replacements,
) -> None:
    _package(database, 1)

    with database.begin() as db:
        with pytest.raises(WorkflowInvariantError):
            PackageDeleteStore(db).fence(1, replacements)

    with database() as db:
        assert db.get(SiteAiPackage, 1).is_active is True
        assert db.query(LlmJob).count() == 0


@pytest.mark.parametrize(
    ("operation", "state", "corrupt_column", "expected_error"),
    (
        (OP_DELETE, STATE_FENCING, "operation", ValueError),
        (OP_DELETE, STATE_FENCING, "state", ValueError),
        (OP_DELETE, STATE_GENERATING, None, WorkflowInvariantError),
        (OP_REPAIR, STATE_FENCING, None, WorkflowInvariantError),
    ),
)
def test_malformed_target_writer_cannot_partially_fence_package(
    database,
    operation: str,
    state: str,
    corrupt_column: str | None,
    expected_error: type[Exception],
) -> None:
    _package(database, 1)
    with database.begin() as db:
        row = LlmJob(
            apex_domain_id=None,
            target_package_id=1,
            operation=operation,
            state=state,
            claim_epoch=7,
        )
        db.add(row)
        db.flush()
        if corrupt_column == "operation":
            db.execute(
                text("UPDATE llm_jobs SET operation = 32767 WHERE id = :job_id"),
                {"job_id": int(row.id)},
            )
        elif corrupt_column == "state":
            db.execute(
                text("UPDATE llm_jobs SET state = 32767 WHERE id = :job_id"),
                {"job_id": int(row.id)},
            )

    before = _database_state(database)
    with database.begin() as db:
        with pytest.raises(expected_error):
            PackageDeleteStore(db).fence(1)
    assert _database_state(database) == before


def test_fence_takes_over_writer_in_place_and_invalidates_old_claim(database) -> None:
    _package(database, 1)
    apex_id = _apex(database, "writer.example", current=1)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        opened = workflow.begin_apex_workflow(apex_id)
        lease = _claim(workflow, opened.job_id)
        workflow.select_existing_target(lease.token, 1)
        old_epoch = lease.token.epoch

    fence = _fence(database, 1)
    assert fence.took_over_writer is True
    assert fence.ticket.job_id == opened.job_id
    assert fence.job.operation == OP_DELETE
    assert fence.job.state == STATE_FENCING
    assert fence.job.claim_epoch == old_epoch + 1
    assert fence.job.claim_owner is None

    with database.begin() as db:
        assert db.get(SiteAiPackage, 1).is_active is False
        with pytest.raises(WorkflowConflict):
            WorkflowStore(db).mark_validating(lease.token, "a" * 64)


def test_fence_takes_over_activated_writer_and_clears_activation_journal(
    database,
) -> None:
    _package(database, 1)
    apex_id = _apex(database, "activated-writer.example", current=1)
    with database.begin() as db:
        job = LlmJob(
            apex_domain_id=apex_id,
            target_package_id=1,
            operation=OP_REPAIR,
            state=STATE_ACTIVATED,
            candidate_commit_oid="a" * 64,
            claim_owner="publisher",
            claim_epoch=7,
            claim_expires_at=NOW + timedelta(minutes=5),
            activation_expected_current_package_id=1,
            activation_expected_current_commit_oid="package-1-commit",
        )
        db.add(job)
        db.flush()
        job_id = int(job.id)
        token = ClaimToken(job_id=job_id, owner="publisher", epoch=7)
        assert WorkflowStore(db).get_job(job_id).state == STATE_ACTIVATED

    fence = _fence(database, 1)

    assert fence.took_over_writer is True
    assert fence.ticket.job_id == job_id
    assert fence.job.operation == OP_DELETE
    assert fence.job.state == STATE_FENCING
    assert fence.job.candidate_commit_oid is None
    assert fence.job.activation_expected_current_package_id is None
    assert fence.job.activation_expected_current_commit_oid is None
    assert fence.job.claim_owner is None
    assert fence.job.claim_expires_at is None
    assert fence.job.claim_epoch == token.epoch + 1

    with database.begin() as db:
        with pytest.raises(WorkflowConflict):
            WorkflowStore(db).finish_activation(token)

    plan = _plan(database, fence.ticket)
    assert plan.as_mapping() == {apex_id: 0}
    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(0,),
        )

    with database() as db:
        assert db.get(SiteAiPackage, 1) is None
        assert db.get(LlmJob, job_id) is None
        apex = db.get(ApexDomain, apex_id)
        assert apex.site_ai_package_id == 0
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False


def test_null_target_workflow_must_settle_before_delete_fencing(database) -> None:
    _package(database, 1)
    already_open = _apex(database, "open.example", current=1)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        opened = workflow.begin_apex_workflow(already_open)
        _claim(workflow, opened.job_id)

    before = _database_state(database)
    with database.begin() as db:
        with pytest.raises(DeleteConflictsRemain) as caught:
            PackageDeleteStore(db).fence(1)
    assert caught.value.job_ids == (opened.job_id,)
    assert _database_state(database) == before

    with database.begin() as db:
        workflow = WorkflowStore(db)
        workflow.request_user_cancel(opened.job_id)
        lease = _claim(workflow, opened.job_id, state=STATE_CANCELING)
        workflow.settle_cancel(lease.token)

    assert _fence(database, 1).took_over_writer is False


def test_committed_fence_blocks_new_workflow_and_stale_target_selection(
    database,
) -> None:
    _package(database, 1)
    _package(database, 2)
    idle = _apex(database, "idle.example", current=1)
    selecting = _apex(database, "selecting.example", current=2)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        opened = workflow.begin_apex_workflow(selecting)
        lease = _claim(workflow, opened.job_id)

    _fence(database, 1)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        with pytest.raises(WorkflowConflict, match="deletion"):
            workflow.begin_apex_workflow(idle)
        with pytest.raises(WorkflowConflict):
            workflow.select_existing_target(lease.token, 1)


def test_default_replacement_is_durable_then_finalized_atomically(database) -> None:
    _package(database, 1)
    first = _apex(database, "one.example", current=1)
    second = _apex(database, "two.example", current=1)
    ticket = _fence(database, 1).ticket

    plan = _plan(database, ticket)
    assert plan.as_mapping() == {first: 0, second: 0}
    with database() as db:
        job = db.get(LlmJob, ticket.job_id)
        assert job.operation == OP_DELETE
        assert job.state == STATE_DRAINING
        for apex_id in (first, second):
            apex = db.get(ApexDomain, apex_id)
            assert apex.site_ai_package_id == 1
            assert apex.pending_site_ai_package_id == 0
            assert apex.site_ai_package_waiting is True

    with database.begin() as db:
        outcome = PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(0,),
        )
    assert outcome.replacements == plan.replacements
    with database() as db:
        assert db.get(SiteAiPackage, 1) is None
        assert db.get(LlmJob, ticket.job_id) is None
        for apex_id in (first, second):
            apex = db.get(ApexDomain, apex_id)
            assert apex.site_ai_package_id == 0
            assert apex.pending_site_ai_package_id is None
            assert apex.site_ai_package_waiting is False


def test_finalize_atomically_removes_every_frontend_fact(database) -> None:
    _package(database, 1)
    apex_id = _apex(database, "frontend-delete.example", current=1)
    registration = FrontendRegistrationIdentity("console", "frontend/dist")
    source_revision = "package-1-commit"
    revision = frontend_revision_token(
        package_id=1,
        source_revision=source_revision,
        registration=registration,
    )
    with database.begin() as db:
        package = db.get(SiteAiPackage, 1)
        assert package is not None
        package.frontend_registered_name = registration.name
        package.frontend_static_root = registration.static_root
        db.add(
            FrontendReleaseManifest(
                package_id=1,
                package_revision=revision,
                source_revision=source_revision,
                registered_name=registration.name,
                static_root=registration.static_root,
                superseded_until=NOW + timedelta(minutes=5),
            )
        )

    ticket = _fence(database, 1).ticket
    plan = _plan(database, ticket)
    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(0,),
        )

    with database() as db:
        assert db.get(SiteAiPackage, 1) is None
        assert db.get(LlmJob, ticket.job_id) is None
        assert db.get(FrontendReleaseManifest, revision) is None
        apex = db.get(ApexDomain, apex_id)
        assert apex.site_ai_package_id == 0
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False


def test_explicit_replacement_must_be_a_different_active_package(database) -> None:
    _package(database, 1)
    _package(database, 2)
    _package(database, 3, is_active=False)
    apex_id = _apex(database, "mapped.example", current=1)
    with database.begin() as db:
        with pytest.raises(WorkflowInvariantError, match="cannot be the target"):
            PackageDeleteStore(db).fence(1, {apex_id: 1})

    with database.begin() as db:
        with pytest.raises(WorkflowConflict, match="not active"):
            PackageDeleteStore(db).fence(1, {apex_id: 3})

    ticket = _fence(database, 1, {apex_id: 2}).ticket
    plan = _plan(database, ticket)
    assert plan.as_mapping() == {apex_id: 2}
    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(2,),
        )
    with database() as db:
        assert db.get(ApexDomain, apex_id).site_ai_package_id == 2


def test_replacement_with_existing_writer_cannot_enter_fencing(database) -> None:
    _package(database, 1)
    _package(database, 2)
    victim = _apex(database, "victim.example", current=1)
    writer = _apex(database, "writer.example", current=2)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        opened = workflow.begin_apex_workflow(writer)
        lease = _claim(workflow, opened.job_id)
        workflow.select_existing_target(lease.token, 2)

    with database.begin() as db:
        with pytest.raises(WorkflowConflict, match="unfinished writer"):
            PackageDeleteStore(db).fence(1, {victim: 2})

    with database() as db:
        assert db.get(SiteAiPackage, 1).is_active is True
        assert db.query(LlmJob).filter(LlmJob.operation == OP_DELETE).count() == 0
        apex = db.get(ApexDomain, victim)
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False


def test_draining_replacement_is_reserved_until_delete_commits(database) -> None:
    _package(database, 1)
    _package(database, 2)
    _package(database, 3)
    victim = _apex(database, "reserved-victim.example", current=1)
    repair_apex = _apex(database, "reserved-repair.example", current=2)
    selecting_apex = _apex(database, "reserved-select.example", current=3)
    ticket = _fence(database, 1, {victim: 2}).ticket
    plan = _plan(database, ticket)

    with database.begin() as db:
        workflow = WorkflowStore(db)
        opened = workflow.begin_apex_workflow(selecting_apex)
        lease = _claim(workflow, opened.job_id)

    with database.begin() as db:
        with pytest.raises(WorkflowConflict, match="reserved"):
            WorkflowStore(db).select_existing_target(lease.token, 2)
    with database.begin() as db:
        with pytest.raises(WorkflowConflict, match="reserved"):
            WorkflowStore(db).begin_repair(repair_apex, 2)
    with database.begin() as db:
        with pytest.raises(WorkflowConflict, match="reserved"):
            PackageDeleteStore(db).fence(2)

    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(2,),
        )
    with database.begin() as db:
        selected = WorkflowStore(db).select_existing_target(lease.token, 2)
    assert selected.target_package_id == 2


def test_cross_target_workflow_must_settle_before_delete_fencing(database) -> None:
    _package(database, 1)
    _package(database, 2)
    first_apex = _apex(database, "cross-one.example", current=2)
    second_apex = _apex(database, "cross-two.example", current=1)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        first = workflow.begin_apex_workflow(first_apex)
        first_lease = _claim(workflow, first.job_id)
        workflow.select_existing_target(first_lease.token, 1)
        second = workflow.begin_apex_workflow(second_apex)
        second_lease = _claim(workflow, second.job_id)
        workflow.select_existing_target(second_lease.token, 2)

    before = _database_state(database)
    with database.begin() as db:
        with pytest.raises(DeleteConflictsRemain) as caught:
            PackageDeleteStore(db).fence(1)
    assert caught.value.job_ids == (second.job_id,)
    assert _database_state(database) == before

    with database.begin() as db:
        workflow = WorkflowStore(db)
        workflow.request_user_cancel(second.job_id)
        lease = _claim(workflow, second.job_id, state=STATE_ABORTING)
        workflow.settle_abort(lease.token)

    first_delete = _fence(database, 1)
    assert first_delete.took_over_writer is True
    assert first_delete.ticket.job_id == first.job_id
    plan = _plan(database, first_delete.ticket)
    assert plan.as_mapping() == {second_apex: 0}


def test_explicit_delete_intents_cannot_reserve_each_other(database) -> None:
    _package(database, 1)
    _package(database, 2)
    first_apex = _apex(database, "intent-one.example", current=1)
    second_apex = _apex(database, "intent-two.example", current=2)

    first = _fence(database, 1, {first_apex: 2})
    with database.begin() as db:
        with pytest.raises(
            WorkflowConflict,
            match="not active|reserved|unfinished writer",
        ):
            PackageDeleteStore(db).fence(2, {second_apex: 1})

    with database() as db:
        assert db.get(LlmJob, first.ticket.job_id).state == STATE_FENCING
        assert db.get(SiteAiPackage, 1).is_active is False
        assert db.get(SiteAiPackage, 2).is_active is True
        assert db.query(LlmJob).filter(LlmJob.operation == OP_DELETE).count() == 1


def test_fencing_replacement_reservation_blocks_package_writers(database) -> None:
    _package(database, 1)
    _package(database, 2)
    _package(database, 3)
    victim = _apex(database, "fencing-victim.example", current=1)
    writer_apex = _apex(database, "fencing-writer.example", current=3)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        opened = workflow.begin_apex_workflow(writer_apex)
        lease = _claim(workflow, opened.job_id)

    _fence(database, 1, {victim: 2})

    with database.begin() as db:
        with pytest.raises(WorkflowConflict, match="reserved"):
            WorkflowStore(db).select_existing_target(lease.token, 2)


def test_stale_delete_planner_cannot_commit_replaced_intent(database) -> None:
    _package(database, 1)
    _package(database, 2)
    _package(database, 3)
    apex_id = _apex(database, "intent-race.example", current=1)
    ticket = _fence(database, 1, {apex_id: 2}).ticket
    with database() as db:
        stale = PackageDeleteStore(db).get_delete(ticket)

    updated = _fence(database, 1, {apex_id: 3})
    assert updated.job.claim_epoch == stale.claim_epoch + 1

    class StaleIntentStore(PackageDeleteStore):
        def get_delete(self, requested_ticket):
            assert requested_ticket == ticket
            return stale

    with database.begin() as db:
        with pytest.raises(WorkflowConflict, match="intent changed"):
            StaleIntentStore(db).plan_replacements(ticket)

    plan = _plan(database, ticket)
    assert plan.as_mapping() == {apex_id: 3}


def test_pending_only_origin_is_cleared_when_writer_becomes_delete_coordinator(
    database,
) -> None:
    _package(database, 1)
    _package(database, 2)
    apex_id = _apex(database, "reuse.example", current=2)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        opened = workflow.begin_apex_workflow(apex_id)
        lease = _claim(workflow, opened.job_id)
        workflow.select_existing_target(lease.token, 1)

    fence = _fence(database, 1)
    plan = _plan(database, fence.ticket)
    assert plan.replacements == ()
    with database() as db:
        apex = db.get(ApexDomain, apex_id)
        assert apex.site_ai_package_id == 2
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False
        assert db.get(LlmJob, fence.ticket.job_id).apex_domain_id is None

    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(),
        )
    with database() as db:
        assert db.get(SiteAiPackage, 1) is None
        assert db.get(ApexDomain, apex_id).site_ai_package_id == 2


def test_cross_target_activation_failure_has_an_explicit_delete_path(
    database,
) -> None:
    """Delete the pending writer first, then the package it had replaced."""

    _package(database, 1)
    _package(database, 2, is_active=False)
    apex_id = _apex(
        database,
        "activation-failed.example",
        current=1,
        pending=2,
        waiting=True,
    )
    with database.begin() as db:
        job = LlmJob(
            apex_domain_id=apex_id,
            target_package_id=2,
            operation=OP_REPAIR,
            state=STATE_ACTIVATION_FAILED,
            claim_epoch=3,
        )
        db.add(job)
        db.flush()
        job_id = int(job.id)

    before = _database_state(database)
    with database.begin() as db:
        with pytest.raises(DeleteConflictsRemain) as caught:
            PackageDeleteStore(db).fence(1)
    assert caught.value.job_ids == (job_id,)
    assert _database_state(database) == before

    pending_delete = _fence(database, 2)
    assert pending_delete.took_over_writer is True
    assert pending_delete.ticket.job_id == job_id
    pending_plan = _plan(database, pending_delete.ticket)
    assert pending_plan.replacements == ()
    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            pending_plan,
            verified_replacement_package_ids=(),
        )
    with database() as db:
        apex = db.get(ApexDomain, apex_id)
        assert db.get(SiteAiPackage, 2) is None
        assert apex.site_ai_package_id == 1
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False

    current_delete = _fence(database, 1)
    current_plan = _plan(database, current_delete.ticket)
    assert current_plan.as_mapping() == {apex_id: 0}
    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            current_plan,
            verified_replacement_package_ids=(0,),
        )
    with database() as db:
        apex = db.get(ApexDomain, apex_id)
        assert db.get(SiteAiPackage, 1) is None
        assert apex.site_ai_package_id == 0
        assert apex.pending_site_ai_package_id is None
        assert apex.site_ai_package_waiting is False


def test_unclaimed_null_target_job_blocks_fence_without_mutation(database) -> None:
    _package(database, 1)
    apex_id = _apex(database, "conflict.example", current=1)
    with database.begin() as db:
        workflow = WorkflowStore(db)
        opened = workflow.begin_apex_workflow(apex_id)
    before = _database_state(database)
    with database.begin() as db:
        with pytest.raises(DeleteConflictsRemain) as caught:
            PackageDeleteStore(db).fence(1)
    assert caught.value.job_ids == (opened.job_id,)
    assert _database_state(database) == before

    with database.begin() as db:
        workflow = WorkflowStore(db)
        workflow.request_user_cancel(opened.job_id)
        lease = _claim(workflow, opened.job_id, state=STATE_CANCELING)
        workflow.settle_cancel(lease.token)

    ticket = _fence(database, 1).ticket
    assert _plan(database, ticket).as_mapping() == {apex_id: 0}
