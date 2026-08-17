from __future__ import annotations

from datetime import UTC, datetime, timedelta
import os

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from webarchiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from webarchiver.site_ai.candidate_store import (
    CandidateScope,
    CandidateStore,
    CandidateStoreError,
)
from webarchiver.site_ai.review_workflow import ReviewWorkflow
from webarchiver.site_ai.workflow_state import (
    ACTION_ACCEPT,
    ACTION_MODIFY,
    ACTION_REJECT,
    ClaimToken,
    OP_CHANGE,
    OP_CREATE,
    OP_DELETE,
    OP_REPAIR,
    OP_REUSE,
    OP_SELECT,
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
    WorkflowNotFound,
    allowed_review_actions,
)
from webarchiver.site_ai.workflow_store import WorkflowStore

DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
NOW = datetime(2026, 8, 4, tzinfo=UTC)


@pytest.fixture
def db(postgres_session: Session):
    postgres_session.add(SiteAiPackage(id=0, is_active=True))
    postgres_session.flush()
    postgres_session.commit()
    yield postgres_session


def _add_apex(db, *, current: int = 0, hostname: str = "example.com") -> ApexDomain:
    if current and db.get(SiteAiPackage, current) is None:
        db.add(SiteAiPackage(id=current, is_active=True))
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


def _create_review_job(db, *, digest: str = DIGEST_A):
    apex = _add_apex(db)
    store = WorkflowStore(db)
    opened = store.begin_apex_workflow(apex.id)
    db.commit()
    lease = _claim(store, opened.job_id)
    selected = store.create_target(lease.token)
    assert selected.operation == OP_CREATE
    store.mark_validating(lease.token, digest)
    reviewed = store.mark_awaiting_review(lease.token, digest)
    db.commit()
    return store, apex.id, reviewed


def _existing_review_job(
    db,
    *,
    current: int = 1,
    target: int | None = None,
    runtime_changed: bool = False,
    digest: str = DIGEST_A,
):
    apex = _add_apex(db, current=current)
    if target is None:
        target = current
    if db.get(SiteAiPackage, target) is None:
        db.add(SiteAiPackage(id=target, is_active=True))
        db.commit()
    store = WorkflowStore(db)
    opened = store.begin_apex_workflow(apex.id)
    db.commit()
    lease = _claim(store, opened.job_id)
    selected = store.select_existing_target(lease.token, target)
    expected_operation = OP_CHANGE if target == current else OP_REUSE
    assert selected.operation == expected_operation
    if runtime_changed:
        store.fence_runtime_change(lease.token)
    store.mark_validating(lease.token, digest)
    reviewed = store.mark_awaiting_review(lease.token, digest)
    db.commit()
    return store, apex.id, reviewed


def _repair_review_job(db, *, package_id: int = 1, digest: str = DIGEST_A):
    apex = _add_apex(db, current=package_id)
    store = WorkflowStore(db)
    opened = store.begin_repair(apex.id, package_id)
    db.commit()
    lease = _claim(store, opened.job_id)
    store.mark_validating(lease.token, digest)
    reviewed = store.mark_awaiting_review(lease.token, digest)
    db.commit()
    return store, apex.id, reviewed


def _claim_state(store: WorkflowStore, job_id: int, state: str, owner: str):
    return store.take_claim(
        job_id,
        owner=owner,
        now=NOW,
        expires_at=NOW + timedelta(minutes=5),
        states=(state,),
    )


_DIGEST_STATES = frozenset(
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
        "candidate_digest": DIGEST_A if state in _DIGEST_STATES else None,
        "claim_owner": None,
        "claim_epoch": 1,
        "claim_expires_at": None,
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
        row.candidate_digest,
        row.claim_owner,
        row.claim_epoch,
        row.claim_expires_at,
        row.created_at,
        row.updated_at,
    )


def test_modify_is_digest_cas_and_latest_instruction_replaces_old(db) -> None:
    store, apex_id, reviewed = _create_review_job(db)
    review = ReviewWorkflow(store)

    changed = review.modify(
        reviewed.job_id,
        expected_digest=DIGEST_A,
        expected_review_epoch=reviewed.claim_epoch,
        instruction="  First revision  ",
    )
    db.commit()

    assert changed.after.state == STATE_GENERATING
    assert changed.after.candidate_digest is None
    assert changed.after.review_instruction == "First revision"
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id == reviewed.target_package_id
    assert apex.site_ai_package_waiting is True
    with pytest.raises(WorkflowConflict):
        review.reject(
            reviewed.job_id,
            expected_digest=DIGEST_A,
            expected_review_epoch=reviewed.claim_epoch,
        )

    lease = _claim(store, reviewed.job_id, owner="worker-2")
    store.mark_validating(lease.token, DIGEST_B)
    second_review = store.mark_awaiting_review(lease.token, DIGEST_B)
    review.modify(
        reviewed.job_id,
        expected_digest=DIGEST_B,
        expected_review_epoch=second_review.claim_epoch,
        instruction="Second revision",
    )
    db.commit()
    assert store.get_job(reviewed.job_id).review_instruction == "Second revision"


def test_accept_wins_review_cas_without_switching_current_binding(db) -> None:
    store, apex_id, reviewed = _create_review_job(db)
    review = ReviewWorkflow(store)

    accepted = review.accept(
        reviewed.job_id,
        expected_digest=DIGEST_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    db.commit()

    assert accepted.after.state == STATE_PUBLISHING
    package = db.get(SiteAiPackage, reviewed.target_package_id)
    assert package.is_active is False
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id == reviewed.target_package_id
    assert apex.site_ai_package_waiting is True
    with pytest.raises(WorkflowConflict):
        review.reject(
            reviewed.job_id,
            expected_digest=DIGEST_A,
            expected_review_epoch=reviewed.claim_epoch,
        )


def test_create_rejection_hard_deletes_job_and_package_without_reusing_id(db) -> None:
    store, apex_id, reviewed = _create_review_job(db)
    rejected_id = reviewed.target_package_id
    review = ReviewWorkflow(store)

    rejected = review.reject(
        reviewed.job_id,
        expected_digest=DIGEST_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    assert rejected.after.state == STATE_REJECTING
    assert db.get(SiteAiPackage, rejected_id) is not None
    db.commit()

    cleanup = _claim_state(store, reviewed.job_id, STATE_REJECTING, "cleaner")
    store.settle_rejection(cleanup.token)
    db.commit()

    with pytest.raises(WorkflowNotFound):
        store.get_job(reviewed.job_id)
    assert db.get(SiteAiPackage, rejected_id) is None
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False

    opened = store.begin_apex_workflow(apex_id)
    db.commit()
    next_claim = _claim(store, opened.job_id, owner="worker-next")
    next_job = store.create_target(next_claim.token)
    assert next_job.target_package_id > rejected_id


@pytest.mark.parametrize(
    ("target", "runtime_changed", "operation"),
    ((1, True, OP_CHANGE), (2, False, OP_REUSE)),
)
def test_existing_package_rejection_restores_active_in_place(
    db,
    target: int,
    runtime_changed: bool,
    operation: str,
) -> None:
    store, apex_id, reviewed = _existing_review_job(
        db,
        current=1,
        target=target,
        runtime_changed=runtime_changed,
    )
    assert reviewed.operation == operation
    ReviewWorkflow(store).reject(
        reviewed.job_id,
        expected_digest=DIGEST_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    db.commit()
    cleanup = _claim_state(store, reviewed.job_id, STATE_REJECTING, "cleaner")
    store.settle_rejection(cleanup.token)
    db.commit()

    assert db.get(SiteAiPackage, target).is_active is True
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 1
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False

    assert db.get(LlmJob, reviewed.job_id) is None


def test_repair_rejection_keeps_known_broken_package_updating(db) -> None:
    store, apex_id, reviewed = _repair_review_job(db)
    assert reviewed.operation == OP_REPAIR
    assert db.get(SiteAiPackage, 1).is_active is False

    ReviewWorkflow(store).reject(
        reviewed.job_id,
        expected_digest=DIGEST_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    db.commit()
    cleanup = _claim_state(store, reviewed.job_id, STATE_REJECTING, "cleaner")
    store.settle_rejection(cleanup.token)
    db.commit()

    assert db.get(SiteAiPackage, 1).is_active is False
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 1
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False

    retried = store.begin_repair(apex_id, 1)
    assert retried.operation == OP_REPAIR
    assert retried.target_package_id == 1


def test_advanced_existing_ref_rejection_enters_modify_only_recovery(db) -> None:
    store, apex_id, reviewed = _existing_review_job(
        db,
        current=1,
        runtime_changed=True,
    )
    review = ReviewWorkflow(store)

    before = store.get_job(reviewed.job_id)
    rejecting = review.reject(
        reviewed.job_id,
        expected_digest=DIGEST_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    cleanup = _claim_state(store, reviewed.job_id, STATE_REJECTING, "cleaner")
    after = store.settle_rejection_after_accepted_advance(cleanup.token)
    db.commit()

    assert before.state == STATE_AWAITING_REVIEW
    assert rejecting.after.state == STATE_REJECTING
    assert after.state == STATE_ACTIVATION_FAILED
    assert after.candidate_digest is None
    assert after.allowed_review_actions == frozenset({ACTION_MODIFY})
    assert db.get(SiteAiPackage, 1).is_active is False
    apex = db.get(ApexDomain, apex_id)
    assert apex.pending_site_ai_package_id == 1
    assert apex.site_ai_package_waiting is True
    with pytest.raises(WorkflowConflict):
        review.accept(
            reviewed.job_id,
            expected_digest=DIGEST_A,
            expected_review_epoch=reviewed.claim_epoch,
        )
    with pytest.raises(WorkflowConflict):
        review.reject(
            reviewed.job_id,
            expected_digest=DIGEST_A,
            expected_review_epoch=reviewed.claim_epoch,
        )

    modified = review.modify(
        reviewed.job_id,
        expected_digest=None,
        expected_review_epoch=after.claim_epoch,
        instruction="derive a corrected child commit",
    )
    assert modified.after.state == STATE_GENERATING
    assert modified.after.review_instruction == "derive a corrected child commit"


def test_activation_is_only_binding_switch_and_settled_job_is_deleted(db) -> None:
    store, apex_id, reviewed = _existing_review_job(db, current=1, target=2)
    review = ReviewWorkflow(store)
    review.accept(
        reviewed.job_id,
        expected_digest=DIGEST_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    db.commit()
    publishing = _claim_state(store, reviewed.job_id, STATE_PUBLISHING, "publisher")

    activated = store.activate(
        publishing.token,
        expected_digest=DIGEST_A,
        expected_current_package_id=1,
    )
    db.commit()

    assert activated.state == STATE_ACTIVATED
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 2
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False
    assert db.get(SiteAiPackage, 2).is_active is True

    store.finish_activation(publishing.token)
    db.commit()
    assert db.get(LlmJob, reviewed.job_id) is None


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


def test_candidate_snapshot_survives_claim_turnover_and_detects_tampering(
    tmp_path,
) -> None:
    store = CandidateStore(tmp_path / "candidates")
    first_scope = CandidateScope(job_id=7, claim_epoch=1)
    work = store.create_workspace(first_scope, package_id=1)
    (work / "router.py").write_text(
        "def run(ctx, request):\n    return None\n", encoding="utf-8"
    )
    (work / "lifecycle.py").write_text(
        "LIMITS = {'validation': {}, 'runtime': {}}\n"
        "def prepare(ctx):\n    pass\n"
        "def trial(ctx):\n    pass\n",
        encoding="utf-8",
    )

    first = store.freeze(first_scope)
    assert first.creator_epoch == 1
    assert store.verify(first) == first
    assert "/claims/1/work" in store.workspace_path(first_scope).as_posix()
    assert f"/snapshots/{first.digest}/tree" in store.snapshot_path(first).as_posix()

    second_scope = CandidateScope(job_id=7, claim_epoch=2)
    second_work = store.checkout(first, second_scope, package_id=1)
    (second_work / "router.py").write_text(
        "def run(ctx, request):\n    return {'changed': True}\n",
        encoding="utf-8",
    )
    second = store.freeze(second_scope)
    assert second.digest != first.digest
    assert store.tree(first).get("router.py").data.endswith(b"return None\n")
    assert store.discard_workspace(first_scope, expected_package_id=1) is True
    assert store.workspace_path(second_scope).exists()

    sealed_file = store.snapshot_path(first) / "router.py"
    os.chmod(sealed_file, 0o600)
    sealed_file.write_text("tampered\n", encoding="utf-8")
    with pytest.raises(CandidateStoreError, match="sealed candidate bytes changed"):
        store.verify(first)


def test_candidate_store_rejects_symlinks(tmp_path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "router.py").write_text("def run(ctx, request): pass\n", encoding="utf-8")
    (source / "escape.py").symlink_to(tmp_path / "outside.py")
    store = CandidateStore(tmp_path / "candidates")

    with pytest.raises(CandidateStoreError, match="source tree is invalid"):
        store.create_workspace(
            CandidateScope(job_id=1, claim_epoch=1),
            package_id=1,
            source=source,
        )


def test_review_instruction_is_bounded_before_state_changes(db) -> None:
    store, _apex_id, reviewed = _create_review_job(db)
    review = ReviewWorkflow(store, max_instruction_bytes=8)

    with pytest.raises(Exception, match="exceeds"):
        review.modify(
            reviewed.job_id,
            expected_digest=DIGEST_A,
            expected_review_epoch=reviewed.claim_epoch,
            instruction="nine-byte!",
        )
    assert store.get_job(reviewed.job_id).state == STATE_AWAITING_REVIEW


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
    db.add(SiteAiPackage(id=-1, is_active=True))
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
@pytest.mark.parametrize("digest", (None, "A" * 64, "a" * 63, "g" * 64))
def test_store_requires_lowercase_sha256_in_every_digest_state(
    db,
    state: str,
    digest: str | None,
) -> None:
    apex = _add_apex(db, current=1)
    job_id = _persist_job(
        db,
        apex.id,
        operation=OP_CREATE,
        state=state,
        candidate_digest=digest,
    )

    with pytest.raises(
        WorkflowInvariantError,
        match="candidate digest must be lowercase SHA-256",
    ):
        WorkflowStore(db).get_job(job_id)


@pytest.mark.parametrize(
    ("operation", "state"),
    (
        (OP_CREATE, STATE_GENERATING),
        (OP_REUSE, STATE_ACTIVATION_FAILED),
        (OP_SELECT, STATE_CANCELING),
        (OP_CREATE, STATE_ABORTING),
        (OP_DELETE, STATE_FENCING),
        (OP_DELETE, STATE_DRAINING),
    ),
)
def test_store_forbids_digest_in_every_other_state(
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
        candidate_digest=DIGEST_A,
    )

    with pytest.raises(
        WorkflowInvariantError,
        match=rf"state {state!r} must not retain a candidate digest",
    ):
        WorkflowStore(db).get_job(job_id)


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


def test_review_actions_are_whitelisted_by_operation() -> None:
    digest = "a" * 64
    expected = frozenset({ACTION_ACCEPT, ACTION_MODIFY, ACTION_REJECT})

    for operation in (OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR):
        assert (
            allowed_review_actions(
                operation,
                STATE_AWAITING_REVIEW,
                digest,
            )
            == expected
        )
    for operation in (OP_SELECT, OP_DELETE, "corrupt"):
        assert not allowed_review_actions(
            operation,
            STATE_AWAITING_REVIEW,
            digest,
        )
    assert allowed_review_actions(
        OP_REPAIR,
        STATE_ACTIVATION_FAILED,
        None,
    ) == frozenset({ACTION_MODIFY})
    assert not allowed_review_actions(
        OP_CREATE,
        STATE_ACTIVATION_FAILED,
        None,
    )


def test_validation_fence_binds_digest_to_current_claim_and_target(db) -> None:
    apex = _add_apex(db)
    store = WorkflowStore(db)
    opened = store.begin_apex_workflow(apex.id)
    db.commit()
    lease = _claim(store, opened.job_id)
    store.create_target(lease.token)
    store.mark_validating(lease.token, DIGEST_A)

    with pytest.raises(WorkflowConflict, match="digest changed"):
        store.assert_validation_fence(
            lease.token,
            expected_digest=DIGEST_B,
        )

    fenced = store.assert_validation_fence(
        lease.token,
        expected_digest=DIGEST_A,
    )
    assert fenced.candidate_digest == DIGEST_A
