from __future__ import annotations

from dataclasses import replace

from pathlib import Path

from types import SimpleNamespace

import pytest

from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN

from aichiver.site_ai.authoring.generation import workflow_conversation
from aichiver.site_ai.authoring.generation import workflow_inputs
from aichiver.site_ai.authoring.generation import workflow_policy
from aichiver.site_ai.authoring.generation.errors import (
    AgentWorkflowAdapterError,
)

from aichiver.site_ai.workflow.runner import GenerationRequest

from aichiver.site_ai.workflow.state import (
    OP_REUSE,
    STATE_GENERATING,
    STATE_VALIDATING,
    JobSnapshot,
)


def _job(
    *,
    apex_id: int,
    target_package_id: int | None,
    operation: str,
    job_id: int = 91,
    instruction: str | None = None,
    claim_epoch: int = 4,
) -> JobSnapshot:
    return JobSnapshot(
        job_id=job_id,
        apex_domain_id=apex_id,
        target_package_id=target_package_id,
        operation=operation,
        state=STATE_GENERATING,
        review_instruction=instruction,
        candidate_digest=None,
        claim_owner="worker",
        claim_epoch=claim_epoch,
        claim_expires_at=None,
    )


def _authoring_inputs_for_identity(
    *,
    apex_id: int = 10,
    hostname: str = "target.example",
    context: object | None = None,
) -> object:
    return workflow_inputs.AuthoringInputs(
        apex=SimpleNamespace(id=apex_id, apex_hostname=hostname),
        model_context=(
            {"subject_term": "stable subject"} if context is None else context
        ),
        sensitive_audit_values={},
    )


@pytest.mark.parametrize(
    "apex_id",
    (-(1 << 31), -1, 0, (1 << 31) - 1),
)
def test_authoring_identity_accepts_signed_int32_apex_ids(apex_id: int) -> None:
    job = _job(
        apex_id=apex_id,
        target_package_id=7,
        operation=OP_REUSE,
    )

    identity = workflow_conversation.authoring_conversation_identity(
        job,
        _authoring_inputs_for_identity(apex_id=apex_id),  # type: ignore[arg-type]
    )

    assert identity.apex_domain_id == apex_id


@pytest.mark.parametrize(
    "job_id",
    (SIGNED_INT32_MIN, -1, 0, SIGNED_INT32_MAX),
)
def test_authoring_identity_accepts_signed_int32_job_ids(job_id: int) -> None:
    job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        job_id=job_id,
    )

    identity = workflow_conversation.authoring_conversation_identity(
        job,
        _authoring_inputs_for_identity(),  # type: ignore[arg-type]
    )

    assert identity.job_id == job_id


@pytest.mark.parametrize(
    "job_id",
    (True, SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_authoring_identity_rejects_non_signed_int32_job_ids(
    job_id: object,
) -> None:
    job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        job_id=job_id,  # type: ignore[arg-type]
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="generation authoring identity is invalid",
    ):
        workflow_conversation.authoring_conversation_identity(
            job,
            _authoring_inputs_for_identity(),  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "package_id",
    (SIGNED_INT32_MIN, -1, 1, SIGNED_INT32_MAX),
)
def test_authoring_identity_accepts_nondefault_signed_package_ids(
    package_id: int,
) -> None:
    job = _job(
        apex_id=10,
        target_package_id=package_id,
        operation=OP_REUSE,
    )

    identity = workflow_conversation.authoring_conversation_identity(
        job,
        _authoring_inputs_for_identity(),  # type: ignore[arg-type]
    )

    assert identity.target_package_id == package_id


@pytest.mark.parametrize(
    "package_id",
    (True, 0, SIGNED_INT32_MIN - 1, SIGNED_INT32_MAX + 1),
)
def test_authoring_identity_rejects_default_or_non_database_package_id(
    package_id: object,
) -> None:
    job = _job(
        apex_id=10,
        target_package_id=package_id,  # type: ignore[arg-type]
        operation=OP_REUSE,
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="generation authoring identity is invalid",
    ):
        workflow_conversation.authoring_conversation_identity(
            job,
            _authoring_inputs_for_identity(),  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "apex_id",
    (-(1 << 31) - 1, 1 << 31, True),
)
def test_authoring_identity_rejects_non_signed_int32_apex_ids(
    apex_id: object,
) -> None:
    job = _job(
        apex_id=apex_id,  # type: ignore[arg-type]
        target_package_id=7,
        operation=OP_REUSE,
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="generation authoring identity is invalid",
    ):
        workflow_conversation.authoring_conversation_identity(
            job,
            _authoring_inputs_for_identity(
                apex_id=apex_id,  # type: ignore[arg-type]
            ),
        )


@pytest.mark.parametrize(
    "drift",
    ("hostname", "subject", "review_instruction"),
)
def test_same_generation_conversation_rejects_authoring_context_drift(
    tmp_path: Path,
    drift: str,
) -> None:
    workspace = tmp_path / "candidate"
    workspace.mkdir()
    initial_job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        instruction="stable review",
    )
    initial_inputs = _authoring_inputs_for_identity()
    changed_job = initial_job
    changed_inputs = initial_inputs
    if drift == "hostname":
        changed_inputs = _authoring_inputs_for_identity(hostname="changed.example")
    elif drift == "subject":
        changed_inputs = _authoring_inputs_for_identity(
            context={"subject_term": "changed subject"}
        )
    else:
        changed_job = replace(initial_job, review_instruction="changed review")

    scope = workflow_conversation.WorkflowGenerationConversation(
        job_id=initial_job.job_id,
        claim_epoch=initial_job.claim_epoch,
        apex_domain_id=initial_job.apex_domain_id,
        target_package_id=initial_job.target_package_id,
        operation=initial_job.operation,
        run_id="host-owned-conversation",
        initial_candidate_digest=None,
    )
    first_request = GenerationRequest(
        job=initial_job,
        workspace=workspace,
        validation_feedback=None,
        authoring_handoff=object(),  # type: ignore[arg-type]
    )
    scope.bind_request(
        first_request,
        workspace=workspace.resolve(strict=True),
        authoring_identity=workflow_conversation.authoring_conversation_identity(
            initial_job,
            initial_inputs,  # type: ignore[arg-type]
        ),
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="authoring identity changed",
    ):
        scope.bind_request(
            GenerationRequest(
                job=changed_job,
                workspace=workspace,
                validation_feedback=None,
                authoring_handoff=object(),  # type: ignore[arg-type]
            ),
            workspace=workspace.resolve(strict=True),
            authoring_identity=workflow_conversation.authoring_conversation_identity(
                changed_job,
                changed_inputs,  # type: ignore[arg-type]
            ),
        )

    assert scope.poisoned is True


def test_authoring_identity_allows_state_and_candidate_revision_only() -> None:
    initial_job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
        instruction="stable review",
    )
    revision_job = replace(
        initial_job,
        state=STATE_VALIDATING,
        candidate_digest="a" * 64,
    )
    inputs = _authoring_inputs_for_identity()

    assert workflow_conversation.authoring_conversation_identity(
        initial_job,
        inputs,  # type: ignore[arg-type]
    ) == workflow_conversation.authoring_conversation_identity(
        revision_job,
        inputs,  # type: ignore[arg-type]
    )


def test_authoring_identity_contains_only_real_prompt_target_values() -> None:
    job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
    )

    identity = workflow_conversation.authoring_conversation_identity(
        job,
        _authoring_inputs_for_identity(),  # type: ignore[arg-type]
    )

    assert identity.apex_domain == "target.example"
    assert identity.subject_term == "stable subject"
    assert not hasattr(identity, "entry_urls")


@pytest.mark.parametrize(
    "context",
    (
        {"entry_urls": ["https://target.example/a"]},
        {"subject_term": 7},
        {"unknown": "value"},
        [("subject_term", "stable subject")],
    ),
)
def test_authoring_identity_rejects_noncanonical_context(context: object) -> None:
    job = _job(
        apex_id=10,
        target_package_id=7,
        operation=OP_REUSE,
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="authoring identity is invalid",
    ):
        workflow_conversation.authoring_conversation_identity(
            job,
            _authoring_inputs_for_identity(context=context),  # type: ignore[arg-type]
        )


def test_authoring_identity_rejects_a_wire_string_operation() -> None:
    malformed_job = replace(
        _job(
            apex_id=10,
            target_package_id=7,
            operation=OP_REUSE,
        ),
        operation="reuse",  # type: ignore[arg-type]
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="authoring identity is invalid",
    ):
        workflow_conversation.authoring_conversation_identity(
            malformed_job,
            _authoring_inputs_for_identity(),  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "value",
    (
        "",
        "not-json",
        "{}",
        "[]",
        "null",
        '{"value":NaN}',
        '{"message":"' + ("x" * 4000) + '"}',
    ),
)
def test_validation_summary_must_be_a_bounded_finite_json_object(
    value: str,
) -> None:
    with pytest.raises(
        AgentWorkflowAdapterError,
        match="validation feedback is invalid",
    ):
        workflow_policy.decode_validation_summary(value)


def test_authoring_budget_context_fails_closed_when_uncached_limit_is_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "AICHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
        "0",
    )

    with pytest.raises(
        AgentWorkflowAdapterError,
        match="authoring stream budget is not configured",
    ):
        workflow_policy.current_authoring_budget_limits()


