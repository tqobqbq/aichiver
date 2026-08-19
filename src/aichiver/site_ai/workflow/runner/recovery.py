"""Validation and activation recovery facts owned by the workflow state machine."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re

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
    accepted_commit: str | None
    pointer_commit: str | None
    facts: ActivationFacts
    backend_terminated: bool
    identity_consistent: bool = True
    single_parent_proven: bool = True

    def __post_init__(self) -> None:
        _optional_object_id(self.accepted_commit, "accepted_commit")
        _optional_object_id(self.pointer_commit, "pointer_commit")
        if not isinstance(self.facts, ActivationFacts):
            raise TypeError("facts must be ActivationFacts")
        for name in (
            "backend_terminated",
            "identity_consistent",
            "single_parent_proven",
        ):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a boolean")


class ActivationRecoveryAction(str, Enum):
    COMMITTED_CLEANUP = "committed_cleanup"
    ROLL_FORWARD_POINTER = "roll_forward_pointer"
    RETRY_FROZEN_PREPARE = "retry_frozen_prepare"
    WAIT_FOR_BACKEND = "wait_for_backend"
    BLOCKED = "blocked"
    INDETERMINATE = "indeterminate"


def classify_activation_recovery(
    operation: ActivationPrepareOperation,
    readback: ActivationReadback | None,
) -> ActivationRecoveryAction:
    """Apply the frozen ref/pointer/workflow matrix without guessing current()."""

    if type(operation) is not ActivationPrepareOperation:
        raise TypeError("operation must be ActivationPrepareOperation")
    if readback is None:
        return ActivationRecoveryAction.BLOCKED
    if type(readback) is not ActivationReadback:
        raise TypeError("readback must be ActivationReadback or None")
    if not readback.identity_consistent:
        return ActivationRecoveryAction.INDETERMINATE

    target = operation.expected_commit
    predecessor = operation.expected_pointer_predecessor
    accepted = readback.accepted_commit
    pointer = readback.pointer_commit
    facts = readback.facts

    if accepted == target and pointer == target:
        if facts is ActivationFacts.ACTIVATED:
            return ActivationRecoveryAction.COMMITTED_CLEANUP
        if facts is ActivationFacts.PRE_ACTIVATION:
            return _retry_after_backend(readback)
        return ActivationRecoveryAction.INDETERMINATE

    if target == predecessor:
        return ActivationRecoveryAction.INDETERMINATE

    if (
        accepted == predecessor
        and pointer == predecessor
        and facts is ActivationFacts.PRE_ACTIVATION
    ):
        return _retry_after_backend(readback)

    if (
        accepted == target
        and pointer in {predecessor, None}
        and facts is ActivationFacts.PRE_ACTIVATION
        and readback.single_parent_proven
    ):
        return ActivationRecoveryAction.ROLL_FORWARD_POINTER

    return ActivationRecoveryAction.INDETERMINATE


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
    tree_digest: str
    backend_terminated: bool
    validation_committed: bool = False
    identity_consistent: bool = True

    def __post_init__(self) -> None:
        if type(self.job_id) is not str or not self.job_id:
            raise TypeError("job_id must be non-empty text")
        if type(self.candidate_id) is not int:
            raise TypeError("candidate_id must be an integer")
        if _DIGEST_RE.fullmatch(self.tree_digest) is None:
            raise ValueError("tree_digest must be lowercase SHA-256")
        if type(self.backend_terminated) is not bool:
            raise TypeError("backend_terminated must be a boolean")
        if type(self.validation_committed) is not bool:
            raise TypeError("validation_committed must be a boolean")
        if type(self.identity_consistent) is not bool:
            raise TypeError("identity_consistent must be a boolean")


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
        or readback.tree_digest != operation.tree_digest
    ):
        return ValidationRecoveryAction.INVALIDATED
    if not readback.backend_terminated:
        return ValidationRecoveryAction.WAIT_FOR_BACKEND
    if readback.validation_committed:
        return ValidationRecoveryAction.VALIDATED
    return ValidationRecoveryAction.RETRY_FROM_PREPARE


def _retry_after_backend(readback: ActivationReadback) -> ActivationRecoveryAction:
    if readback.backend_terminated:
        return ActivationRecoveryAction.RETRY_FROZEN_PREPARE
    return ActivationRecoveryAction.WAIT_FOR_BACKEND


_OBJECT_ID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")


def _optional_object_id(value: object, label: str) -> str | None:
    if value is None:
        return None
    if type(value) is not str or _OBJECT_ID_RE.fullmatch(value) is None:
        raise ValueError(f"{label} must be a full lowercase Git object ID")
    return value


__all__ = [
    "ActivationFacts",
    "ActivationReadback",
    "ActivationRecoveryAction",
    "ValidationReadback",
    "ValidationRecoveryAction",
    "classify_activation_recovery",
    "classify_validation_recovery",
]
