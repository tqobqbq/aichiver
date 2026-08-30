"""DB-only recovery classification for validation and activation."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    ValidationOperation,
)


class ActivationFacts(str, Enum):
    PRE_ACTIVATION = "pre_activation"
    ACTIVATED = "activated"
    OTHER = "other"


@dataclass(frozen=True, slots=True)
class ActivationReadback:
    facts: ActivationFacts
    backend_terminated: bool
    identity_consistent: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.facts, ActivationFacts):
            raise TypeError("facts must be ActivationFacts")
        if type(self.backend_terminated) is not bool:
            raise TypeError("backend_terminated must be a boolean")
        if type(self.identity_consistent) is not bool:
            raise TypeError("identity_consistent must be a boolean")


class ActivationRecoveryAction(str, Enum):
    COMMITTED_CLEANUP = "committed_cleanup"
    RETRY_FROZEN_PREPARE = "retry_frozen_prepare"
    WAIT_FOR_BACKEND = "wait_for_backend"
    BLOCKED = "blocked"
    INDETERMINATE = "indeterminate"


def classify_activation_recovery(
    operation: ActivationPrepareOperation,
    readback: ActivationReadback | None,
) -> ActivationRecoveryAction:
    if type(operation) is not ActivationPrepareOperation:
        raise TypeError("operation must be ActivationPrepareOperation")
    if readback is None:
        return ActivationRecoveryAction.BLOCKED
    if type(readback) is not ActivationReadback:
        raise TypeError("readback must be ActivationReadback or None")
    if not readback.identity_consistent:
        return ActivationRecoveryAction.INDETERMINATE
    if readback.facts is ActivationFacts.ACTIVATED:
        return ActivationRecoveryAction.COMMITTED_CLEANUP
    if readback.facts is not ActivationFacts.PRE_ACTIVATION:
        return ActivationRecoveryAction.INDETERMINATE
    if readback.backend_terminated:
        return ActivationRecoveryAction.RETRY_FROZEN_PREPARE
    return ActivationRecoveryAction.WAIT_FOR_BACKEND


class ValidationRecoveryAction(str, Enum):
    VALIDATED = "validated"
    RETRY_FROM_PREPARE = "retry_from_prepare"
    INVALIDATED = "invalidated"
    WAIT_FOR_BACKEND = "wait_for_backend"
    BLOCKED = "blocked"


@dataclass(frozen=True, slots=True)
class ValidationReadback:
    job_id: str
    candidate_id: int
    candidate_commit_oid: str
    backend_terminated: bool
    validation_committed: bool = False
    identity_consistent: bool = True

    def __post_init__(self) -> None:
        if type(self.job_id) is not str or not self.job_id:
            raise TypeError("job_id must be non-empty text")
        if type(self.candidate_id) is not int:
            raise TypeError("candidate_id must be an integer")
        if type(self.candidate_commit_oid) is not str or not self.candidate_commit_oid:
            raise TypeError("candidate_commit_oid must be non-empty text")
        for name in (
            "backend_terminated",
            "validation_committed",
            "identity_consistent",
        ):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a boolean")


def classify_validation_recovery(
    operation: ValidationOperation,
    readback: ValidationReadback | None,
) -> ValidationRecoveryAction:
    if type(operation) is not ValidationOperation:
        raise TypeError("operation must be ValidationOperation")
    if readback is None:
        return ValidationRecoveryAction.BLOCKED
    if type(readback) is not ValidationReadback:
        raise TypeError("readback must be ValidationReadback or None")
    if not readback.identity_consistent or (
        readback.job_id != operation.job_id
        or readback.candidate_id != operation.candidate_id
        or readback.candidate_commit_oid != operation.candidate_commit_oid
    ):
        return ValidationRecoveryAction.INVALIDATED
    if not readback.backend_terminated:
        return ValidationRecoveryAction.WAIT_FOR_BACKEND
    if readback.validation_committed:
        return ValidationRecoveryAction.VALIDATED
    return ValidationRecoveryAction.RETRY_FROM_PREPARE


__all__ = [
    "ActivationFacts",
    "ActivationReadback",
    "ActivationRecoveryAction",
    "ValidationReadback",
    "ValidationRecoveryAction",
    "classify_activation_recovery",
    "classify_validation_recovery",
]
