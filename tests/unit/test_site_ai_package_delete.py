from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import pytest
from sqlalchemy import text

from webarchiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from webarchiver.route_packages.gates import ExecutionGateQuarantine, GateKey
from webarchiver.site_ai.candidate_store import CandidateScope, CandidateStore
from webarchiver.site_ai.delete_intent import (
    decode_replacement_intent,
    encode_replacement_intent,
)
from webarchiver.site_ai.delete_workflow import (
    ApexReplacement,
    DeleteCleanupPending,
    DeleteConflictsRemain,
    DeleteDrainUnavailable,
    DeleteOutcomeIndeterminate,
    DeleteTicket,
    GatePackageDrainer,
    PackageDeleteCoordinator,
    PackageDeleteStore,
    StoredPackageDeleteAssets,
)
from webarchiver.site_ai.package_asset_lock import package_asset_lock
from webarchiver.site_ai.package_layout import PackageLayout
from webarchiver.site_ai.package_releases import PackageReleaseStore
from webarchiver.site_ai.package_repository import PackageRepository
from webarchiver.site_ai.package_tree import (
    REGULAR_FILE_MODE,
    PackageTree,
    PackageTreeEntry,
)
from webarchiver.site_ai.workflow_state import (
    OP_DELETE,
    OP_REPAIR,
    STATE_ACTIVATION_FAILED,
    STATE_ABORTING,
    STATE_CANCELING,
    STATE_DRAINING,
    STATE_FENCING,
    STATE_GENERATING,
    WorkflowConflict,
    WorkflowInvariantError,
)
from webarchiver.site_ai.workflow_store import WorkflowStore

NOW = datetime(2026, 8, 4, tzinfo=UTC)


@pytest.mark.parametrize("job_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_delete_ticket_accepts_full_signed_job_identity_range(job_id: int) -> None:
    assert DeleteTicket(job_id=job_id, package_id=-1).job_id == job_id


@pytest.mark.parametrize("job_id", (True, 0.0, "0", -(1 << 31) - 1, 1 << 31))
def test_delete_ticket_rejects_non_database_job_identity(job_id: object) -> None:
    with pytest.raises(WorkflowInvariantError, match="delete job id"):
        DeleteTicket(
            job_id=job_id,  # type: ignore[arg-type]
            package_id=-1,
        )


@pytest.mark.parametrize("apex_id", (-(1 << 31), -1, 0, 1, (1 << 31) - 1))
def test_delete_replacement_accepts_full_signed_apex_database_integer(
    apex_id: int,
) -> None:
    encoded = encode_replacement_intent({apex_id: 0}, target_package_id=1)

    assert decode_replacement_intent(encoded, target_package_id=1) == {apex_id: 0}
    assert (
        ApexReplacement(apex_domain_id=apex_id, package_id=0).apex_domain_id == apex_id
    )


@pytest.mark.parametrize("apex_id", (True, "1", 1.0, -(1 << 31) - 1, 1 << 31))
def test_delete_replacement_rejects_invalid_apex_ids(apex_id: object) -> None:
    with pytest.raises(WorkflowInvariantError, match="replacement apex id"):
        encode_replacement_intent(  # type: ignore[arg-type]
            {apex_id: 0},
            target_package_id=1,
        )
    with pytest.raises(WorkflowInvariantError, match="replacement apex id"):
        ApexReplacement(  # type: ignore[arg-type]
            apex_domain_id=apex_id,
            package_id=0,
        )


@pytest.fixture
def database(postgres_session_factory):
    maker = postgres_session_factory
    with maker.begin() as db:
        db.add(SiteAiPackage(id=0, is_active=True))
    yield maker


@pytest.fixture
def concurrent_database(postgres_session_factory):
    maker = postgres_session_factory
    with maker.begin() as db:
        db.add(SiteAiPackage(id=0, is_active=True))
    yield maker


def _package(maker, package_id: int, *, is_active: bool = True) -> None:
    with maker.begin() as db:
        db.add(SiteAiPackage(id=package_id, is_active=is_active))


def _apex(
    maker,
    hostname: str,
    *,
    current: int,
    pending: int | None = None,
    waiting: bool = False,
) -> int:
    with maker.begin() as db:
        row = ApexDomain(
            apex_hostname=hostname,
            site_ai_package_id=current,
            pending_site_ai_package_id=pending,
            site_ai_package_waiting=waiting,
        )
        db.add(row)
        db.flush()
        return int(row.id)


def _fence(maker, package_id: int, replacements=None):
    with maker.begin() as db:
        return PackageDeleteStore(db).fence(package_id, replacements)


def _plan(maker, ticket: DeleteTicket):
    with maker.begin() as db:
        return PackageDeleteStore(db).plan_replacements(ticket)


def _claim(store: WorkflowStore, job_id: int, *, state: str = STATE_GENERATING):
    return store.take_claim(
        job_id,
        owner="worker",
        now=NOW,
        expires_at=NOW + timedelta(minutes=5),
        states=(state,),
    )


def _database_state(maker) -> tuple[tuple[tuple[object, ...], ...], ...]:
    """Snapshot every delete-protocol row, including mutation timestamps."""

    with maker() as db:
        return tuple(
            tuple(
                tuple(row)
                for row in db.execute(
                    text(
                        f'SELECT {", ".join(f"\"{column.name}\"" for column in model.__table__.columns)} '
                        f'FROM "{model.__tablename__}" ORDER BY id'
                    )
                ).all()
            )
            for model in (SiteAiPackage, ApexDomain, LlmJob)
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
class _Snapshots:
    events: list[object]

    def require_available(self, package_id: int) -> None:
        self.events.append(("snapshot", package_id))


@dataclass
class _Drainer:
    events: list[object]
    available: bool = True

    @contextmanager
    def drain(self, package_ids):
        self.events.append(("drain_enter", tuple(package_ids)))
        if not self.available:
            raise DeleteDrainUnavailable("injected drain conflict")
        try:
            yield
        finally:
            self.events.append(("drain_exit", tuple(package_ids)))


class _FailingGateLease:
    def __init__(self, package_id: int, events: list[object], *, fail: bool) -> None:
        self.key = GateKey.package_generation(package_id)
        self.events = events
        self.fail = fail
        self.released = False

    def assert_held(self) -> None:
        if self.released:
            raise RuntimeError("lease is released")

    def release(self) -> None:
        self.events.append(("release", self.key.package_id))
        if self.fail:
            raise RuntimeError(f"release {self.key.package_id} failed")
        self.released = True


class _FailingGateBackend:
    def __init__(self, events: list[object], failing: set[int]) -> None:
        self.events = events
        self.failing = failing

    def acquire_exclusive(self, key: GateKey, *, timeout=None):
        del timeout
        package_id = int(key.package_id)
        self.events.append(("acquire", package_id))
        return _FailingGateLease(
            package_id,
            self.events,
            fail=package_id in self.failing,
        )


def test_gate_drainer_releases_every_lease_and_quarantines_failures() -> None:
    events: list[object] = []
    quarantine = ExecutionGateQuarantine()
    drainer = GatePackageDrainer(
        _FailingGateBackend(events, {1, 3}),
        quarantine=quarantine,
    )

    with pytest.raises(BaseExceptionGroup) as caught:
        with drainer.drain((3, 1, 2)):
            events.append("body")
            raise ValueError("body failed")

    assert events == [
        ("acquire", 1),
        ("acquire", 2),
        ("acquire", 3),
        "body",
        ("release", 3),
        ("release", 2),
        ("release", 1),
    ]
    assert [type(error) for error in caught.value.exceptions] == [
        ValueError,
        RuntimeError,
        RuntimeError,
    ]
    assert quarantine.poisoned is True
    assert quarantine.held_count == 2


def _coordinator(database, events, *, assets=None, drainer=None):
    return PackageDeleteCoordinator(
        database,
        drainer=drainer or _Drainer(events),
        snapshots=_Snapshots(events),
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
        ("drain_enter", (1, 2)),
        ("snapshot", 2),
        ("drain_exit", (1, 2)),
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


def test_drain_failure_leaves_complete_intent_for_retry(database) -> None:
    _package(database, 1)
    apex_id = _apex(database, "drain.example", current=1)
    events: list[object] = []
    coordinator = _coordinator(database, events, drainer=_Drainer(events, False))
    ticket = coordinator.request(1).ticket

    with pytest.raises(DeleteDrainUnavailable):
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
        package = SiteAiPackage(is_active=True)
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


@dataclass(frozen=True)
class _StoredAssetCase:
    layout: PackageLayout
    repository: PackageRepository
    releases: PackageReleaseStore
    candidates: CandidateStore
    assets: StoredPackageDeleteAssets
    commit_oid: str


def _stored_asset_case(tmp_path: Path, ticket: DeleteTicket) -> _StoredAssetCase:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    releases = PackageReleaseStore(layout, repository)
    candidates = CandidateStore(layout.candidates)
    scope = CandidateScope(ticket.job_id, 1)
    candidates.fence_claim(
        scope,
        package_id=ticket.package_id,
        retain_reviewed=False,
    )
    workspace = candidates.create_workspace(
        scope,
        package_id=ticket.package_id,
    )
    workspace.joinpath("draft.py").write_text("candidate", encoding="utf-8")
    tree = PackageTree.from_entries(
        (
            PackageTreeEntry(
                path="router.py",
                data=b"def run(ctx, request): return None\n",
                mode=REGULAR_FILE_MODE,
            ),
        )
    )
    prepared = repository.prepare_accepted(
        package_id=ticket.package_id,
        job_id=str(ticket.job_id),
        candidate=tree,
        expected_digest=tree.digest,
        is_new_package=True,
    )
    release = releases.materialize_prepared(prepared)
    repository.advance_accepted(prepared)
    releases.activate(release, expected_current=None)
    return _StoredAssetCase(
        layout=layout,
        repository=repository,
        releases=releases,
        candidates=candidates,
        assets=StoredPackageDeleteAssets(
            repository=repository,
            releases=releases,
            candidates=candidates,
        ),
        commit_oid=prepared.commit_oid,
    )


def test_concrete_asset_cleanup_removes_candidate_refs_pointer_and_releases(
    database,
    tmp_path: Path,
) -> None:
    _package(database, 1)
    ticket = _fence(database, 1).ticket
    case = _stored_asset_case(tmp_path, ticket)

    def require_fencing(observed: DeleteTicket) -> None:
        with database() as db:
            assert PackageDeleteStore(db).get_delete(observed).state == STATE_FENCING

    def require_committed(observed: DeleteTicket) -> None:
        with database() as db:
            assert PackageDeleteStore(db).deletion_committed(observed)

    case.assets.discard_superseded_workflow(
        ticket,
        verify_ticket=require_fencing,
    )
    assert case.repository.publishing_base(1, str(ticket.job_id)) is None
    assert case.repository.publishing_candidate(1, str(ticket.job_id)) is None
    assert not case.layout.candidate(str(ticket.job_id)).exists()
    assert case.releases.pointer_commit(1) == case.commit_oid

    plan = _plan(database, ticket)
    with database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(),
        )

    case.assets.discard_deleted_package(
        ticket,
        verify_ticket=require_committed,
    )
    case.assets.discard_deleted_package(
        ticket,
        verify_ticket=require_committed,
    )
    assert case.repository.accepted_commit(1) is None
    assert case.releases.pointer_commit(1) is None
    assert not case.layout.package_releases(1).exists()


def test_superseded_cleanup_rechecks_ticket_after_waiting_for_asset_lock(
    concurrent_database,
    tmp_path: Path,
) -> None:
    _package(concurrent_database, 1)
    ticket = _fence(concurrent_database, 1).ticket
    case = _stored_asset_case(tmp_path, ticket)
    started = Event()
    verified = Event()

    def verify_fencing(observed: DeleteTicket) -> None:
        verified.set()
        with concurrent_database() as db:
            job = PackageDeleteStore(db).get_delete(observed)
            if job.state != STATE_FENCING:
                raise WorkflowConflict("delete coordinator is no longer fencing")

    def cleanup() -> None:
        started.set()
        case.assets.discard_superseded_workflow(
            ticket,
            verify_ticket=verify_fencing,
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with package_asset_lock(case.layout, ticket.package_id):
            future = pool.submit(cleanup)
            assert started.wait(timeout=2)
            assert not verified.wait(timeout=0.1)
            _plan(concurrent_database, ticket)

        with pytest.raises(WorkflowConflict, match="no longer fencing"):
            future.result(timeout=5)

    assert verified.is_set()
    assert (
        case.repository.publishing_candidate(1, str(ticket.job_id)) == case.commit_oid
    )
    assert case.layout.candidate(str(ticket.job_id)).is_dir()
    assert case.releases.pointer_commit(1) == case.commit_oid


def test_deleted_cleanup_rechecks_ticket_after_waiting_for_asset_lock(
    concurrent_database,
    tmp_path: Path,
) -> None:
    _package(concurrent_database, 1)
    ticket = _fence(concurrent_database, 1).ticket
    case = _stored_asset_case(tmp_path, ticket)
    plan = _plan(concurrent_database, ticket)
    with concurrent_database.begin() as db:
        PackageDeleteStore(db).finalize(
            plan,
            verified_replacement_package_ids=(),
        )
    started = Event()
    verified = Event()

    def verify_committed(observed: DeleteTicket) -> None:
        verified.set()
        with concurrent_database() as db:
            if not PackageDeleteStore(db).deletion_committed(observed):
                raise WorkflowConflict("package deletion is not committed")

    def cleanup() -> None:
        started.set()
        case.assets.discard_deleted_package(
            ticket,
            verify_ticket=verify_committed,
        )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with package_asset_lock(case.layout, ticket.package_id):
            future = pool.submit(cleanup)
            assert started.wait(timeout=2)
            assert not verified.wait(timeout=0.1)
            _package(concurrent_database, 1)

        with pytest.raises(DeleteOutcomeIndeterminate):
            future.result(timeout=5)

    assert verified.is_set()
    assert case.repository.accepted_commit(1) == case.commit_oid
    assert (
        case.repository.publishing_candidate(1, str(ticket.job_id)) == case.commit_oid
    )
    assert case.layout.candidate(str(ticket.job_id)).is_dir()
    assert case.releases.pointer_commit(1) == case.commit_oid
    assert case.layout.package_releases(1).is_dir()
