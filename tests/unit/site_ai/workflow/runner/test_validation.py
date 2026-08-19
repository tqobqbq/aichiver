from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.site_ai.authoring.visibility.credentials import (
    redact_model_visible_credential_assignment_values,
)
from aichiver.site_ai.package.contract import LifecycleContractError
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_envelope,
    encode_operation_result,
)
from aichiver.site_ai.runtime.protocol.operations import ValidationOperation
from aichiver.site_ai.runtime.protocol.results import ValidationRolledBack
from aichiver.site_ai.source.candidates import CandidateReview, CandidateSeal
from aichiver.site_ai.workflow.runner.models import (
    ValidationRuntime,
    _failure_type_names,
)
from aichiver.site_ai.workflow.runner.runner import WorkflowRunner
from aichiver.site_ai.workflow.runner.validation import (
    _bounded_feedback,
    _no_op_validation_revision_feedback,
    _validation_feedback_fingerprint,
)
from aichiver.site_ai.workflow.state import ClaimToken

from tests.unit.site_ai.workflow.runner.support import (
    _Heartbeat,
    _RemoteFailure,
    _Worker,
    _backend_terminated,
    _package,
    _validation_job,
)


def test_validation_dispatches_exact_sealed_candidate_and_strict_result(
    tmp_path: Path,
) -> None:
    root, contract = _package(tmp_path)
    worker = _Worker(encode_operation_result(ValidationRolledBack()))
    runner = object.__new__(WorkflowRunner)
    runner.validation = ValidationRuntime(
        operation_executor=worker,
        backend_probe=_backend_terminated,
    )
    fences: list[tuple[ClaimToken, str]] = []

    class Store:
        def assert_validation_fence(self, token, *, expected_digest):
            fences.append((token, expected_digest))
            return _validation_job(digest=expected_digest)

    runner._write = lambda operation: operation(Store())  # type: ignore[method-assign]
    token = ClaimToken(job_id=7, owner="worker-1", epoch=3)
    heartbeat = _Heartbeat()

    already_validated = runner._validate_candidate(
        token,
        contract,
        apex_domain_id=11,
        source=root,
        heartbeat=heartbeat,  # type: ignore[arg-type]
    )

    assert fences == [(token, contract.digest)]
    envelope = decode_operation_envelope(worker.envelopes[0])
    assert envelope.request == ValidationOperation(
        job_id="7",
        candidate_id=7,
        tree_digest=contract.digest,
    )
    assert envelope.trace_id == "validation-7-3"
    assert heartbeat.events == ["renew", "pause", "check", "resume"]
    assert already_validated is False


def test_review_proof_is_only_the_exact_validated_digest(tmp_path: Path) -> None:
    _root, contract = _package(tmp_path)
    review = CandidateReview(CandidateSeal(7, contract.digest, 3))
    runner = object.__new__(WorkflowRunner)

    resolved = runner._resolved_review_contract(contract.tree, review)

    assert resolved.digest == contract.digest
    with pytest.raises(Exception, match="another candidate"):
        runner._resolved_review_contract(
            contract.tree,
            CandidateReview(CandidateSeal(7, "f" * 64, 3)),
        )


def test_default_validation_policy_revises_only_static_contract_failures() -> None:
    runtime = ValidationRuntime(
        operation_executor=_Worker({}),
        backend_probe=_backend_terminated,
    )
    assert runtime.failure_policy(LifecycleContractError("bad package")) == "revise"
    assert runtime.failure_policy(ConnectionError("database unavailable")) == "retry"


def test_worker_feedback_is_bounded_structured_and_scrubs_host_coordinates() -> None:
    failure = _RemoteFailure(
        "PackageContractError",
        "bad handler at http://127.0.0.1:5432/root/private.py",
    )

    feedback = _bounded_feedback(
        failure,
        credential_redactor=redact_model_visible_credential_assignment_values,
        limit=1_000,
    )

    assert len(feedback.encode("utf-8")) <= 1_000
    assert "PackageContractError" in feedback
    assert "127.0.0.1" not in feedback
    assert "/root/private.py" not in feedback
    assert _validation_feedback_fingerprint(feedback) == (
        _validation_feedback_fingerprint(feedback)
    )


def test_feedback_exception_graph_is_deduplicated_and_noop_wrapper_is_stable() -> None:
    shared = ValueError("same")
    failure = ExceptionGroup("validation", [shared, shared])

    assert _failure_type_names(failure) == ("ExceptionGroup", "ValueError")
    feedback = _bounded_feedback(
        failure,
        credential_redactor=redact_model_visible_credential_assignment_values,
    )
    wrapped = _no_op_validation_revision_feedback(feedback)
    assert wrapped == _no_op_validation_revision_feedback(feedback)
    assert _validation_feedback_fingerprint(wrapped)
