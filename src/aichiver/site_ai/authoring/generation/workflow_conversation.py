"""Host-owned identity and lifecycle for one workflow generation loop."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from aichiver.integer_limits import (
    validate_nonzero_signed_int32,
    validate_signed_int32,
)
from aichiver.site_ai.authoring.review.paths import (
    require_candidate_knowledge_apex_domain_id,
)
from aichiver.site_ai.workflow.runner import GenerationRequest
from aichiver.site_ai.workflow.state import (
    OP_CHANGE,
    OP_CREATE,
    OP_REPAIR,
    OP_REUSE,
    JobSnapshot,
)
from aichiver.site_ai.package.tree import (
    PackageTree,
    SITE_AI_CANDIDATE_TREE_LIMITS,
)

from .conversation import AgentGenerationConversation
from .errors import AgentWorkflowAdapterError
from .workflow_inputs import AuthoringInputs


@dataclass(frozen=True, slots=True)
class AuthoringConversationIdentity:
    """Immutable host-owned values that must not change across one CLI thread."""

    job_id: int
    claim_epoch: int
    apex_domain_id: int
    apex_domain: str
    operation: str
    review_instruction: str | None
    subject_term: str
    target_package_id: int


def authoring_conversation_identity(
    job: JobSnapshot,
    inputs: AuthoringInputs,
) -> AuthoringConversationIdentity:
    """Bind one CLI thread without hashing already structured values."""

    if type(job.claim_epoch) is not int or job.claim_epoch <= 0:
        raise AgentWorkflowAdapterError("generation authoring identity is invalid")
    try:
        validate_signed_int32(job.job_id, label="generation job id")
        require_candidate_knowledge_apex_domain_id(job.apex_domain_id)
        validate_nonzero_signed_int32(
            job.target_package_id,
            label="generation target package id",
        )
    except ValueError as exc:
        raise AgentWorkflowAdapterError(
            "generation authoring identity is invalid"
        ) from exc
    if type(job.operation) is not type(OP_CREATE) or job.operation not in {
        OP_CREATE,
        OP_REUSE,
        OP_CHANGE,
        OP_REPAIR,
    }:
        raise AgentWorkflowAdapterError("generation authoring identity is invalid")
    review_instruction = job.review_instruction
    if review_instruction is not None and type(review_instruction) is not str:
        raise AgentWorkflowAdapterError("generation authoring identity is invalid")

    apex_id = getattr(inputs.apex, "id", None)
    apex_domain = getattr(inputs.apex, "apex_hostname", None)
    if (
        type(apex_id) is not int
        or apex_id != job.apex_domain_id
        or type(apex_domain) is not str
        or not apex_domain
    ):
        raise AgentWorkflowAdapterError("generation authoring identity is invalid")
    context = inputs.model_context
    if type(context) is not dict or set(context) != {"subject_term"}:
        raise AgentWorkflowAdapterError("generation authoring identity is invalid")
    subject_term = context.get("subject_term")
    if type(subject_term) is not str or not subject_term:
        raise AgentWorkflowAdapterError("generation authoring identity is invalid")

    return AuthoringConversationIdentity(
        job_id=job.job_id,
        claim_epoch=job.claim_epoch,
        apex_domain_id=job.apex_domain_id,
        apex_domain=apex_domain,
        operation=job.operation.value,
        review_instruction=review_instruction,
        subject_term=subject_term,
        target_package_id=job.target_package_id,
    )



@dataclass(slots=True)
class WorkflowGenerationConversation:
    job_id: int
    claim_epoch: int
    apex_domain_id: int
    target_package_id: int
    operation: object
    run_id: str
    initial_candidate_digest: str | None
    workspace: Path | None = None
    runtime: AgentGenerationConversation | None = None
    last_candidate_digest: str | None = None
    authoring_identity: AuthoringConversationIdentity | None = None
    invocation_count: int = 0
    handoffs: list[object] = field(default_factory=list)
    poisoned: bool = False
    closed: bool = False

    def __post_init__(self) -> None:
        self.last_candidate_digest = self.initial_candidate_digest

    def bind_request(
        self,
        request: GenerationRequest,
        *,
        workspace: Path,
        authoring_identity: AuthoringConversationIdentity,
    ) -> tuple[int, str]:
        if self.closed or self.poisoned:
            raise AgentWorkflowAdapterError("generation conversation is unavailable")
        job = request.job
        if (
            job.job_id != self.job_id
            or job.claim_epoch != self.claim_epoch
            or job.apex_domain_id != self.apex_domain_id
            or job.target_package_id != self.target_package_id
            or job.operation != self.operation
        ):
            self.poisoned = True
            raise AgentWorkflowAdapterError(
                "generation request identity changed within the conversation"
            )
        if not isinstance(authoring_identity, AuthoringConversationIdentity):
            self.poisoned = True
            raise AgentWorkflowAdapterError("generation authoring identity is invalid")
        if self.authoring_identity is None:
            self.authoring_identity = authoring_identity
        elif self.authoring_identity != authoring_identity:
            self.poisoned = True
            raise AgentWorkflowAdapterError(
                "generation authoring identity changed within the conversation"
            )
        if self.workspace is None:
            self.workspace = workspace
        elif workspace != self.workspace:
            self.poisoned = True
            raise AgentWorkflowAdapterError(
                "generation workspace changed within the conversation"
            )
        if any(handoff is request.authoring_handoff for handoff in self.handoffs):
            self.poisoned = True
            raise AgentWorkflowAdapterError(
                "generation revision reused an authoring process handoff"
            )
        self.handoffs.append(request.authoring_handoff)
        if self.invocation_count > 0:
            if request.validation_feedback is None:
                self.poisoned = True
                raise AgentWorkflowAdapterError(
                    "continued generation lacks bounded validation feedback"
                )
            if (
                self.last_candidate_digest is None
                or job.candidate_digest != self.last_candidate_digest
            ):
                self.poisoned = True
                raise AgentWorkflowAdapterError(
                    "validation revision candidate identity changed"
                )
        if request.validation_feedback is not None:
            if (
                type(job.candidate_digest) is not str
                or re.fullmatch(r"[0-9a-f]{64}", job.candidate_digest) is None
                or job.candidate_digest != self.last_candidate_digest
            ):
                self.poisoned = True
                raise AgentWorkflowAdapterError(
                    "validation revision lacks its bound candidate digest"
                )
            try:
                observed_digest = PackageTree.capture(
                    workspace,
                    limits=SITE_AI_CANDIDATE_TREE_LIMITS,
                ).digest
            except (OSError, ValueError) as exc:
                self.poisoned = True
                raise AgentWorkflowAdapterError(
                    "validation revision workspace cannot be attested"
                ) from exc
            if observed_digest != job.candidate_digest:
                self.poisoned = True
                raise AgentWorkflowAdapterError(
                    "validation revision workspace differs from its bound candidate"
                )
        self.invocation_count += 1
        usage_binding = (
            f"{self.run_id}-invocation-{self.invocation_count}-{uuid4().hex}"
        )
        return self.invocation_count, usage_binding

    def complete_candidate(self, digest: str) -> None:
        if self.closed or self.poisoned:
            raise AgentWorkflowAdapterError("generation conversation is unavailable")
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            self.poisoned = True
            raise AgentWorkflowAdapterError("generation candidate digest is malformed")
        self.last_candidate_digest = digest

    def close(self) -> None:
        self.closed = True
        self.poisoned = True
        if self.runtime is not None:
            try:
                self.runtime.close()
            except BaseException:
                raise AgentWorkflowAdapterError(
                    "generation conversation cleanup failed"
                ) from None


__all__ = [
    "AuthoringConversationIdentity",
    "WorkflowGenerationConversation",
    "authoring_conversation_identity",
]
