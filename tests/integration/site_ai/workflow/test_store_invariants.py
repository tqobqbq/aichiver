from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.site_ai.workflow.state import (
    ClaimToken,
    OP_CHANGE,
    OP_CREATE,
    OP_DELETE,
    OP_REPAIR,
    OP_REUSE,
    OP_SELECT,
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_ABORTING,
    STATE_ACTIVATED,
    STATE_ACTIVATION_FAILED,
    STATE_AWAITING_REVIEW,
    STATE_CANCELING,
    STATE_DRAINING,
    STATE_FENCING,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_REJECTING,
    STATE_VALIDATING,
    WorkflowConflict,
    WorkflowInvariantError,
)
from aichiver.site_ai.workflow.store.store import WorkflowStore

COMMIT_A = "commit-a"
COMMIT_B = "commit-b"
NOW = datetime(2026, 8, 4, tzinfo=UTC)


def _add_apex(db, *, current: int = 0, hostname: str = "example.com") -> ApexDomain:
    if current and db.get(SiteAiPackage, current) is None:
        db.add(
            SiteAiPackage(
                id=current,
                is_active=True,
                current_commit_oid=f"package-{current}-commit",
            )
        )
        db.flush()
    apex = ApexDomain(
        apex_hostname=hostname,
        site_ai_package_id=current,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
    )
    db.add(apex)
    db.flush()
    db.commit()
    return apex


def _claim(store: WorkflowStore, job_id: int, owner: str = "worker-1"):
    return store.take_claim(
        job_id,
        owner=owner,
        now=NOW,
        expires_at=NOW + timedelta(minutes=5),
        states=(STATE_GENERATING,),
    )


_CANDIDATE_STATES = frozenset(
    {
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_REJECTING,
    }
)


def _persist_job(
    db,
    apex_id: int,
    *,
    operation: str,
    state: str,
    **changes,
) -> int:
    values = {
        "apex_domain_id": (
            None if operation == OP_DELETE and state == STATE_DRAINING else apex_id
        ),
        "target_package_id": None if operation == OP_SELECT else 1,
        "operation": operation,
        "state": state,
        "review_instruction": "{}" if operation == OP_DELETE else None,
        "candidate_commit_oid": COMMIT_A if state in _CANDIDATE_STATES else None,
        "claim_owner": None,
        "claim_epoch": 1,
        "claim_expires_at": None,
        "activation_expected_current_package_id": (
            (1 if operation in {OP_CHANGE, OP_REPAIR} else 0)
            if state in {STATE_PUBLISHING, STATE_ACTIVATED}
            else None
        ),
        "activation_expected_current_commit_oid": (
            None
            if operation == OP_CREATE
            or state not in {STATE_PUBLISHING, STATE_ACTIVATED}
            else "package-1-commit"
        ),
    }
    values.update(changes)
    row = LlmJob(**values)
    db.add(row)
    db.commit()
    return int(row.id)


def _raw_job_values(db, job_id: int) -> tuple[object, ...]:
    db.expire_all()
    row = db.get(LlmJob, job_id)
    assert row is not None
    return (
        row.id,
        row.apex_domain_id,
        row.target_package_id,
        row.operation,
        row.state,
        row.review_instruction,
        row.candidate_commit_oid,
        row.claim_owner,
        row.claim_epoch,
        row.claim_expires_at,
        row.activation_expected_current_package_id,
        row.activation_expected_current_commit_oid,
    )


def test_claim_epoch_fences_stale_workers(db) -> None:
    apex = _add_apex(db)
    store = WorkflowStore(db)
    job = store.begin_apex_workflow(apex.id)
    db.commit()
    first = _claim(store, job.job_id, owner="worker-old")
    db.commit()

    with pytest.raises(WorkflowConflict):
        store.take_claim(
            job.job_id,
            owner="worker-new",
            now=NOW + timedelta(minutes=1),
            expires_at=NOW + timedelta(minutes=6),
            states=(STATE_GENERATING,),
        )
    second = store.take_claim(
        job.job_id,
        owner="worker-new",
        now=NOW + timedelta(minutes=6),
        expires_at=NOW + timedelta(minutes=11),
        states=(STATE_GENERATING,),
    )
    assert second.token.epoch == first.token.epoch + 1
    assert second.previous_epoch == first.token.epoch
    with pytest.raises(WorkflowConflict):
        store.renew_claim(first.token, expires_at=NOW + timedelta(minutes=20))


def test_persisted_unknown_operation_or_state_fails_closed(db) -> None:
    apex = _add_apex(db)
    corrupt_operation = LlmJob(
        apex_domain_id=apex.id,
        target_package_id=None,
        operation=OP_SELECT,
        state=STATE_GENERATING,
        claim_epoch=0,
    )
    corrupt_state = LlmJob(
        apex_domain_id=apex.id,
        target_package_id=None,
        operation=OP_SELECT,
        state=STATE_GENERATING,
        claim_epoch=0,
    )
    db.add_all((corrupt_operation, corrupt_state))
    db.flush()
    corrupt_operation_id = int(corrupt_operation.id)
    corrupt_state_id = int(corrupt_state.id)
    db.execute(
        text("UPDATE llm_jobs SET operation = 32767 WHERE id = :job_id"),
        {"job_id": corrupt_operation_id},
    )
    db.execute(
        text("UPDATE llm_jobs SET state = 32767 WHERE id = :job_id"),
        {"job_id": corrupt_state_id},
    )
    db.commit()

    with pytest.raises(ValueError, match="unknown stored LlmOperation code"):
        WorkflowStore(db).get_job(corrupt_operation_id)
    with pytest.raises(ValueError, match="unknown stored LlmState code"):
        WorkflowStore(db).get_job(corrupt_state_id)


@pytest.mark.parametrize(
    ("operation", "changes", "message"),
    (
        (
            OP_SELECT,
            {"apex_domain_id": None},
            "select workflow requires an apex and no target package",
        ),
        (
            OP_SELECT,
            {"target_package_id": 1},
            "select workflow requires an apex and no target package",
        ),
        *(
            (
                operation,
                {"apex_domain_id": None},
                "package workflow requires an apex and target package",
            )
            for operation in (OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR)
        ),
        *(
            (
                operation,
                {"target_package_id": None},
                "package workflow requires an apex and target package",
            )
            for operation in (OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR)
        ),
        *(
            (
                operation,
                {"target_package_id": target},
                "target package id",
            )
            for operation in (OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR)
            for target in (0,)
        ),
        (
            OP_DELETE,
            {"target_package_id": None},
            "delete workflow requires a target package",
        ),
        (
            OP_DELETE,
            {"target_package_id": 0},
            "target package id",
        ),
    ),
)
def test_store_rejects_noncanonical_operation_identity_shape(
    db,
    operation: str,
    changes: dict[str, object],
    message: str,
) -> None:
    apex = _add_apex(db, current=1)
    state = STATE_FENCING if operation == OP_DELETE else STATE_GENERATING
    job_id = _persist_job(
        db,
        apex.id,
        operation=operation,
        state=state,
        **changes,
    )

    with pytest.raises(WorkflowInvariantError, match=message):
        WorkflowStore(db).get_job(job_id)


@pytest.mark.parametrize("job_id", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_store_accepts_full_signed_job_identity_range(db, job_id: int) -> None:
    apex = _add_apex(db)
    db.add(
        LlmJob(
            id=job_id,
            apex_domain_id=apex.id,
            target_package_id=None,
            operation=OP_SELECT,
            state=STATE_GENERATING,
            claim_epoch=0,
        )
    )
    db.commit()

    assert WorkflowStore(db).get_job(job_id).job_id == job_id


@pytest.mark.parametrize("operation", (OP_CREATE, OP_DELETE))
def test_store_accepts_negative_nondefault_package_identity(
    db,
    operation: str,
) -> None:
    db.add(
        SiteAiPackage(
            id=-1,
            is_active=True,
            current_commit_oid="negative-package-commit",
        )
    )
    db.commit()
    apex = _add_apex(db)
    state = STATE_FENCING if operation == OP_DELETE else STATE_GENERATING
    job_id = _persist_job(
        db,
        apex.id,
        operation=operation,
        state=state,
        target_package_id=-1,
    )

    assert WorkflowStore(db).get_job(job_id).target_package_id == -1


@pytest.mark.parametrize(
    "state",
    (
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_REJECTING,
    ),
)
@pytest.mark.parametrize("commit_oid", (" padded", "padded "))
def test_store_requires_a_normalized_opaque_commit_in_candidate_state(
    db,
    state: str,
    commit_oid: str,
) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=OP_CREATE,
        state=state,
        candidate_commit_oid=commit_oid,
    )

    with pytest.raises(
        WorkflowInvariantError,
        match="candidate commit OID must be non-empty opaque text",
    ):
        WorkflowStore(db).get_job(job_id)


@pytest.mark.parametrize("commit_oid", (None, ""))
def test_database_requires_a_nonempty_commit_in_candidate_states(
    db,
    commit_oid: str | None,
) -> None:
    apex = _add_apex(db, current=1)

    with pytest.raises(
        IntegrityError,
        match="ck_llm_jobs_candidate_commit_shape",
    ):
        _persist_job(
            db,
            apex.id,
            operation=OP_CREATE,
            state=STATE_VALIDATING,
            candidate_commit_oid=commit_oid,
        )
    db.rollback()


@pytest.mark.parametrize("commit_oid", ("A" * 64, "g" * 40, "opaque"))
def test_store_does_not_duplicate_git_oid_validation(db, commit_oid: str) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=OP_CREATE,
        state=STATE_VALIDATING,
        candidate_commit_oid=commit_oid,
    )

    assert WorkflowStore(db).get_job(job_id).candidate_commit_oid == commit_oid


@pytest.mark.parametrize(
    ("operation", "state"),
    (
        (OP_REUSE, STATE_ACTIVATION_FAILED),
        (OP_SELECT, STATE_CANCELING),
        (OP_CREATE, STATE_ABORTING),
        (OP_DELETE, STATE_FENCING),
        (OP_DELETE, STATE_DRAINING),
    ),
)
def test_database_forbids_candidate_commit_in_every_other_state(
    db,
    operation: str,
    state: str,
) -> None:
    apex = _add_apex(db, current=1)
    with pytest.raises(
        IntegrityError,
        match="ck_llm_jobs_candidate_commit_shape",
    ):
        _persist_job(
            db,
            apex.id,
            operation=operation,
            state=state,
            candidate_commit_oid=COMMIT_A,
        )
    db.rollback()


def test_database_allows_a_candidate_base_while_generating(db) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=OP_REUSE,
        state=STATE_GENERATING,
        candidate_commit_oid=COMMIT_A,
    )

    assert WorkflowStore(db).get_job(job_id).candidate_commit_oid == COMMIT_A


@pytest.mark.parametrize(
    ("owner", "expiry", "message"),
    (
        (None, NOW + timedelta(minutes=5), "unclaimed job must not have claim expiry"),
        ("worker", None, "claimed job requires a normalized owner and expiry"),
        (
            "   ",
            NOW + timedelta(minutes=5),
            "claimed job requires a normalized owner and expiry",
        ),
    ),
)
def test_store_requires_claim_owner_and_expiry_as_a_valid_pair(
    db,
    owner: str | None,
    expiry: datetime | None,
    message: str,
) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=OP_SELECT,
        state=STATE_GENERATING,
        claim_owner=owner,
        claim_expires_at=expiry,
    )

    with pytest.raises(WorkflowInvariantError, match=message):
        WorkflowStore(db).get_job(job_id)


def test_public_workflow_creation_uses_the_two_canonical_epoch_zero_shapes(db) -> None:
    select_apex = _add_apex(db, hostname="select.example")
    repair_apex = _add_apex(db, current=1, hostname="repair.example")
    store = WorkflowStore(db)

    selected = store.begin_apex_workflow(select_apex.id)
    repairing = store.begin_repair(repair_apex.id, 1)

    assert {
        (
            job.operation,
            job.state,
            job.apex_domain_id,
            job.target_package_id,
            job.claim_owner,
            job.claim_epoch,
            job.claim_expires_at,
        )
        for job in (selected, repairing)
    } == {
        (OP_SELECT, STATE_GENERATING, select_apex.id, None, None, 0, None),
        (OP_REPAIR, STATE_GENERATING, repair_apex.id, 1, None, 0, None),
    }


@pytest.mark.parametrize("operation", (OP_SELECT, OP_REPAIR))
def test_epoch_zero_select_and_repair_generation_must_be_unclaimed(
    db,
    operation: str,
) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=operation,
        state=STATE_GENERATING,
        claim_owner="worker",
        claim_epoch=0,
        claim_expires_at=NOW + timedelta(minutes=5),
    )

    with pytest.raises(
        WorkflowInvariantError,
        match="claim epoch zero is reserved for a new unclaimed workflow",
    ):
        WorkflowStore(db).get_job(job_id)


@pytest.mark.parametrize(
    ("operation", "state"),
    (
        (OP_CREATE, STATE_GENERATING),
        (OP_REUSE, STATE_GENERATING),
        (OP_CHANGE, STATE_GENERATING),
        (OP_CREATE, STATE_VALIDATING),
        (OP_CREATE, STATE_AWAITING_REVIEW),
        (OP_CREATE, STATE_PUBLISHING),
        (OP_CREATE, STATE_ACTIVATED),
        (OP_REUSE, STATE_ACTIVATION_FAILED),
        (OP_SELECT, STATE_CANCELING),
        (OP_CREATE, STATE_ABORTING),
        (OP_CREATE, STATE_REJECTING),
        (OP_DELETE, STATE_FENCING),
        (OP_DELETE, STATE_DRAINING),
    ),
)
def test_store_reserves_epoch_zero_for_new_select_or_repair_generation(
    db,
    operation: str,
    state: str,
) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=operation,
        state=state,
        claim_epoch=0,
    )

    with pytest.raises(
        WorkflowInvariantError,
        match="claim epoch zero is reserved for a new unclaimed workflow",
    ):
        WorkflowStore(db).get_job(job_id)


@pytest.mark.parametrize(
    ("operation", "state"),
    (
        (OP_REUSE, STATE_ACTIVATION_FAILED),
        (OP_DELETE, STATE_FENCING),
        (OP_DELETE, STATE_DRAINING),
    ),
)
def test_store_rejects_claimed_activation_failed_and_delete_jobs(
    db,
    operation: str,
    state: str,
) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=operation,
        state=state,
        claim_owner="worker",
        claim_expires_at=NOW + timedelta(minutes=5),
    )

    with pytest.raises(
        WorkflowInvariantError,
        match="activation-failed and delete jobs must be unclaimed",
    ):
        WorkflowStore(db).get_job(job_id)


@pytest.mark.parametrize(
    ("operation", "state"),
    (
        (OP_REUSE, STATE_ACTIVATION_FAILED),
        (OP_DELETE, STATE_FENCING),
        (OP_DELETE, STATE_DRAINING),
    ),
)
def test_take_claim_rejects_nonclaimable_states_without_mutation(
    db,
    operation: str,
    state: str,
) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(db, apex.id, operation=operation, state=state)
    before = _raw_job_values(db, job_id)

    with pytest.raises(
        WorkflowInvariantError,
        match="activation-failed and delete states cannot be claimed",
    ):
        WorkflowStore(db).take_claim(
            job_id,
            owner="worker",
            now=NOW,
            expires_at=NOW + timedelta(minutes=5),
            states=(state,),
        )

    assert _raw_job_values(db, job_id) == before

    with pytest.raises(WorkflowConflict, match="job claim was lost"):
        WorkflowStore(db).take_claim(
            job_id,
            owner="worker",
            now=NOW,
            expires_at=NOW + timedelta(minutes=5),
            states=(STATE_GENERATING,),
        )

    assert _raw_job_values(db, job_id) == before


@pytest.mark.parametrize(
    ("mutation", "owner", "expiry"),
    (
        ("take", "stale-worker", None),
        ("take", None, NOW + timedelta(minutes=5)),
        ("renew", "stale-worker", None),
        ("release", "stale-worker", None),
    ),
)
def test_claim_mutations_cannot_normalize_a_malformed_owner_expiry_pair(
    db,
    mutation: str,
    owner: str | None,
    expiry: datetime | None,
) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=OP_SELECT,
        state=STATE_GENERATING,
        claim_owner=owner,
        claim_expires_at=expiry,
    )
    before = _raw_job_values(db, job_id)
    store = WorkflowStore(db)
    token = ClaimToken(job_id=job_id, owner="stale-worker", epoch=1)

    with pytest.raises(WorkflowInvariantError):
        if mutation == "take":
            store.take_claim(
                job_id,
                owner="new-worker",
                now=NOW,
                expires_at=NOW + timedelta(minutes=10),
                states=(STATE_GENERATING,),
            )
        elif mutation == "renew":
            store.renew_claim(
                token,
                expires_at=NOW + timedelta(minutes=10),
            )
        else:
            store.release_claim(token)

    assert _raw_job_values(db, job_id) == before


def test_validation_fence_binds_commit_to_current_claim_and_target(db) -> None:
    apex = _add_apex(db)
    store = WorkflowStore(db)
    opened = store.begin_apex_workflow(apex.id)
    db.commit()
    lease = _claim(store, opened.job_id)
    store.create_target(lease.token)
    store.mark_validating(lease.token, COMMIT_A)

    with pytest.raises(WorkflowConflict, match="commit changed"):
        store.assert_validation_fence(
            lease.token,
            expected_commit_oid=COMMIT_B,
        )

    fenced = store.assert_validation_fence(
        lease.token,
        expected_commit_oid=COMMIT_A,
    )
    assert fenced.candidate_commit_oid == COMMIT_A


def test_package_coordination_carries_only_the_db_current_commit(db) -> None:
    db.add_all(
        (
            SiteAiPackage(
                id=11,
                is_active=True,
                current_commit_oid="active-current",
            ),
            SiteAiPackage(
                id=12,
                is_active=False,
                current_commit_oid="updating-current",
            ),
            SiteAiPackage(
                id=13,
                is_active=False,
                current_commit_oid=None,
            ),
        )
    )
    db.commit()
    store = WorkflowStore(db)

    coordination = {
        item.package_id: item for item in store.list_package_coordination()
    }

    assert 0 not in coordination
    assert db.get(SiteAiPackage, 0).current_commit_oid is None
    assert coordination[11].status == PACKAGE_ACTIVE
    assert coordination[11].current_commit_oid == "active-current"
    assert coordination[12].status == PACKAGE_UPDATING
    assert coordination[12].current_commit_oid == "updating-current"
    assert coordination[13].status == PACKAGE_UPDATING
    assert coordination[13].current_commit_oid is None
    assert store.lock_package_coordination(11) == coordination[11]
    assert store.lock_package_coordination(12) == coordination[12]
    assert store.lock_package_coordination(13) == coordination[13]
