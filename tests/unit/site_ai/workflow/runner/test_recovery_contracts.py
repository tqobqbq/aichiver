from __future__ import annotations

from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    ValidationOperation,
)
from aichiver.site_ai.workflow.runner.recovery import (
    ActivationFacts,
    ActivationReadback,
    ActivationRecoveryAction,
    ValidationReadback,
    ValidationRecoveryAction,
    classify_activation_recovery,
    classify_validation_recovery,
)


def test_activation_recovery_uses_ref_pointer_and_workflow_matrix() -> None:
    predecessor = "a" * 40
    target = "b" * 40
    operation = ActivationPrepareOperation(
        "job",
        9,
        "worker-1",
        3,
        0,
        target,
        "c" * 64,
        predecessor,
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
                target,
                target,
                ActivationFacts.ACTIVATED,
                backend_terminated=True,
            ),
        )
        is ActivationRecoveryAction.COMMITTED_CLEANUP
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
                target,
                predecessor,
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=False,
            ),
        )
        is ActivationRecoveryAction.ROLL_FORWARD_POINTER
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
                predecessor,
                predecessor,
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=False,
            ),
        )
        is ActivationRecoveryAction.WAIT_FOR_BACKEND
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
                predecessor,
                predecessor,
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=True,
            ),
        )
        is ActivationRecoveryAction.RETRY_FROZEN_PREPARE
    )


def test_noop_activation_uses_workflow_facts_not_storage_identity() -> None:
    target = "d" * 40
    operation = ActivationPrepareOperation(
        "job",
        9,
        "worker-1",
        3,
        0,
        target,
        "e" * 64,
        target,
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
                target,
                target,
                ActivationFacts.ACTIVATED,
                backend_terminated=True,
            ),
        )
        is ActivationRecoveryAction.COMMITTED_CLEANUP
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
                target,
                target,
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=True,
            ),
        )
        is ActivationRecoveryAction.RETRY_FROZEN_PREPARE
    )


def test_validation_restarts_at_prepare_only_after_backend_termination() -> None:
    operation = ValidationOperation("job", 3, "f" * 64)
    assert (
        classify_validation_recovery(
            operation,
            ValidationReadback("job", 3, "f" * 64, False),
        )
        is ValidationRecoveryAction.WAIT_FOR_BACKEND
    )
    assert (
        classify_validation_recovery(
            operation,
            ValidationReadback("job", 3, "f" * 64, True),
        )
        is ValidationRecoveryAction.RETRY_FROM_PREPARE
    )
    assert (
        classify_validation_recovery(
            operation,
            ValidationReadback("job", 4, "f" * 64, True),
        )
        is ValidationRecoveryAction.INVALIDATED
    )
    assert (
        classify_validation_recovery(
            operation,
            ValidationReadback(
                "job",
                3,
                "f" * 64,
                True,
                validation_committed=True,
            ),
        )
        is ValidationRecoveryAction.VALIDATED
    )
    assert (
        classify_validation_recovery(
            operation,
            ValidationReadback(
                "job",
                3,
                "f" * 64,
                False,
                validation_committed=True,
            ),
        )
        is ValidationRecoveryAction.WAIT_FOR_BACKEND
    )
    assert (
        classify_validation_recovery(
            operation,
            ValidationReadback(
                "job",
                3,
                "f" * 64,
                True,
                identity_consistent=False,
            ),
        )
        is ValidationRecoveryAction.INVALIDATED
    )
