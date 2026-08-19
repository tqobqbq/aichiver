from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.db.enums import LlmState
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_envelope,
    encode_operation_result,
)
from aichiver.site_ai.runtime.protocol.operations import ValidationOperation
from aichiver.site_ai.runtime.protocol.results import (
    ActivationPrepareCommitted,
    ValidationRolledBack,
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
from aichiver.site_ai.source.candidates import CandidateSeal
from aichiver.site_ai.workflow.runner.models import (
    ActivationRuntime,
    PublicationOutcomeUnknown,
    PublicationRetry,
    ValidationOutcomeUnknown,
    ValidationRuntime,
)
from aichiver.site_ai.workflow.runner.runner import WorkflowRunner
from aichiver.site_ai.workflow.state import ClaimToken

from tests.unit.site_ai.workflow.runner.support import (
    _Heartbeat,
    _RemoteFailure,
    _SequenceWorker,
    _Worker,
    _activation_job,
    _activation_operation,
    _backend_terminated,
    _package,
    _unexpected_failure_policy,
    _validation_job,
)


def test_validation_recovers_a_result_for_the_wrong_operation_from_prepare(
    tmp_path: Path,
) -> None:
    root, contract = _package(tmp_path)
    runner = object.__new__(WorkflowRunner)
    runner.validation = ValidationRuntime(
        operation_executor=_SequenceWorker(
            encode_operation_result(ActivationPrepareCommitted()),
            encode_operation_result(ValidationRolledBack()),
        ),
        backend_probe=_backend_terminated,
    )
    runner._write = lambda operation: operation(  # type: ignore[method-assign]
        SimpleNamespace(
            assert_validation_fence=(
                lambda *args, **kwargs: _validation_job(digest=contract.digest)
            )
        )
    )
    runner._validation_readback = (  # type: ignore[method-assign]
        lambda expected, operation: ValidationReadback(
            operation.job_id,
            operation.candidate_id,
            operation.tree_digest,
            backend_terminated=True,
        )
    )

    assert not runner._validate_candidate(
        ClaimToken(7, "worker-1", 3),
        contract,
        apex_domain_id=11,
        source=root,
        heartbeat=_Heartbeat(),  # type: ignore[arg-type]
    )
    executor = runner.validation.operation_executor
    assert len(executor.envelopes) == 2  # type: ignore[attr-defined]
    assert (
        executor.envelopes[0]  # type: ignore[attr-defined]
        == executor.envelopes[1]  # type: ignore[attr-defined]
    )


@pytest.mark.parametrize(
    "unknown",
    (
        _RemoteFailure(
            "RollbackOutcomeUnknown",
            "rollback acknowledgment lost",
        ),
        RuntimeError("worker exited without a result"),
        TimeoutError("worker timed out"),
        ValueError("worker returned a partial frame"),
        {"malformed": "result"},
    ),
    ids=(
        "rollback-unknown",
        "crash",
        "timeout",
        "protocol",
        "result-loss",
    ),
)
def test_validation_unknown_retries_the_same_envelope_from_prepare(
    unknown: object,
) -> None:
    operation = ValidationOperation("7", 7, "f" * 64)
    expected = _validation_job()
    worker = _SequenceWorker(
        unknown,
        encode_operation_result(ValidationRolledBack()),
    )
    runner = object.__new__(WorkflowRunner)
    runner.validation = ValidationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
        failure_policy=_unexpected_failure_policy,
    )
    runner._validation_readback = (  # type: ignore[method-assign]
        lambda frozen, request: ValidationReadback(
            request.job_id,
            request.candidate_id,
            request.tree_digest,
            backend_terminated=True,
        )
    )

    assert not runner._dispatch_validation_with_recovery(expected, operation)
    assert len(worker.envelopes) == 2
    assert worker.envelopes[0] == worker.envelopes[1]
    assert decode_operation_envelope(worker.envelopes[0]).request == operation


def test_validation_unknown_waits_for_backend_without_redispatch() -> None:
    operation = ValidationOperation("7", 7, "f" * 64)
    worker = _SequenceWorker(RuntimeError("worker lost"))
    runner = object.__new__(WorkflowRunner)
    runner.validation = ValidationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
    )
    runner._validation_readback = (  # type: ignore[method-assign]
        lambda frozen, request: ValidationReadback(
            request.job_id,
            request.candidate_id,
            request.tree_digest,
            backend_terminated=False,
        )
    )

    with pytest.raises(ValidationOutcomeUnknown, match="backend has not terminated"):
        runner._dispatch_validation_with_recovery(_validation_job(), operation)

    assert len(worker.envelopes) == 1


def test_validation_unknown_fails_closed_when_readback_is_unavailable() -> None:
    operation = ValidationOperation("7", 7, "f" * 64)
    runner = object.__new__(WorkflowRunner)
    runner.validation = ValidationRuntime(
        operation_executor=_Worker(RuntimeError("worker lost")),
        backend_probe=_backend_terminated,
    )

    def unavailable(_expected, _operation):
        raise ConnectionError("database unavailable")

    runner._validation_readback = unavailable  # type: ignore[method-assign]

    with pytest.raises(ValidationOutcomeUnknown, match="cannot be read"):
        runner._dispatch_validation_with_recovery(_validation_job(), operation)


def test_validation_unknown_rejects_changed_candidate_identity() -> None:
    operation = ValidationOperation("7", 7, "f" * 64)
    runner = object.__new__(WorkflowRunner)
    runner.validation = ValidationRuntime(
        operation_executor=_Worker(RuntimeError("worker lost")),
        backend_probe=_backend_terminated,
    )
    runner._validation_readback = (  # type: ignore[method-assign]
        lambda frozen, request: ValidationReadback(
            request.job_id,
            request.candidate_id,
            request.tree_digest,
            backend_terminated=True,
            identity_consistent=False,
        )
    )

    with pytest.raises(ValidationOutcomeUnknown, match="identity changed"):
        runner._dispatch_validation_with_recovery(_validation_job(), operation)


def test_validation_readback_joins_workflow_and_sealed_candidate_identity() -> None:
    operation = ValidationOperation("7", 7, "f" * 64)
    expected = _validation_job()
    observed = {"value": expected}
    events: list[str] = []
    runner = object.__new__(WorkflowRunner)
    runner._validation_backend_terminated = (  # type: ignore[method-assign]
        lambda _operation: events.append("backend") or True
    )
    runner._read = lambda callback: events.append("db") or callback(  # type: ignore[method-assign]
        SimpleNamespace(get_job=lambda job_id: observed["value"]),
    )
    runner.candidates = SimpleNamespace(
        find=lambda job_id, digest: CandidateSeal(job_id, digest, 3),
        tree=lambda seal: SimpleNamespace(digest=seal.digest),
        package_hint=lambda job_id: 9,
    )

    assert runner._validation_readback(expected, operation) == ValidationReadback(
        "7",
        7,
        "f" * 64,
        backend_terminated=True,
    )
    assert events == ["backend", "db"]

    observed["value"] = _validation_job(digest="e" * 64)
    assert (
        classify_validation_recovery(
            operation,
            runner._validation_readback(expected, operation),
        )
        is ValidationRecoveryAction.INVALIDATED
    )

    observed["value"] = _validation_job(
        state=LlmState.AWAITING_REVIEW,
        owner=None,
        epoch=4,
    )
    runner._has_review_proof = lambda _job: True  # type: ignore[method-assign]
    assert runner._validation_readback(expected, operation) == ValidationReadback(
        "7",
        7,
        "f" * 64,
        backend_terminated=True,
        validation_committed=True,
    )


@pytest.mark.parametrize(
    ("parents", "identity_consistent", "recovery_action"),
    (
        (("a" * 40,), True, ActivationRecoveryAction.RETRY_FROZEN_PREPARE),
        (
            ("d" * 40, "e" * 40),
            False,
            ActivationRecoveryAction.INDETERMINATE,
        ),
    ),
)
def test_activation_readback_joins_storage_ancestry_and_workflow_facts(
    parents: tuple[str, ...],
    identity_consistent: bool,
    recovery_action: ActivationRecoveryAction,
) -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    job = _activation_job()

    class Repository:
        def publishing_candidate(self, package_id, job_id):
            assert (package_id, job_id) == (9, "7")
            return operation.expected_commit

        def accepted_commit(self, package_id):
            assert package_id == 9
            return operation.expected_commit

        def tree_for_commit(self, commit):
            assert commit == operation.expected_commit
            return SimpleNamespace(digest=operation.reviewed_digest)

        def commit_parents(self, commit):
            assert commit == operation.expected_commit
            return parents

    class Releases:
        def pointer_commit(self, package_id):
            assert package_id == 9
            return operation.expected_commit

        def verify_release(self, **kwargs):
            assert kwargs == {
                "package_id": 9,
                "commit_oid": operation.expected_commit,
                "expected_digest": operation.reviewed_digest,
            }
            return SimpleNamespace(
                commit_oid=operation.expected_commit,
                digest=operation.reviewed_digest,
            )

    class Store:
        def observe_activation(self, job_id):
            assert job_id == 7
            return SimpleNamespace(
                job=job,
                apex_current_package_id=0,
                apex_pending_package_id=9,
                apex_waiting=True,
                package_status="updating",
            )

    runner.repository = Repository()
    runner.releases = Releases()
    runner._activation_backend_terminated = (  # type: ignore[method-assign]
        lambda _operation: True
    )
    runner._read = lambda callback: callback(Store())  # type: ignore[method-assign]

    readback = runner._activation_readback(job, operation)
    assert readback == ActivationReadback(
        accepted_commit=operation.expected_commit,
        pointer_commit=operation.expected_commit,
        facts=ActivationFacts.PRE_ACTIVATION,
        backend_terminated=True,
        identity_consistent=identity_consistent,
        single_parent_proven=identity_consistent,
    )
    assert classify_activation_recovery(operation, readback) is recovery_action

    worker = _SequenceWorker(
        _RemoteFailure(
            "ActivationCommitOutcomeUnknown",
            "commit acknowledgment lost",
        ),
        encode_operation_result(ActivationPrepareCommitted()),
    )
    runner.activation = ActivationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
        failure_policy=lambda _e: "retry",
    )

    def dispatch() -> bool:
        return runner._dispatch_activation_prepare_with_recovery(
            job,
            ClaimToken(7, "worker-1", 3),
            operation,
            heartbeat=_Heartbeat(),  # type: ignore[arg-type]
        )

    if recovery_action is ActivationRecoveryAction.INDETERMINATE:
        with pytest.raises(PublicationOutcomeUnknown, match="indeterminate"):
            dispatch()
        assert len(worker.envelopes) == 1
    else:
        assert dispatch()
        assert len(worker.envelopes) == 2


@pytest.mark.parametrize(
    "error_kind",
    ("ActivationCommitOutcomeUnknown", "RollbackOutcomeUnknown"),
)
def test_activation_unknown_retries_the_same_frozen_envelope(
    error_kind: str,
) -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    job = _activation_job()
    worker = _SequenceWorker(
        _RemoteFailure(
            error_kind,
            "transaction acknowledgment lost",
        ),
        encode_operation_result(ActivationPrepareCommitted()),
    )
    runner.activation = ActivationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
        failure_policy=_unexpected_failure_policy,
    )
    runner._activation_readback = lambda *_args: ActivationReadback(  # type: ignore[method-assign]
        operation.expected_commit,
        operation.expected_commit,
        ActivationFacts.PRE_ACTIVATION,
        backend_terminated=True,
    )

    assert runner._dispatch_activation_prepare_with_recovery(
        job,
        ClaimToken(7, "worker-1", 3),
        operation,
        heartbeat=_Heartbeat(),  # type: ignore[arg-type]
    )
    assert len(worker.envelopes) == 2
    assert worker.envelopes[0] == worker.envelopes[1]
    assert decode_operation_envelope(worker.envelopes[0]).request == operation


def test_activation_second_unknown_keeps_the_frozen_claim_for_next_cycle() -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    worker = _SequenceWorker(
        RuntimeError("first result lost"),
        RuntimeError("retry result lost"),
    )
    runner.activation = ActivationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
    )
    runner._activation_readback = lambda *_args: ActivationReadback(  # type: ignore[method-assign]
        operation.expected_commit,
        operation.expected_commit,
        ActivationFacts.PRE_ACTIVATION,
        backend_terminated=True,
    )
    released: list[ClaimToken] = []
    runner._release_claim_if_current = released.append  # type: ignore[method-assign]

    with pytest.raises(PublicationRetry, match="remained uncommitted"):
        runner._dispatch_activation_prepare_with_recovery(
            _activation_job(),
            ClaimToken(7, "worker-1", 3),
            operation,
            heartbeat=_Heartbeat(),  # type: ignore[arg-type]
        )

    assert worker.envelopes[0] == worker.envelopes[1]
    assert released == []


def test_activation_restores_predecessor_publication_before_frozen_retry() -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    predecessor = operation.expected_pointer_predecessor
    events: list[str] = []

    class Worker:
        def __init__(self) -> None:
            self.envelopes: list[dict[str, object]] = []

        def execute(self, envelope):
            self.envelopes.append(dict(envelope))
            events.append("prepare")
            if len(self.envelopes) == 1:
                raise RuntimeError("first result lost")
            return encode_operation_result(ActivationPrepareCommitted())

    worker = Worker()
    runner.activation = ActivationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
    )
    readbacks = iter(
        (
            ActivationReadback(
                predecessor,
                predecessor,
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=True,
            ),
            ActivationReadback(
                operation.expected_commit,
                operation.expected_commit,
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=True,
            ),
        )
    )
    runner._activation_readback = lambda *_args: next(readbacks)  # type: ignore[method-assign]
    runner._restore_frozen_publication = (  # type: ignore[method-assign]
        lambda _job, _operation: events.append("publication")
    )

    assert runner._dispatch_activation_prepare_with_recovery(
        _activation_job(),
        ClaimToken(7, "worker-1", 3),
        operation,
        heartbeat=_Heartbeat(),  # type: ignore[arg-type]
    )
    assert events == ["prepare", "publication", "prepare"]
    assert worker.envelopes[0] == worker.envelopes[1]


def test_activation_unknown_cleans_up_only_the_exact_committed_envelope() -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    worker = _SequenceWorker(
        _RemoteFailure(
            "ActivationCommitOutcomeUnknown",
            "commit acknowledgment lost",
        )
    )
    runner.activation = ActivationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
        failure_policy=lambda _e: "retry",
    )
    runner._activation_readback = lambda *_args: ActivationReadback(  # type: ignore[method-assign]
        operation.expected_commit,
        operation.expected_commit,
        ActivationFacts.ACTIVATED,
        backend_terminated=True,
    )
    finished: list[ClaimToken] = []
    runner._finish_activation = (  # type: ignore[method-assign]
        lambda token, *, heartbeat: finished.append(token)
    )
    token = ClaimToken(7, "worker-1", 3)

    assert not runner._dispatch_activation_prepare_with_recovery(
        _activation_job(),
        token,
        operation,
        heartbeat=_Heartbeat(),  # type: ignore[arg-type]
    )
    assert finished == [token]
    assert len(worker.envelopes) == 1


def test_activation_unknown_waits_until_the_root_backend_ends() -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    runner._activation_readback = lambda *_args: ActivationReadback(  # type: ignore[method-assign]
        operation.expected_commit,
        operation.expected_commit,
        ActivationFacts.PRE_ACTIVATION,
        backend_terminated=False,
    )

    with pytest.raises(PublicationOutcomeUnknown, match="backend has not terminated"):
        runner._recover_activation_unknown(
            _activation_job(),
            ClaimToken(7, "worker-1", 3),
            operation,
            heartbeat=_Heartbeat(),  # type: ignore[arg-type]
            failure=RuntimeError("worker lost"),
        )


def test_activation_unknown_rolls_pointer_forward_then_reuses_frozen_source() -> None:
    runner = object.__new__(WorkflowRunner)
    operation = _activation_operation()
    predecessor = operation.expected_pointer_predecessor
    readbacks = iter(
        (
            ActivationReadback(
                operation.expected_commit,
                predecessor,
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=False,
            ),
            ActivationReadback(
                operation.expected_commit,
                operation.expected_commit,
                ActivationFacts.PRE_ACTIVATION,
                backend_terminated=True,
            ),
        )
    )
    runner._activation_readback = lambda *_args: next(readbacks)  # type: ignore[method-assign]
    repaired: list[ActivationReadback] = []
    runner._roll_forward_activation_pointer = (  # type: ignore[method-assign]
        lambda frozen, readback: repaired.append(readback)
    )

    assert runner._recover_activation_unknown(
        _activation_job(),
        ClaimToken(7, "worker-1", 3),
        operation,
        heartbeat=_Heartbeat(),  # type: ignore[arg-type]
        failure=RuntimeError("worker lost"),
    )
    assert len(repaired) == 1


def test_activation_readback_failure_stays_indeterminate() -> None:
    runner = object.__new__(WorkflowRunner)

    def fail(_job, _operation):
        raise ConnectionError("database unavailable")

    runner._activation_readback = fail  # type: ignore[method-assign]
    with pytest.raises(PublicationOutcomeUnknown, match="cannot be read"):
        runner._recover_activation_unknown(
            _activation_job(),
            ClaimToken(7, "worker-1", 3),
            _activation_operation(),
            heartbeat=_Heartbeat(),  # type: ignore[arg-type]
            failure=RuntimeError("worker lost"),
        )
