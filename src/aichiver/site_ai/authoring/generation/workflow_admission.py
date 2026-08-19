"""Host-audited admission of generated and deliberately refused candidates."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import aichiver.site_ai.authoring.tools.broker as authoring_broker
from aichiver.site_ai.authoring.agents.run import AgentRun
from aichiver.site_ai.authoring.review.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CandidateVisibilityAttestationError,
    audit_candidate_visibility,
    require_candidate_visibility_attestation,
)
from aichiver.site_ai.authoring.visibility.credentials import (
    model_boundary_forbidden_values,
)
from aichiver.site_ai.package.tree import (
    SITE_AI_CANDIDATE_TREE_LIMITS,
    PackageTree,
)

from .errors import AgentWorkflowAdapterError
from .visibility_inputs import model_visibility_inputs


@dataclass(frozen=True, slots=True)
class AuditedCandidate:
    tree: PackageTree
    visibility_attestation: dict[str, object]


class CandidatePublication:
    """Publish a complete proof tuple behind one monotonic commit marker."""

    def __init__(self) -> None:
        self.tree: PackageTree | None = None
        self.digest: str | None = None
        self.visibility_attestation: dict[str, object] | None = None
        self.generation = 0

    def publish(self, candidate: AuditedCandidate) -> None:
        self.tree = candidate.tree
        self.digest = candidate.tree.digest
        self.visibility_attestation = candidate.visibility_attestation
        self.generation += 1


def require_ready_candidate(
    result: Mapping[str, object],
    *,
    claim_workspace: Path,
) -> AuditedCandidate:
    raw_candidate_dir = result.get("candidate_dir")
    if not isinstance(raw_candidate_dir, (str, os.PathLike)):
        raise AgentWorkflowAdapterError(
            "agent returned an invalid candidate workspace"
        )
    try:
        candidate_dir = Path(raw_candidate_dir).resolve(strict=True)
    except OSError as exc:
        raise AgentWorkflowAdapterError(
            "agent candidate workspace is unavailable"
        ) from exc
    if candidate_dir != claim_workspace:
        raise AgentWorkflowAdapterError(
            "agent returned a candidate outside the claim workspace"
        )
    try:
        tree = PackageTree.capture(
            candidate_dir,
            limits=SITE_AI_CANDIDATE_TREE_LIMITS,
        )
    except (OSError, ValueError) as exc:
        raise AgentWorkflowAdapterError(
            "agent candidate could not be captured after validation"
        ) from exc

    validation = result.get("validation")
    validated_digest = (
        validation.get("candidate_digest")
        if isinstance(validation, Mapping)
        else None
    )
    if (
        not isinstance(validation, Mapping)
        or validation.get("status") != "ok"
        or type(validated_digest) is not str
        or re.fullmatch(r"[0-9a-f]{64}", validated_digest) is None
    ):
        raise AgentWorkflowAdapterError(
            "agent generation returned an invalid validation attestation"
        )
    if validated_digest != tree.digest:
        raise AgentWorkflowAdapterError(
            "agent candidate changed after static validation"
        )
    try:
        visibility_attestation = require_candidate_visibility_attestation(
            validation.get(CANDIDATE_VISIBILITY_ATTESTATION_KEY),
            candidate_digest=tree.digest,
            file_count=len(tree.entries),
            total_bytes=sum(len(entry.data) for entry in tree.entries),
        )
    except CandidateVisibilityAttestationError as exc:
        raise AgentWorkflowAdapterError(
            "agent generation returned an invalid visibility attestation"
        ) from exc
    return AuditedCandidate(tree, visibility_attestation)


def audited_refused_candidate(
    *,
    broker: authoring_broker.AuthoringToolBroker,
    authoring_mcp_environment: Mapping[str, str] | None,
    claim_workspace: Path,
    repo_root: Path,
    reference_root: Path,
    run_root: Path,
    run_id: str,
    apex_hostname: str,
    sensitive_audit_values: Mapping[str, object],
) -> AuditedCandidate | None:
    validated_digest = broker.sealed_validated_candidate_digest()
    if validated_digest is None or authoring_mcp_environment is None:
        return None
    try:
        tree = PackageTree.capture(
            claim_workspace,
            limits=SITE_AI_CANDIDATE_TREE_LIMITS,
        )
    except (OSError, ValueError):
        return None
    if tree.digest != validated_digest:
        return None

    visibility_values = model_visibility_inputs(
        repo_root=repo_root,
        reference_root=reference_root,
        run=AgentRun(run_root, run_id, repo_root=repo_root),
        authoring_mcp_env=authoring_mcp_environment,
        forbidden_boundary_values=sensitive_audit_values,
    )
    raw_attestation = audit_candidate_visibility(
        tree,
        forbidden_values=model_boundary_forbidden_values(
            os.environ,
            visibility_values,
        ),
        allowed_literals=[apex_hostname],
    )
    try:
        visibility_attestation = require_candidate_visibility_attestation(
            raw_attestation,
            candidate_digest=tree.digest,
            file_count=len(tree.entries),
            total_bytes=sum(len(entry.data) for entry in tree.entries),
        )
    except CandidateVisibilityAttestationError:
        return None
    return AuditedCandidate(tree, visibility_attestation)


__all__ = [
    "AuditedCandidate",
    "CandidatePublication",
    "audited_refused_candidate",
    "require_ready_candidate",
]
