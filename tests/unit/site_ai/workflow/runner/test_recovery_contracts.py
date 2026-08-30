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


def test_activation_recovery_uses_workflow_facts_and_backend_liveness() -> None:
    target = "b" * 40
    operation = ActivationPrepareOperation(
        job_id="job",
        package_id=9,
        expected_claim_owner="worker-1",
        expected_claim_epoch=3,
        expected_current_package_id=0,
        candidate_commit_oid=target,
        expected_current_commit_oid="c" * 64,
        frontend_registered_name=None,
        frontend_static_root=None,
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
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
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=True,
            ),
        )
        is ActivationRecoveryAction.RETRY_FROZEN_PREPARE
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
                ActivationFacts.OTHER,
                backend_terminated=False,
            ),
        )
        is ActivationRecoveryAction.INDETERMINATE
    )


def test_noop_activation_uses_workflow_facts_not_storage_identity() -> None:
    target = "d" * 40
    operation = ActivationPrepareOperation(
        job_id="job",
        package_id=9,
        expected_claim_owner="worker-1",
        expected_claim_epoch=3,
        expected_current_package_id=0,
        candidate_commit_oid=target,
        expected_current_commit_oid=target,
        frontend_registered_name=None,
        frontend_static_root=None,
    )
    assert (
        classify_activation_recovery(
            operation,
            ActivationReadback(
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
