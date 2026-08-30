from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.site_ai.workflow.review import ReviewWorkflow
from aichiver.site_ai.workflow.state import (
    OP_CHANGE,
    OP_CREATE,
    OP_REPAIR,
    OP_REUSE,
    PACKAGE_ACTIVE,
    PACKAGE_UPDATING,
    STATE_ACTIVATED,
    STATE_AWAITING_REVIEW,
    STATE_GENERATING,
    STATE_PUBLISHING,
    STATE_REJECTING,
    WorkflowConflict,
    WorkflowInvariantError,
    WorkflowNotFound,
)
from aichiver.site_ai.workflow.store.store import WorkflowStore

COMMIT_A = "a" * 64
COMMIT_B = "b" * 64
COMMIT_C = "c" * 64
NOW = datetime(2026, 8, 4, tzinfo=UTC)


def _current_commit(package_id: int) -> str:
    return f"package-{package_id}-current"


def _add_apex(db, *, current: int = 0, hostname: str = "example.com") -> ApexDomain:
    if current and db.get(SiteAiPackage, current) is None:
        db.add(
            SiteAiPackage(
                id=current,
                is_active=True,
                current_commit_oid=_current_commit(current),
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


def _create_review_job(db, *, commit_oid: str = COMMIT_A):
    apex = _add_apex(db)
    store = WorkflowStore(db)
    opened = store.begin_apex_workflow(apex.id)
    db.commit()
    lease = _claim(store, opened.job_id)
    selected = store.create_target(lease.token)
    assert selected.operation == OP_CREATE
    store.mark_validating(lease.token, commit_oid)
    reviewed = store.mark_awaiting_review(lease.token, commit_oid)
    db.commit()
    return store, apex.id, reviewed


def _existing_review_job(
    db,
    *,
    current: int = 1,
    target: int | None = None,
    runtime_changed: bool = False,
    commit_oid: str = COMMIT_A,
):
    apex = _add_apex(db, current=current)
    if target is None:
        target = current
    if db.get(SiteAiPackage, target) is None:
        db.add(
            SiteAiPackage(
                id=target,
                is_active=True,
                current_commit_oid=_current_commit(target),
            )
        )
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
    store.mark_validating(lease.token, commit_oid)
    reviewed = store.mark_awaiting_review(lease.token, commit_oid)
    db.commit()
    return store, apex.id, reviewed


def _repair_review_job(
    db,
    *,
    package_id: int = 1,
    commit_oid: str = COMMIT_A,
):
    apex = _add_apex(db, current=package_id)
    store = WorkflowStore(db)
    opened = store.begin_repair(apex.id, package_id)
    db.commit()
    lease = _claim(store, opened.job_id)
    store.mark_validating(lease.token, commit_oid)
    reviewed = store.mark_awaiting_review(lease.token, commit_oid)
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


def test_modify_is_commit_cas_and_latest_instruction_replaces_old(db) -> None:
    store, apex_id, reviewed = _create_review_job(db)
    review = ReviewWorkflow(store)

    changed = review.modify(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
        instruction="  First revision  ",
    )
    db.commit()

    assert changed.after.state == STATE_GENERATING
    assert changed.after.candidate_commit_oid == COMMIT_A
    assert changed.after.review_instruction == "First revision"
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id == reviewed.target_package_id
    assert apex.site_ai_package_waiting is True
    with pytest.raises(WorkflowConflict):
        review.reject(
            reviewed.job_id,
            expected_commit_oid=COMMIT_A,
            expected_review_epoch=reviewed.claim_epoch,
        )

    lease = _claim(store, reviewed.job_id, owner="worker-2")
    store.mark_validating(lease.token, COMMIT_B)
    second_review = store.mark_awaiting_review(lease.token, COMMIT_B)
    review.modify(
        reviewed.job_id,
        expected_commit_oid=COMMIT_B,
        expected_review_epoch=second_review.claim_epoch,
        instruction="Second revision",
    )
    db.commit()
    assert store.get_job(reviewed.job_id).review_instruction == "Second revision"


def test_review_instruction_is_bounded_before_state_changes(db) -> None:
    store, _apex_id, reviewed = _create_review_job(db)
    review = ReviewWorkflow(store, max_instruction_bytes=8)

    with pytest.raises(Exception, match="exceeds"):
        review.modify(
            reviewed.job_id,
            expected_commit_oid=COMMIT_A,
            expected_review_epoch=reviewed.claim_epoch,
            instruction="nine-byte!",
        )
    assert store.get_job(reviewed.job_id).state == STATE_AWAITING_REVIEW


def test_review_fence_locks_the_exact_commit_and_epoch(db) -> None:
    store, _apex_id, reviewed = _create_review_job(db)

    fenced = store.assert_review_fence(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    assert fenced == reviewed
    with pytest.raises(WorkflowConflict, match="review identity is stale"):
        store.assert_review_fence(
            reviewed.job_id,
            expected_commit_oid=COMMIT_B,
            expected_review_epoch=reviewed.claim_epoch,
        )
    with pytest.raises(WorkflowConflict, match="review identity is stale"):
        store.assert_review_fence(
            reviewed.job_id,
            expected_commit_oid=COMMIT_A,
            expected_review_epoch=reviewed.claim_epoch + 1,
        )


def test_accept_wins_review_cas_without_switching_current_binding(db) -> None:
    store, apex_id, reviewed = _create_review_job(db)
    review = ReviewWorkflow(store)

    accepted = review.accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    db.commit()

    assert accepted.after.state == STATE_PUBLISHING
    assert accepted.after.activation_expected_current_package_id == 0
    assert accepted.after.activation_expected_current_commit_oid is None
    package = db.get(SiteAiPackage, reviewed.target_package_id)
    assert package.is_active is False
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 0
    assert apex.pending_site_ai_package_id == reviewed.target_package_id
    assert apex.site_ai_package_waiting is True
    with pytest.raises(WorkflowConflict):
        review.reject(
            reviewed.job_id,
            expected_commit_oid=COMMIT_A,
            expected_review_epoch=reviewed.claim_epoch,
        )


@pytest.mark.parametrize(
    ("workflow_kind", "expected_operation", "expected_target"),
    (
        ("reuse", OP_REUSE, 2),
        ("change", OP_CHANGE, 1),
        ("repair", OP_REPAIR, 1),
    ),
)
def test_accept_freezes_the_existing_binding_for_every_existing_target_operation(
    db,
    workflow_kind: str,
    expected_operation: str,
    expected_target: int,
) -> None:
    if workflow_kind == "repair":
        store, apex_id, reviewed = _repair_review_job(db, package_id=1)
    else:
        store, apex_id, reviewed = _existing_review_job(
            db,
            current=1,
            target=expected_target,
        )

    accepted = ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    db.commit()

    assert accepted.after.operation == expected_operation
    assert accepted.after.state == STATE_PUBLISHING
    assert accepted.after.target_package_id == expected_target
    assert accepted.after.activation_expected_current_package_id == 1
    assert (
        accepted.after.activation_expected_current_commit_oid
        == _current_commit(expected_target)
    )
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 1
    assert apex.pending_site_ai_package_id == expected_target
    assert apex.site_ai_package_waiting is True


def test_publishing_claim_resume_preserves_the_frozen_token_and_baseline(db) -> None:
    store, _apex_id, reviewed = _create_review_job(db)
    accepted = ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    first = _claim_state(store, reviewed.job_id, STATE_PUBLISHING, "publisher-1")
    db.commit()

    assert first.resumed is False
    first_owner = first.job.claim_owner
    first_epoch = first.job.claim_epoch
    first_package_baseline = first.job.activation_expected_current_package_id
    first_commit_baseline = first.job.activation_expected_current_commit_oid

    resumed = store.resume_publishing_claim(
        reviewed.job_id,
        now=NOW + timedelta(minutes=10),
        expires_at=NOW + timedelta(minutes=15),
    )
    db.commit()

    assert resumed is not None
    assert resumed.resumed is True
    assert resumed.token == first.token
    assert resumed.previous_epoch == first.previous_epoch
    assert resumed.job.claim_owner == first_owner == first.token.owner
    assert resumed.job.claim_epoch == first_epoch == first.token.epoch
    assert resumed.job.claim_expires_at == NOW + timedelta(minutes=15)
    assert (
        resumed.job.activation_expected_current_package_id
        == first_package_baseline
        == accepted.after.activation_expected_current_package_id
        == 0
    )
    assert (
        resumed.job.activation_expected_current_commit_oid
        == first_commit_baseline
        == accepted.after.activation_expected_current_commit_oid
        is None
    )


def test_publication_fence_rejects_operation_drift_after_preliminary_read(db) -> None:
    store, _apex_id, reviewed = _create_review_job(db)
    ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    publishing = _claim_state(
        store,
        reviewed.job_id,
        STATE_PUBLISHING,
        "publisher-1",
    )
    db.commit()
    get_job = store.get_job

    def drift_operation(job_id: int):
        preliminary = get_job(job_id)
        row = db.get(LlmJob, job_id)
        assert row is not None
        row.operation = OP_REUSE
        db.flush()
        return preliminary

    store.get_job = drift_operation  # type: ignore[method-assign]

    with pytest.raises((IntegrityError, WorkflowConflict, WorkflowInvariantError)):
        store.assert_publication_fence(
            publishing.token,
            expected_commit_oid=COMMIT_A,
        )


def test_activation_observation_reports_publishing_and_activated_facts(db) -> None:
    store, apex_id, reviewed = _create_review_job(db)
    accepted = ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    publishing = _claim_state(
        store,
        reviewed.job_id,
        STATE_PUBLISHING,
        "publisher-1",
    )
    db.commit()

    observed = store.observe_activation(reviewed.job_id)
    assert observed.job.state == STATE_PUBLISHING
    assert observed.job.activation_expected_current_package_id == 0
    assert observed.apex_current_package_id == 0
    assert observed.apex_pending_package_id == accepted.after.target_package_id
    assert observed.apex_waiting is True
    assert observed.package_status == PACKAGE_UPDATING
    assert observed.package_current_commit_oid is None

    store.settle_activation(
        publishing.token,
        target_commit_oid=COMMIT_A,
        expected_current_package_id=0,
        expected_current_commit_oid=None,
    )
    db.commit()

    observed = store.observe_activation(reviewed.job_id)
    assert observed.job.state == STATE_ACTIVATED
    assert observed.job.activation_expected_current_package_id == 0
    assert observed.apex_current_package_id == accepted.after.target_package_id
    assert observed.apex_pending_package_id is None
    assert observed.apex_waiting is False
    assert observed.package_status == PACKAGE_ACTIVE
    assert observed.package_current_commit_oid == COMMIT_A
    store.finish_activation(publishing.token)
    db.commit()


@pytest.mark.parametrize(
    "drift",
    (
        "journal",
        "journal_and_apex",
        "apex",
        "pending",
        "waiting",
        "package",
        "package_commit",
        "token",
        "candidate_commit",
        "operation",
    ),
)
def test_publication_fence_rejects_every_frozen_fact_drift(db, drift: str) -> None:
    store, apex_id, reviewed = _create_review_job(db)
    ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    publishing = _claim_state(
        store,
        reviewed.job_id,
        STATE_PUBLISHING,
        "publisher-1",
    )
    db.add(
        SiteAiPackage(
            id=17,
            is_active=True,
            current_commit_oid=_current_commit(17),
        )
    )
    db.commit()
    get_job = store.get_job

    def drift_after_preliminary_read(job_id: int):
        preliminary = get_job(job_id)
        job = db.get(LlmJob, job_id)
        apex = db.get(ApexDomain, apex_id)
        package = db.get(SiteAiPackage, reviewed.target_package_id)
        assert job is not None and apex is not None and package is not None
        if drift == "journal":
            job.activation_expected_current_package_id = 17
        elif drift == "journal_and_apex":
            job.activation_expected_current_package_id = 17
            apex.site_ai_package_id = 17
        elif drift == "apex":
            apex.site_ai_package_id = reviewed.target_package_id
        elif drift == "pending":
            apex.pending_site_ai_package_id = None
        elif drift == "waiting":
            apex.site_ai_package_waiting = False
        elif drift == "package":
            package.is_active = True
            package.current_commit_oid = COMMIT_B
        elif drift == "package_commit":
            package.current_commit_oid = COMMIT_B
        elif drift == "token":
            job.claim_owner = "publisher-2"
        elif drift == "candidate_commit":
            job.candidate_commit_oid = COMMIT_B
        elif drift == "operation":
            job.operation = OP_REUSE
        else:  # pragma: no cover - guarded by parametrization
            raise AssertionError(f"unknown drift: {drift}")
        db.flush()
        return preliminary

    store.get_job = drift_after_preliminary_read  # type: ignore[method-assign]

    with pytest.raises((IntegrityError, WorkflowConflict, WorkflowInvariantError)):
        store.assert_publication_fence(
            publishing.token,
            expected_commit_oid=COMMIT_A,
        )
    db.rollback()


def test_publication_revision_clears_the_frozen_activation_baseline(db) -> None:
    store, _apex_id, reviewed = _create_review_job(db)
    ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    publishing = _claim_state(
        store,
        reviewed.job_id,
        STATE_PUBLISHING,
        "publisher-1",
    )

    revised = store.request_publication_revision(publishing.token)
    db.commit()

    assert revised.state == STATE_GENERATING
    assert revised.activation_expected_current_package_id is None
    assert revised.activation_expected_current_commit_oid is None


def test_create_rejection_hard_deletes_job_and_package_without_reusing_id(db) -> None:
    store, apex_id, reviewed = _create_review_job(db)
    rejected_id = reviewed.target_package_id
    review = ReviewWorkflow(store)

    rejected = review.reject(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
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
        expected_commit_oid=COMMIT_A,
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
        expected_commit_oid=COMMIT_A,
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


def test_repair_requires_a_durable_current_commit(db) -> None:
    package = SiteAiPackage(id=1, is_active=False, current_commit_oid=None)
    db.add(package)
    db.flush()
    apex = ApexDomain(
        apex_hostname="missing-repair-current.example",
        site_ai_package_id=1,
        pending_site_ai_package_id=None,
        site_ai_package_waiting=False,
    )
    db.add(apex)
    db.commit()

    with pytest.raises(
        WorkflowInvariantError,
        match="repair target has no current commit",
    ):
        WorkflowStore(db).begin_repair(apex.id, package.id)


def test_rejection_never_reactivates_a_package_without_a_current_commit(db) -> None:
    store, _apex_id, reviewed = _existing_review_job(
        db,
        current=1,
        runtime_changed=True,
    )
    ReviewWorkflow(store).reject(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    package = db.get(SiteAiPackage, 1)
    assert package is not None and package.is_active is False
    package.current_commit_oid = None
    db.commit()
    cleanup = _claim_state(store, reviewed.job_id, STATE_REJECTING, "cleaner")

    with pytest.raises(
        WorkflowInvariantError,
        match="existing package has no current commit",
    ):
        store.settle_rejection(cleanup.token)


def test_activation_atomically_switches_binding_and_current_commit(db) -> None:
    store, apex_id, reviewed = _existing_review_job(db, current=1, target=2)
    review = ReviewWorkflow(store)
    review.accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    db.commit()
    publishing = _claim_state(store, reviewed.job_id, STATE_PUBLISHING, "publisher")

    activated = store.settle_activation(
        publishing.token,
        target_commit_oid=COMMIT_A,
        expected_current_package_id=1,
        expected_current_commit_oid=_current_commit(2),
    )
    db.commit()

    assert activated.state == STATE_ACTIVATED
    assert activated.activation_expected_current_package_id == 1
    assert (
        activated.activation_expected_current_commit_oid
        == _current_commit(2)
    )
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 2
    assert apex.pending_site_ai_package_id is None
    assert apex.site_ai_package_waiting is False
    assert db.get(SiteAiPackage, 2).is_active is True
    assert db.get(SiteAiPackage, 2).current_commit_oid == COMMIT_A

    store.finish_activation(publishing.token)
    db.commit()
    assert db.get(LlmJob, reviewed.job_id) is None


def test_multi_repair_candidate_chain_keeps_the_package_predecessor_as_a_db_cas(
    db,
) -> None:
    """Candidate ancestry never changes the frozen package-current baseline."""

    apex = _add_apex(db, current=1)
    store = WorkflowStore(db)
    opened = store.begin_repair(apex.id, 1)
    db.commit()
    lease = _claim(store, opened.job_id)

    store.mark_validating(lease.token, COMMIT_A)
    store.replace_validating_candidate(
        lease.token,
        expected_commit_oid=COMMIT_A,
        replacement_commit_oid=COMMIT_B,
    )
    final_candidate = store.replace_validating_candidate(
        lease.token,
        expected_commit_oid=COMMIT_B,
        replacement_commit_oid=COMMIT_C,
    )
    reviewed = store.mark_awaiting_review(lease.token, COMMIT_C)
    assert final_candidate.candidate_commit_oid == reviewed.candidate_commit_oid
    db.commit()

    accepted = ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_C,
        expected_review_epoch=reviewed.claim_epoch,
    )
    predecessor = _current_commit(1)
    assert accepted.after.activation_expected_current_commit_oid == predecessor
    publishing = _claim_state(
        store,
        reviewed.job_id,
        STATE_PUBLISHING,
        "publisher",
    )

    activated = store.settle_activation(
        publishing.token,
        target_commit_oid=COMMIT_C,
        expected_current_package_id=1,
        expected_current_commit_oid=predecessor,
    )
    db.commit()

    assert activated.candidate_commit_oid == COMMIT_C
    assert activated.activation_expected_current_commit_oid == predecessor
    assert db.get(SiteAiPackage, 1).current_commit_oid == COMMIT_C


def test_activation_rejects_a_current_binding_not_owned_by_its_journal(db) -> None:
    store, apex_id, reviewed = _existing_review_job(db, current=1, target=2)
    ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    db.commit()
    publishing = _claim_state(store, reviewed.job_id, STATE_PUBLISHING, "publisher")
    db.get(LlmJob, reviewed.job_id).activation_expected_current_package_id = 0
    db.commit()

    with pytest.raises(WorkflowConflict, match="publishing identity changed"):
        store.settle_activation(
            publishing.token,
            target_commit_oid=COMMIT_A,
            expected_current_package_id=1,
            expected_current_commit_oid=_current_commit(2),
        )

    db.rollback()
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 1
    assert apex.pending_site_ai_package_id == 2
    assert db.get(SiteAiPackage, 2).is_active is False
    assert db.get(LlmJob, reviewed.job_id).state == STATE_PUBLISHING


def test_activation_cas_rejects_target_commit_predecessor_drift(db) -> None:
    store, apex_id, reviewed = _existing_review_job(db, current=1, target=2)
    accepted = ReviewWorkflow(store).accept(
        reviewed.job_id,
        expected_commit_oid=COMMIT_A,
        expected_review_epoch=reviewed.claim_epoch,
    )
    publishing = _claim_state(
        store,
        reviewed.job_id,
        STATE_PUBLISHING,
        "publisher",
    )
    package = db.get(SiteAiPackage, 2)
    assert package is not None
    package.current_commit_oid = COMMIT_B
    db.commit()

    with pytest.raises(WorkflowConflict, match="package current commit changed"):
        store.settle_activation(
            publishing.token,
            target_commit_oid=COMMIT_A,
            expected_current_package_id=1,
            expected_current_commit_oid=(
                accepted.after.activation_expected_current_commit_oid
            ),
        )

    db.rollback()
    apex = db.get(ApexDomain, apex_id)
    assert apex.site_ai_package_id == 1
    assert apex.pending_site_ai_package_id == 2
    assert db.get(SiteAiPackage, 2).current_commit_oid == COMMIT_B
    assert db.get(LlmJob, reviewed.job_id).state == STATE_PUBLISHING
