"""Pure Site-AI workflow vocabulary and invariants.

Wire values remain strings while PostgreSQL stores the stable small-integer
codes declared by :class:`LlmOperation` and :class:`LlmState`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Final

from aichiver.db.enums import LlmOperation, LlmState
from aichiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)
from aichiver.site_ai.console.contracts import (
    MAX_REVIEW_INSTRUCTION_BYTES as _MAX_REVIEW_INSTRUCTION_BYTES,
)
from aichiver.site_ai.runtime.protocol.activation import (
    REVIEWABLE_OPERATIONS as _REVIEWABLE_OPERATIONS,
    activation_baseline_matches_operation as _activation_baseline_matches_operation,
)

PACKAGE_UPDATING: Final = "updating"
PACKAGE_ACTIVE: Final = "active"
PACKAGE_STATES: Final = frozenset({PACKAGE_UPDATING, PACKAGE_ACTIVE})

OP_SELECT: Final = LlmOperation.SELECT
OP_CREATE: Final = LlmOperation.CREATE
OP_REUSE: Final = LlmOperation.REUSE
OP_CHANGE: Final = LlmOperation.CHANGE
OP_REPAIR: Final = LlmOperation.REPAIR
OP_DELETE: Final = LlmOperation.DELETE
OPERATIONS: Final = frozenset(
    {OP_SELECT, OP_CREATE, OP_REUSE, OP_CHANGE, OP_REPAIR, OP_DELETE}
)
EXISTING_CHANGE_OPERATIONS: Final = frozenset({OP_REUSE, OP_CHANGE})

STATE_GENERATING: Final = LlmState.GENERATING
STATE_VALIDATING: Final = LlmState.VALIDATING
STATE_AWAITING_REVIEW: Final = LlmState.AWAITING_REVIEW
STATE_PUBLISHING: Final = LlmState.PUBLISHING
STATE_ACTIVATED: Final = LlmState.ACTIVATED
STATE_ACTIVATION_FAILED: Final = LlmState.ACTIVATION_FAILED
STATE_CANCELING: Final = LlmState.CANCELING
STATE_ABORTING: Final = LlmState.ABORTING
STATE_REJECTING: Final = LlmState.REJECTING
STATE_FENCING: Final = LlmState.FENCING
STATE_DRAINING: Final = LlmState.DRAINING
JOB_STATES: Final = frozenset(
    {
        STATE_GENERATING,
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_ACTIVATION_FAILED,
        STATE_CANCELING,
        STATE_ABORTING,
        STATE_REJECTING,
        STATE_FENCING,
        STATE_DRAINING,
    }
)
CLAIMABLE_JOB_STATES: Final = frozenset(
    {
        STATE_GENERATING,
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_CANCELING,
        STATE_ABORTING,
        STATE_REJECTING,
    }
)

_OPERATION_STATES: Final = {
    OP_SELECT: frozenset({STATE_GENERATING, STATE_CANCELING}),
    OP_CREATE: frozenset(
        {
            STATE_GENERATING,
            STATE_VALIDATING,
            STATE_AWAITING_REVIEW,
            STATE_PUBLISHING,
            STATE_ACTIVATED,
            STATE_ABORTING,
            STATE_REJECTING,
        }
    ),
    OP_REUSE: frozenset(
        {
            STATE_GENERATING,
            STATE_VALIDATING,
            STATE_AWAITING_REVIEW,
            STATE_PUBLISHING,
            STATE_ACTIVATED,
            STATE_ACTIVATION_FAILED,
            STATE_ABORTING,
            STATE_REJECTING,
        }
    ),
    OP_CHANGE: frozenset(
        {
            STATE_GENERATING,
            STATE_VALIDATING,
            STATE_AWAITING_REVIEW,
            STATE_PUBLISHING,
            STATE_ACTIVATED,
            STATE_ACTIVATION_FAILED,
            STATE_ABORTING,
            STATE_REJECTING,
        }
    ),
    OP_REPAIR: frozenset(
        {
            STATE_GENERATING,
            STATE_VALIDATING,
            STATE_AWAITING_REVIEW,
            STATE_PUBLISHING,
            STATE_ACTIVATED,
            STATE_ACTIVATION_FAILED,
            STATE_ABORTING,
            STATE_REJECTING,
        }
    ),
    OP_DELETE: frozenset({STATE_FENCING, STATE_DRAINING}),
}

ACTION_MODIFY: Final = "modify"
ACTION_REJECT: Final = "reject"
ACTION_ACCEPT: Final = "accept"
REVIEW_ACTIONS: Final = frozenset({ACTION_MODIFY, ACTION_REJECT, ACTION_ACCEPT})

_CANDIDATE_STATES: Final = frozenset(
    {
        STATE_VALIDATING,
        STATE_AWAITING_REVIEW,
        STATE_PUBLISHING,
        STATE_ACTIVATED,
        STATE_REJECTING,
    }
)


class WorkflowError(RuntimeError):
    """Base class for an invalid or unsuccessful workflow operation."""


class WorkflowNotFound(WorkflowError):
    """The requested coordination row does not exist."""


class WorkflowConflict(WorkflowError):
    """A compare-and-swap lost to another actor or stale input."""


class WorkflowInvariantError(WorkflowError):
    """Persisted or requested state violates the workflow contract."""


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    """Immutable boundary value; ORM instances never escape the store."""

    job_id: int
    apex_domain_id: int | None
    target_package_id: int | None
    operation: LlmOperation
    state: LlmState
    review_instruction: str | None
    candidate_commit_oid: str | None
    claim_owner: str | None
    claim_epoch: int
    claim_expires_at: datetime | None
    activation_expected_current_package_id: int | None = None
    activation_expected_current_commit_oid: str | None = None

    @property
    def allowed_review_actions(self) -> frozenset[str]:
        return allowed_review_actions(
            self.operation,
            self.state,
            self.candidate_commit_oid,
        )


@dataclass(frozen=True, slots=True)
class ClaimToken:
    job_id: int
    owner: str
    epoch: int

    def __post_init__(self) -> None:
        _signed_int32(self.job_id, label="claim job id")
        _positive_int(self.epoch, label="claim epoch")
        if (
            not isinstance(self.owner, str)
            or self.owner != self.owner.strip()
            or not self.owner
            or len(self.owner) > 120
        ):
            raise WorkflowInvariantError("claim owner is not normalized")


@dataclass(frozen=True, slots=True)
class ClaimLease:
    """A newly acquired fence and the epoch containing its source candidate."""

    token: ClaimToken
    previous_epoch: int
    job: JobSnapshot
    resumed: bool = False


def job_snapshot(row: object) -> JobSnapshot:
    """Copy the common duck-typed ORM surface into an immutable value."""

    operation, state = require_operation_state(
        getattr(row, "operation"),
        getattr(row, "state"),
    )
    snapshot = JobSnapshot(
        job_id=_signed_int32(getattr(row, "id"), label="job id"),
        apex_domain_id=_optional_signed_int32(
            getattr(row, "apex_domain_id"),
            label="apex domain id",
        ),
        target_package_id=_optional_nonzero_signed_int32(
            getattr(row, "target_package_id"),
            label="target package id",
        ),
        operation=operation,
        state=state,
        review_instruction=getattr(row, "review_instruction"),
        candidate_commit_oid=getattr(row, "candidate_commit_oid"),
        claim_owner=getattr(row, "claim_owner"),
        claim_epoch=_nonnegative_int(
            getattr(row, "claim_epoch"),
            label="claim epoch",
        ),
        claim_expires_at=getattr(row, "claim_expires_at"),
        activation_expected_current_package_id=getattr(
            row,
            "activation_expected_current_package_id",
            None,
        ),
        activation_expected_current_commit_oid=getattr(
            row,
            "activation_expected_current_commit_oid",
            None,
        ),
    )
    return require_job_snapshot(snapshot)


def require_job_snapshot(snapshot: JobSnapshot) -> JobSnapshot:
    """Validate the complete persisted identity and lifecycle shape."""

    _signed_int32(snapshot.job_id, label="job id")
    if snapshot.apex_domain_id is not None:
        _signed_int32(snapshot.apex_domain_id, label="apex domain id")
    if snapshot.target_package_id is not None:
        _nonzero_signed_int32(
            snapshot.target_package_id,
            label="target package id",
        )
    _nonnegative_int(snapshot.claim_epoch, label="claim epoch")
    operation, state = require_operation_state(snapshot.operation, snapshot.state)
    if snapshot.operation is not operation or snapshot.state is not state:
        snapshot = replace(snapshot, operation=operation, state=state)
    if snapshot.operation == OP_SELECT:
        if snapshot.apex_domain_id is None or snapshot.target_package_id is not None:
            raise WorkflowInvariantError(
                "select workflow requires an apex and no target package"
            )
    elif snapshot.operation in _REVIEWABLE_OPERATIONS:
        if snapshot.apex_domain_id is None or snapshot.target_package_id is None:
            raise WorkflowInvariantError(
                "package workflow requires an apex and target package"
            )
    elif snapshot.operation == OP_DELETE:
        if snapshot.target_package_id is None:
            raise WorkflowInvariantError("delete workflow requires a target package")
        if snapshot.state == STATE_DRAINING and snapshot.apex_domain_id is not None:
            raise WorkflowInvariantError(
                "draining delete workflow must be package-scoped"
            )

    candidate_commit_oid = snapshot.candidate_commit_oid
    if snapshot.state in _CANDIDATE_STATES:
        require_commit_oid(candidate_commit_oid, label="candidate commit OID")
    elif snapshot.state == STATE_GENERATING:
        if candidate_commit_oid is not None:
            require_commit_oid(
                candidate_commit_oid,
                label="candidate base commit OID",
            )
    elif candidate_commit_oid is not None:
        raise WorkflowInvariantError(
            f"state {snapshot.state!r} must not retain a candidate commit"
        )

    activation_current_package_id = (
        snapshot.activation_expected_current_package_id
    )
    activation_current_commit_oid = (
        snapshot.activation_expected_current_commit_oid
    )
    if snapshot.state in {STATE_PUBLISHING, STATE_ACTIVATED}:
        if activation_current_package_id is None:
            raise WorkflowInvariantError(
                "publishing and activated jobs require a frozen activation baseline"
            )
        _signed_int32(
            activation_current_package_id,
            label="activation expected current package id",
        )
        assert snapshot.target_package_id is not None
        if not _activation_baseline_matches_operation(
            snapshot.operation,
            snapshot.target_package_id,
            activation_current_package_id,
        ):
            raise WorkflowInvariantError(
                "frozen activation baseline does not match the operation"
            )
        if snapshot.operation == OP_CREATE:
            if activation_current_commit_oid is not None:
                raise WorkflowInvariantError(
                    "create activation must have no target commit predecessor"
                )
        else:
            require_commit_oid(
                activation_current_commit_oid,
                label="activation expected current commit OID",
            )
    elif (
        activation_current_package_id is not None
        or activation_current_commit_oid is not None
    ):
        raise WorkflowInvariantError(
            "only publishing and activated jobs may retain an activation baseline"
        )

    instruction = snapshot.review_instruction
    if snapshot.operation == OP_DELETE and instruction is None:
        raise WorkflowInvariantError("delete workflow requires durable intent")
    if instruction is not None:
        if not isinstance(instruction, str):
            raise WorkflowInvariantError("review instruction must be text or null")
        if normalize_review_instruction(instruction) != instruction:
            raise WorkflowInvariantError("review instruction is not normalized")
    owner = snapshot.claim_owner
    expiry = snapshot.claim_expires_at
    if expiry is not None and not isinstance(expiry, datetime):
        raise WorkflowInvariantError("claim expiry must be a datetime or null")
    if owner is None:
        if expiry is not None:
            raise WorkflowInvariantError("unclaimed job must not have claim expiry")
    elif (
        not isinstance(owner, str)
        or owner != owner.strip()
        or not owner
        or len(owner) > 120
        or expiry is None
    ):
        raise WorkflowInvariantError(
            "claimed job requires a normalized owner and expiry"
        )
    if snapshot.claim_epoch == 0 and not (
        snapshot.state == STATE_GENERATING
        and snapshot.operation in {OP_SELECT, OP_REPAIR}
        and owner is None
    ):
        raise WorkflowInvariantError(
            "claim epoch zero is reserved for a new unclaimed workflow"
        )
    if (
        snapshot.state == STATE_ACTIVATION_FAILED or snapshot.operation == OP_DELETE
    ) and owner is not None:
        raise WorkflowInvariantError(
            "activation-failed and delete jobs must be unclaimed"
        )
    return snapshot


def allowed_review_actions(
    operation: str | LlmOperation,
    state: str | LlmState,
    candidate_commit_oid: str | None,
) -> frozenset[str]:
    """Return server-authoritative human actions for the current state."""

    if (
        operation in _REVIEWABLE_OPERATIONS
        and state == STATE_AWAITING_REVIEW
        and candidate_commit_oid is not None
    ):
        return REVIEW_ACTIONS
    if (
        operation in {*EXISTING_CHANGE_OPERATIONS, OP_REPAIR}
        and state == STATE_ACTIVATION_FAILED
        and candidate_commit_oid is None
    ):
        return frozenset({ACTION_MODIFY})
    return frozenset()


def normalize_review_instruction(
    instruction: str,
    *,
    max_bytes: int = _MAX_REVIEW_INSTRUCTION_BYTES,
) -> str:
    if not isinstance(instruction, str):
        raise WorkflowInvariantError("review instruction must be text")
    value = instruction.strip()
    if not value:
        raise WorkflowInvariantError("review instruction is required")
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if len(value.encode("utf-8")) > max_bytes:
        raise WorkflowInvariantError(
            f"review instruction exceeds the {max_bytes}-byte limit"
        )
    return value


def require_review_epoch(epoch: int) -> int:
    if isinstance(epoch, bool) or not isinstance(epoch, int) or epoch <= 0:
        raise WorkflowInvariantError("review epoch must be a positive integer")
    return epoch


def require_package_id(package_id: int, *, allow_default: bool = False) -> int:
    if allow_default:
        return _signed_int32(package_id, label="package id")
    try:
        return validate_nonzero_signed_int32(package_id, label="package id")
    except ValueError as exc:
        if package_id == 0 and not isinstance(package_id, bool):
            raise WorkflowInvariantError(
                "package 0 is outside the Site-AI workflow"
            ) from exc
        raise WorkflowInvariantError(str(exc)) from exc


def require_job_state(state: object) -> LlmState:
    try:
        return state if isinstance(state, LlmState) else LlmState(state)
    except (TypeError, ValueError) as exc:
        raise WorkflowInvariantError(f"unknown job state: {state!r}") from exc


def require_operation(operation: object) -> LlmOperation:
    try:
        return (
            operation
            if isinstance(operation, LlmOperation)
            else LlmOperation(operation)
        )
    except (TypeError, ValueError) as exc:
        raise WorkflowInvariantError(
            f"unknown workflow operation: {operation!r}"
        ) from exc


def require_operation_state(
    operation: object,
    state: object,
) -> tuple[LlmOperation, LlmState]:
    operation = require_operation(operation)
    state = require_job_state(state)
    if state not in _OPERATION_STATES[operation]:
        raise WorkflowInvariantError(
            f"state {state!r} is invalid for operation {operation!r}"
        )
    return operation, state


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WorkflowInvariantError(f"{label} must be a positive integer")
    return value


def _signed_int32(value: object, *, label: str) -> int:
    try:
        return validate_signed_int32(value, label=label)
    except ValueError as exc:
        raise WorkflowInvariantError(str(exc)) from exc


def _nonzero_signed_int32(value: object, *, label: str) -> int:
    try:
        return validate_nonzero_signed_int32(value, label=label)
    except ValueError as exc:
        raise WorkflowInvariantError(str(exc)) from exc


def _optional_signed_int32(value: object, *, label: str) -> int | None:
    return None if value is None else _signed_int32(value, label=label)


def _optional_nonzero_signed_int32(
    value: object,
    *,
    label: str,
) -> int | None:
    return None if value is None else _nonzero_signed_int32(value, label=label)


def _nonnegative_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise WorkflowInvariantError(f"{label} must be a non-negative integer")
    return value


def require_commit_oid(value: object, *, label: str = "commit OID") -> str:
    """Validate only the persisted opaque-string shape.

    Git object-format validation belongs exclusively to the package repository.
    """

    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or len(value) > 64
    ):
        raise WorkflowInvariantError(f"{label} must be non-empty opaque text")
    return value


__all__ = [
    "ACTION_ACCEPT",
    "ACTION_MODIFY",
    "ACTION_REJECT",
    "ClaimLease",
    "ClaimToken",
    "CLAIMABLE_JOB_STATES",
    "EXISTING_CHANGE_OPERATIONS",
    "JOB_STATES",
    "JobSnapshot",
    "LlmOperation",
    "LlmState",
    "OPERATIONS",
    "OP_CHANGE",
    "OP_CREATE",
    "OP_DELETE",
    "OP_REPAIR",
    "OP_REUSE",
    "OP_SELECT",
    "PACKAGE_ACTIVE",
    "PACKAGE_STATES",
    "PACKAGE_UPDATING",
    "REVIEW_ACTIONS",
    "STATE_ABORTING",
    "STATE_ACTIVATED",
    "STATE_ACTIVATION_FAILED",
    "STATE_AWAITING_REVIEW",
    "STATE_CANCELING",
    "STATE_DRAINING",
    "STATE_FENCING",
    "STATE_GENERATING",
    "STATE_PUBLISHING",
    "STATE_REJECTING",
    "STATE_VALIDATING",
    "WorkflowConflict",
    "WorkflowError",
    "WorkflowInvariantError",
    "WorkflowNotFound",
    "allowed_review_actions",
    "job_snapshot",
    "normalize_review_instruction",
    "require_job_state",
    "require_job_snapshot",
    "require_commit_oid",
    "require_operation",
    "require_operation_state",
    "require_package_id",
    "require_review_epoch",
]
