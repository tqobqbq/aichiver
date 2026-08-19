from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from itertools import product
from types import SimpleNamespace

import pytest

from aichiver.site_ai.source.contracts import CandidateContractError
from aichiver.site_ai.workflow.state import (
    JOB_STATES,
    OPERATIONS,
    JobSnapshot,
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
    WorkflowInvariantError,
    job_snapshot,
    require_job_snapshot,
)

DIGEST = "a" * 64
EXPIRY = datetime(2030, 1, 1, tzinfo=UTC)

VALID_OPERATION_STATES = {
    OP_SELECT: (STATE_GENERATING, STATE_CANCELING),
    OP_CREATE: (
        STATE_GENERATING,
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_ABORTING,
        STATE_REJECTING,
    ),
    OP_REUSE: (
        STATE_GENERATING,
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_ACTIVATION_FAILED,
        STATE_ABORTING,
        STATE_REJECTING,
    ),
    OP_CHANGE: (
        STATE_GENERATING,
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_ACTIVATION_FAILED,
        STATE_ABORTING,
        STATE_REJECTING,
    ),
    OP_REPAIR: (
        STATE_GENERATING,
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_ACTIVATION_FAILED,
        STATE_ABORTING,
        STATE_REJECTING,
    ),
    OP_DELETE: (STATE_FENCING, STATE_DRAINING),
}
VALID_PAIRS = tuple(
    (operation, state)
    for operation, states in VALID_OPERATION_STATES.items()
    for state in states
)
MISMATCHED_PAIRS = tuple(
    sorted(set(product(OPERATIONS, JOB_STATES)).difference(VALID_PAIRS))
)
DIGEST_STATES = frozenset(
    {
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_REJECTING,
    }
)


def _snapshot(operation: str, state: str) -> JobSnapshot:
    return JobSnapshot(
        job_id=1,
        apex_domain_id=None if operation == OP_DELETE else 2,
        target_package_id=None if operation == OP_SELECT else 3,
        operation=operation,
        state=state,
        review_instruction="{}" if operation == OP_DELETE else None,
        candidate_digest=DIGEST if state in DIGEST_STATES else None,
        claim_owner=None,
        claim_epoch=1,
        claim_expires_at=None,
        activation_expected_current_package_id=(
            (3 if operation in {OP_CHANGE, OP_REPAIR} else 0)
            if state in {STATE_PUBLISHING, STATE_ACTIVATED}
            else None
        ),
    )


def _as_row(snapshot: JobSnapshot) -> SimpleNamespace:
    return SimpleNamespace(
        id=snapshot.job_id,
        apex_domain_id=snapshot.apex_domain_id,
        target_package_id=snapshot.target_package_id,
        operation=snapshot.operation,
        state=snapshot.state,
        review_instruction=snapshot.review_instruction,
        candidate_digest=snapshot.candidate_digest,
        claim_owner=snapshot.claim_owner,
        claim_epoch=snapshot.claim_epoch,
        claim_expires_at=snapshot.claim_expires_at,
        activation_expected_current_package_id=(
            snapshot.activation_expected_current_package_id
        ),
    )


@pytest.fixture(params=("require_job_snapshot", "job_snapshot"))
def boundary(request: pytest.FixtureRequest) -> Callable[[JobSnapshot], JobSnapshot]:
    if request.param == "require_job_snapshot":
        return require_job_snapshot
    return lambda snapshot: job_snapshot(_as_row(snapshot))


@pytest.mark.parametrize(("operation", "state"), VALID_PAIRS)
def test_every_legal_operation_state_shape_is_accepted(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
    state: str,
) -> None:
    snapshot = _snapshot(operation, state)

    assert boundary(snapshot) == snapshot


@pytest.mark.parametrize("state", (STATE_PUBLISHING, STATE_ACTIVATED))
def test_activation_states_require_the_frozen_apex_baseline(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    state: str,
) -> None:
    with pytest.raises(WorkflowInvariantError, match="frozen activation baseline"):
        boundary(
            replace(
                _snapshot(OP_CHANGE, state),
                activation_expected_current_package_id=None,
            )
        )


@pytest.mark.parametrize("state", (STATE_PUBLISHING, STATE_ACTIVATED))
@pytest.mark.parametrize(
    ("operation", "mismatched_baseline"),
    (
        (OP_CREATE, 3),
        (OP_REUSE, 3),
        (OP_CHANGE, 0),
        (OP_REPAIR, 0),
    ),
)
def test_activation_baseline_must_match_the_operation(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
    mismatched_baseline: int,
    state: str,
) -> None:
    with pytest.raises(
        WorkflowInvariantError,
        match="frozen activation baseline does not match the operation",
    ):
        boundary(
            replace(
                _snapshot(operation, state),
                activation_expected_current_package_id=mismatched_baseline,
            )
        )


def test_pre_activation_states_reject_an_activation_baseline(
    boundary: Callable[[JobSnapshot], JobSnapshot],
) -> None:
    with pytest.raises(WorkflowInvariantError, match="only publishing and activated"):
        boundary(
            replace(
                _snapshot(OP_CHANGE, STATE_AWAITING_REVIEW),
                activation_expected_current_package_id=0,
            )
        )


@pytest.mark.parametrize(("operation", "state"), MISMATCHED_PAIRS)
def test_every_mismatched_operation_state_is_rejected(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
    state: str,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(_snapshot(operation, state))


@pytest.mark.parametrize(
    ("field", "value"),
    (("operation", "unknown"), ("state", "unknown")),
)
def test_unknown_vocabulary_is_rejected(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    field: str,
    value: str,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(replace(_snapshot(OP_SELECT, STATE_GENERATING), **{field: value}))


@pytest.mark.parametrize("operation", (OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR))
@pytest.mark.parametrize("missing_field", ("apex_domain_id", "target_package_id"))
def test_package_workflow_requires_apex_and_target(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
    missing_field: str,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(operation, STATE_GENERATING),
                **{missing_field: None},
            )
        )


@pytest.mark.parametrize(
    "changes",
    ({"apex_domain_id": None}, {"target_package_id": 3}),
)
def test_select_requires_only_an_apex(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    changes: dict[str, int | None],
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(replace(_snapshot(OP_SELECT, STATE_GENERATING), **changes))


def test_delete_requires_a_target(
    boundary: Callable[[JobSnapshot], JobSnapshot],
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(OP_DELETE, STATE_FENCING),
                target_package_id=None,
            )
        )


@pytest.mark.parametrize("apex_domain_id", (None, 2))
def test_fencing_delete_may_temporarily_retain_an_apex(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    apex_domain_id: int | None,
) -> None:
    snapshot = replace(
        _snapshot(OP_DELETE, STATE_FENCING),
        apex_domain_id=apex_domain_id,
    )

    assert boundary(snapshot) == snapshot


def test_draining_delete_must_be_package_scoped(
    boundary: Callable[[JobSnapshot], JobSnapshot],
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(OP_DELETE, STATE_DRAINING),
                apex_domain_id=2,
            )
        )


@pytest.mark.parametrize(
    ("operation", "state"),
    tuple(pair for pair in VALID_PAIRS if pair[1] in DIGEST_STATES),
)
def test_digest_states_require_a_digest(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
    state: str,
) -> None:
    with pytest.raises(CandidateContractError):
        boundary(replace(_snapshot(operation, state), candidate_digest=None))


@pytest.mark.parametrize(
    ("operation", "state"),
    tuple(pair for pair in VALID_PAIRS if pair[1] not in DIGEST_STATES),
)
def test_other_states_forbid_a_digest(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
    state: str,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(replace(_snapshot(operation, state), candidate_digest=DIGEST))


@pytest.mark.parametrize("digest", ("", "A" * 64, "a" * 63, 7))
def test_required_digest_must_be_lowercase_sha256(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    digest: object,
) -> None:
    with pytest.raises(CandidateContractError):
        boundary(
            replace(
                _snapshot(OP_CREATE, STATE_VALIDATING),
                candidate_digest=digest,  # type: ignore[arg-type]
            )
        )


@pytest.mark.parametrize("operation", (OP_SELECT, OP_REPAIR))
def test_epoch_zero_is_valid_for_new_unclaimed_generating_workflow(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
) -> None:
    snapshot = replace(
        _snapshot(operation, STATE_GENERATING),
        claim_epoch=0,
    )

    assert boundary(snapshot) == snapshot


@pytest.mark.parametrize(
    ("operation", "state"),
    tuple(
        pair
        for pair in VALID_PAIRS
        if pair not in {(OP_SELECT, STATE_GENERATING), (OP_REPAIR, STATE_GENERATING)}
    ),
)
def test_epoch_zero_is_rejected_for_every_other_workflow_shape(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
    state: str,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(replace(_snapshot(operation, state), claim_epoch=0))


@pytest.mark.parametrize("operation", (OP_SELECT, OP_REPAIR))
def test_epoch_zero_workflow_cannot_already_be_claimed(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(operation, STATE_GENERATING),
                claim_owner="worker",
                claim_epoch=0,
                claim_expires_at=EXPIRY,
            )
        )


@pytest.mark.parametrize("operation", (OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR))
def test_awaiting_review_may_be_claimed_during_revalidation(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
) -> None:
    snapshot = replace(
        _snapshot(operation, STATE_AWAITING_REVIEW),
        claim_owner="worker",
        claim_expires_at=EXPIRY,
    )

    assert boundary(snapshot) == snapshot


@pytest.mark.parametrize(
    ("owner", "expiry"),
    (
        (None, EXPIRY),
        ("worker", None),
        ("", EXPIRY),
        ("  ", EXPIRY),
        (7, EXPIRY),
        ("worker", "later"),
    ),
)
def test_claim_owner_and_expiry_must_be_a_well_typed_pair(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    owner: object,
    expiry: object,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(OP_CREATE, STATE_GENERATING),
                claim_owner=owner,  # type: ignore[arg-type]
                claim_expires_at=expiry,  # type: ignore[arg-type]
            )
        )


@pytest.mark.parametrize(
    ("operation", "state"),
    (
        (OP_REUSE, STATE_ACTIVATION_FAILED),
        (OP_CHANGE, STATE_ACTIVATION_FAILED),
        (OP_REPAIR, STATE_ACTIVATION_FAILED),
        (OP_DELETE, STATE_FENCING),
        (OP_DELETE, STATE_DRAINING),
    ),
)
def test_activation_failed_and_delete_jobs_cannot_be_claimed(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    operation: str,
    state: str,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(operation, state),
                claim_owner="worker",
                claim_expires_at=EXPIRY,
            )
        )


@pytest.mark.parametrize("claim_epoch", (-1, True, 1.5, "1"))
def test_claim_epoch_must_be_a_nonnegative_integer(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    claim_epoch: object,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(OP_CREATE, STATE_GENERATING),
                claim_epoch=claim_epoch,  # type: ignore[arg-type]
            )
        )


@pytest.mark.parametrize("value", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_job_id_accepts_full_database_integer_range(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    value: int,
) -> None:
    snapshot = replace(_snapshot(OP_CREATE, STATE_GENERATING), job_id=value)

    assert boundary(snapshot).job_id == value


@pytest.mark.parametrize("value", (-(1 << 31), -1, 1, (1 << 31) - 1))
def test_target_package_id_accepts_full_nonzero_database_integer_range(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    value: int,
) -> None:
    snapshot = replace(
        _snapshot(OP_CREATE, STATE_GENERATING),
        target_package_id=value,
    )

    assert boundary(snapshot).target_package_id == value


@pytest.mark.parametrize("field", ("job_id", "target_package_id"))
@pytest.mark.parametrize("value", (True, "1", 1.0, -(1 << 31) - 1, 1 << 31))
def test_persisted_ids_reject_non_database_integers(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    field: str,
    value: object,
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(OP_CREATE, STATE_GENERATING),
                **{field: value},
            )
        )


def test_target_package_id_rejects_reserved_default(
    boundary: Callable[[JobSnapshot], JobSnapshot],
) -> None:
    with pytest.raises(WorkflowInvariantError, match="target package id"):
        boundary(
            replace(
                _snapshot(OP_CREATE, STATE_GENERATING),
                target_package_id=0,
            )
        )


@pytest.mark.parametrize("value", (-(1 << 31), -1, 0, (1 << 31) - 1))
def test_apex_id_accepts_full_database_integer_range(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    value: int,
) -> None:
    snapshot = replace(
        _snapshot(OP_CREATE, STATE_GENERATING),
        apex_domain_id=value,
    )

    assert boundary(snapshot) == snapshot


@pytest.mark.parametrize("value", (True, "1", 1.0, -(1 << 31) - 1, 1 << 31))
def test_apex_id_rejects_non_database_integers(
    boundary: Callable[[JobSnapshot], JobSnapshot],
    value: object,
) -> None:
    with pytest.raises(WorkflowInvariantError, match="apex domain id"):
        boundary(
            replace(
                _snapshot(OP_CREATE, STATE_GENERATING),
                apex_domain_id=value,  # type: ignore[arg-type]
            )
        )


def test_review_instruction_must_be_text_or_null(
    boundary: Callable[[JobSnapshot], JobSnapshot],
) -> None:
    with pytest.raises(WorkflowInvariantError):
        boundary(
            replace(
                _snapshot(OP_CREATE, STATE_GENERATING),
                review_instruction=7,  # type: ignore[arg-type]
            )
        )
