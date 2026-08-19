"""Workflow adapter for target selection and candidate generation."""

from __future__ import annotations

import re
import tempfile
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from aichiver.integer_limits import validate_nonzero_signed_int32
from aichiver.site_ai.authoring.agents.supervisor import AgentTurn
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext
from aichiver.site_ai.authoring.review.assets import ensure_global_knowledge
from aichiver.site_ai.authoring.review.paths import (
    require_candidate_knowledge_apex_domain_id,
    require_candidate_knowledge_scope_id,
)
from aichiver.site_ai.authoring.review.snapshots import (
    ApprovedKnowledgeSnapshot,
    CandidateKnowledgeBaseline,
    capture_approved_knowledge_snapshot,
    capture_candidate_knowledge_baseline,
    load_candidate_knowledge_invocation_baseline,
    seal_candidate_knowledge_invocation_baseline,
)
from aichiver.site_ai.package.path_safety import PathSafetyError, require_outside
from aichiver.site_ai.package.tree import (
    PackageTree,
)
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.workflow.runner import (
    GenerationDisposition,
    GenerationRequest,
    TargetDecision,
    TargetKind,
)
from aichiver.site_ai.workflow.state import JobSnapshot

from .errors import (
    AgentWorkflowAdapterError,
)
from .flow import run_agent_generation
from .metrics import GenerationMetricsRecorder
from .target_catalog import (
    TargetCatalog,
    TargetCatalogLimits,
    make_catalog_writable,
    target_prompt,
)
from .target_selection import AgentTargetSelection, run_agent_target_selection
from .workflow_admission import (
    CandidatePublication,
    audited_refused_candidate,
    require_ready_candidate,
)
from .workflow_conversation import (
    WorkflowGenerationConversation,
    authoring_conversation_identity,
)
from .workflow_inputs import SessionScope, load_authoring_inputs
from .workflow_invocation import (
    GenerationFunction,
    WorkflowGenerationInvocationHost,
)
from .workflow_policy import (
    absolute_path,
    authoring_operation,
    decode_validation_summary,
)


TargetSelectionFunction = Callable[..., AgentTargetSelection]


def agent_workflow_generation_failure(
    generator: object,
    invocation_index: int,
) -> dict[str, str] | None:
    """Project only an exact adapter's private, supervisor-originated seal."""

    if type(generator) is not AgentWorkflowGenerator:
        return None
    try:
        recorder = object.__getattribute__(generator, "_generation_metrics")
    except (AttributeError, TypeError):
        return None
    if type(recorder) is not GenerationMetricsRecorder:
        return None
    return recorder.failure_projection(invocation_index)


class AgentWorkflowGenerator:
    """Use the configured CLI model for both target choice and authoring."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        repository: PackageRepository,
        releases: PackageReleaseStore,
        selection_root: str | Path,
        run_root: str | Path,
        repo_root: str | Path,
        authoring_cgroup_root: str | Path,
        catalog_limits: TargetCatalogLimits = TargetCatalogLimits(),
        target_agent_turn: AgentTurn | None = None,
        generation_agent_turn: AgentTurn | None = None,
        target_selection: TargetSelectionFunction = run_agent_target_selection,
        generation: GenerationFunction = run_agent_generation,
        max_draft_bytes: int | None = None,
        agent_reference_root: str | Path | None = None,
        agent_reference_sha256: str | None = None,
        approved_knowledge_snapshot: ApprovedKnowledgeSnapshot | None = None,
        authoring_topic_context: AuthoringTopicContext | None = None,
    ) -> None:
        if releases.repository is not repository:
            raise ValueError("agent adapter repository and releases must agree")
        if not callable(session_scope):
            raise TypeError("session_scope must be callable")
        if not isinstance(catalog_limits, TargetCatalogLimits):
            raise TypeError("catalog_limits must be TargetCatalogLimits")
        if not callable(target_selection) or not callable(generation):
            raise TypeError("target_selection and generation must be callable")
        if max_draft_bytes is not None and (
            isinstance(max_draft_bytes, bool)
            or not isinstance(max_draft_bytes, int)
            or max_draft_bytes <= 0
        ):
            raise ValueError("max_draft_bytes must be positive or None")
        if (agent_reference_root is None) != (agent_reference_sha256 is None):
            raise ValueError(
                "agent reference root and SHA-256 must be configured together"
            )
        self._sessions = session_scope
        self._releases = releases
        self._selection_root = absolute_path(selection_root)
        self._run_root = absolute_path(run_root)
        self._repo_root = absolute_path(repo_root)
        raw_authoring_cgroup_root = Path(authoring_cgroup_root).expanduser()
        if not raw_authoring_cgroup_root.is_absolute():
            raise ValueError("authoring cgroup root must be absolute")
        # This is a host-only containment capability.  Do not resolve or
        # serialize it here; the cgroup owner performs the anchored, live
        # cgroup-v2 validation immediately before creating each authoring tree.
        try:
            require_outside(
                self._selection_root,
                self._repo_root,
                label="target catalog root",
            )
        except PathSafetyError as exc:
            raise ValueError(str(exc)) from exc
        if self._selection_root.is_symlink():
            raise ValueError("target catalog root must not be a symlink")
        self._agent_reference_root: Path | None = None
        self._agent_reference_sha256: str | None = None
        if agent_reference_root is not None:
            reference_root = absolute_path(agent_reference_root)
            reference_sha256 = str(agent_reference_sha256 or "").strip()
            if re.fullmatch(r"[0-9a-f]{64}", reference_sha256) is None:
                raise ValueError("agent reference SHA-256 must be lowercase SHA-256")
            if (
                reference_root.is_symlink()
                or not reference_root.exists()
                or not reference_root.is_dir()
            ):
                raise ValueError(
                    "agent reference root must be an existing plain directory"
                )
            try:
                require_outside(
                    reference_root,
                    self._repo_root,
                    label="agent reference root",
                )
            except PathSafetyError as exc:
                raise ValueError(str(exc)) from exc
            self._agent_reference_root = reference_root
            self._agent_reference_sha256 = reference_sha256
        if approved_knowledge_snapshot is None:
            ensure_global_knowledge()
            approved_knowledge_snapshot = capture_approved_knowledge_snapshot()
        if not isinstance(approved_knowledge_snapshot, ApprovedKnowledgeSnapshot):
            raise TypeError(
                "approved_knowledge_snapshot must be an ApprovedKnowledgeSnapshot"
            )
        if authoring_topic_context is not None and not isinstance(
            authoring_topic_context,
            AuthoringTopicContext,
        ):
            raise TypeError(
                "authoring_topic_context must be an AuthoringTopicContext or None"
            )
        self._approved_knowledge_snapshot = approved_knowledge_snapshot
        self._authoring_topic_context = authoring_topic_context
        self.catalog_limits = catalog_limits
        self._catalog = TargetCatalog(
            session_scope=session_scope,
            releases=releases,
            limits=catalog_limits,
        )
        self._target_agent_turn = target_agent_turn
        self._target_selection = target_selection
        self.last_selection_metrics: dict[str, object] | None = None
        self._generation_metrics = GenerationMetricsRecorder(
            run_root=self._run_root,
            repo_root=self._repo_root,
        )
        self._invocations = WorkflowGenerationInvocationHost(
            session_scope=session_scope,
            run_root=self._run_root,
            repo_root=self._repo_root,
            authoring_cgroup_root=raw_authoring_cgroup_root,
            generation=generation,
            generation_agent_turn=generation_agent_turn,
            max_draft_bytes=max_draft_bytes,
            approved_knowledge_snapshot=approved_knowledge_snapshot,
            authoring_topic_context=authoring_topic_context,
            metrics=self._generation_metrics,
        )
        self._candidate_publication = CandidatePublication()
        self.last_reference_snapshot: dict[str, object] | None = None
        self._candidate_knowledge_review_baselines: dict[
            tuple[int, str], CandidateKnowledgeBaseline
        ] = {}
        self._active_generation_conversation: ContextVar[
            WorkflowGenerationConversation | None
        ] = ContextVar(
            f"site_ai_generation_conversation_{id(self)}",
            default=None,
        )

    @property
    def approved_knowledge_snapshot(self) -> ApprovedKnowledgeSnapshot:
        """Return the immutable round input shared by every authoring revision."""

        return self._approved_knowledge_snapshot

    @property
    def last_generation_metrics(self) -> dict[str, object] | None:
        return self._generation_metrics.last

    @property
    def generation_metrics_history(self) -> list[dict[str, object]]:
        return self._generation_metrics.history

    @property
    def last_audited_candidate(self) -> PackageTree | None:
        return self._candidate_publication.tree

    @property
    def last_audited_digest(self) -> str | None:
        return self._candidate_publication.digest

    @property
    def last_candidate_visibility_attestation(self) -> dict[str, object] | None:
        return self._candidate_publication.visibility_attestation

    @property
    def last_audited_candidate_generation(self) -> int:
        """Return the host-owned commit generation for the audited proof tuple."""

        return self._candidate_publication.generation

    def candidate_knowledge_review_baseline(
        self,
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> CandidateKnowledgeBaseline | None:
        """Return the sealed baseline for the latest fresh invocation in a scope."""

        normalized_apex_id = require_candidate_knowledge_apex_domain_id(apex_domain_id)
        scope_id = require_candidate_knowledge_scope_id(candidate_scope_id)
        return self._candidate_knowledge_review_baselines.get(
            (normalized_apex_id, scope_id)
        )

    @contextmanager
    def generation_conversation(self, job: JobSnapshot) -> Iterator[None]:
        """Keep one anonymous CLI thread for this target's outer repair loop."""

        if self._active_generation_conversation.get() is not None:
            raise AgentWorkflowAdapterError(
                "a generation conversation is already active"
            )
        if (
            not isinstance(job, JobSnapshot)
            or job.apex_domain_id is None
            or job.target_package_id is None
            or job.claim_epoch <= 0
        ):
            raise AgentWorkflowAdapterError(
                "generation conversation requires a claimed target job"
            )
        try:
            validate_nonzero_signed_int32(
                job.target_package_id,
                label="generation target package id",
            )
        except ValueError as exc:
            raise AgentWorkflowAdapterError(
                "generation conversation requires a claimed target job"
            ) from exc
        scope = WorkflowGenerationConversation(
            job_id=job.job_id,
            claim_epoch=job.claim_epoch,
            apex_domain_id=job.apex_domain_id,
            target_package_id=job.target_package_id,
            operation=job.operation,
            run_id=(
                f"job-{job.job_id}-epoch-{job.claim_epoch}-"
                f"conversation-{uuid4().hex}"
            ),
            initial_candidate_digest=job.candidate_digest,
        )
        token = self._active_generation_conversation.set(scope)
        try:
            try:
                yield
            except BaseException as primary_error:
                try:
                    scope.close()
                except BaseException as cleanup_error:
                    if isinstance(primary_error, Exception) and isinstance(
                        cleanup_error,
                        Exception,
                    ):
                        raise ExceptionGroup(
                            "generation conversation body and cleanup failed",
                            [primary_error, cleanup_error],
                        ) from None
                    raise BaseExceptionGroup(
                        "generation conversation body and cleanup failed",
                        [primary_error, cleanup_error],
                    ) from None
                raise
            else:
                scope.close()
        finally:
            self._active_generation_conversation.reset(token)

    def select_target(self, job: JobSnapshot) -> TargetDecision:
        self.last_selection_metrics = None
        if job.apex_domain_id is None:
            raise AgentWorkflowAdapterError("target-selection job has no apex")
        snapshot = self._catalog.snapshot(job.apex_domain_id)
        apex_hostname = snapshot.apex_hostname
        packages = snapshot.packages
        if not packages:
            self.last_selection_metrics = {
                "job_id": job.job_id,
                "claim_epoch": job.claim_epoch,
                "catalog": {
                    **self.catalog_limits.payload(),
                    "packages": 0,
                    "files": 0,
                    "source_bytes": 0,
                },
                "agent": {
                    "model_invoked": False,
                    "decision": "create_empty_catalog",
                },
            }
            return TargetDecision(TargetKind.CREATE)
        self._selection_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f"job-{job.job_id}-epoch-{job.claim_epoch}-",
            dir=self._selection_root,
        ) as raw_workspace:
            workspace = Path(raw_workspace)
            try:
                self._catalog.materialize(
                    workspace,
                    job=job,
                    snapshot=snapshot,
                )
                result = self._target_selection(
                    workspace=workspace,
                    prompt=target_prompt(job, apex_hostname),
                    agent_turn=self._target_agent_turn,
                )
            finally:
                make_catalog_writable(workspace)
        self.last_selection_metrics = {
            "job_id": job.job_id,
            "claim_epoch": job.claim_epoch,
            "catalog": {
                **self.catalog_limits.payload(),
                "packages": len(packages),
                "files": sum(package.files for package in packages),
                "source_bytes": sum(package.source_bytes for package in packages),
            },
            "agent": dict(getattr(result, "metrics", {}) or {}),
        }
        choice = getattr(result, "choice", None)
        package_id = getattr(result, "package_id", None)
        if choice == "none" and package_id is None:
            return TargetDecision(TargetKind.NONE)
        if choice == "create" and package_id is None:
            return TargetDecision(TargetKind.CREATE)
        available = {package.package_id for package in packages}
        if (
            choice == "reuse"
            and isinstance(package_id, int)
            and not isinstance(package_id, bool)
            and package_id in available
        ):
            return TargetDecision(TargetKind.EXISTING, package_id=package_id)
        raise AgentWorkflowAdapterError(
            "target selector returned an invalid or unavailable package decision"
        )

    def generate(self, request: GenerationRequest) -> GenerationDisposition:
        self._generation_metrics.begin_invocation()
        self.last_reference_snapshot = None
        job = request.job
        if job.apex_domain_id is None or job.target_package_id is None:
            raise AgentWorkflowAdapterError("generation request lacks apex or target")
        try:
            claim_workspace = request.workspace.resolve(strict=True)
        except OSError as exc:
            raise AgentWorkflowAdapterError(
                "generation claim workspace is unavailable"
            ) from exc
        operation = authoring_operation(job.operation)
        inputs = load_authoring_inputs(
            self._sessions,
            self._authoring_topic_context,
            job.apex_domain_id,
        )
        authoring_identity = authoring_conversation_identity(job, inputs)
        model_context = dict(inputs.model_context)
        if job.review_instruction:
            model_context["review_instruction"] = job.review_instruction
        if request.validation_feedback is not None:
            model_context["validation_summary"] = decode_validation_summary(
                request.validation_feedback
            )
            # Dynamic host feedback is the complete repair scope. Carrying a
            # broader human review instruction into the same prompt creates a
            # contradictory second objective and wastes the compact turn.
            model_context.pop("review_instruction", None)
        validation_revision = "validation_summary" in model_context
        conversation_scope = self._active_generation_conversation.get()
        if conversation_scope is None:
            run_id = (
                f"job-{job.job_id}-epoch-{job.claim_epoch}-" f"authoring-{uuid4().hex}"
            )
            invocation_index = 1
            usage_binding = f"{run_id}-invocation-1-{uuid4().hex}"
        else:
            invocation_index, usage_binding = conversation_scope.bind_request(
                request,
                workspace=claim_workspace,
                authoring_identity=authoring_identity,
            )
            run_id = conversation_scope.run_id

        candidate_knowledge_scope_id = f"job-{job.job_id}"
        baseline_key = (job.apex_domain_id, candidate_knowledge_scope_id)
        candidate_knowledge_baseline = (
            self._candidate_knowledge_review_baselines.get(baseline_key)
            if validation_revision
            else None
        )
        if candidate_knowledge_baseline is None and validation_revision:
            sealed_baseline = load_candidate_knowledge_invocation_baseline(
                apex_domain_id=job.apex_domain_id,
                candidate_scope_id=candidate_knowledge_scope_id,
            )
            if sealed_baseline is None:
                candidate_knowledge_baseline = capture_candidate_knowledge_baseline(
                    apex_domain_id=job.apex_domain_id,
                    candidate_scope_id=candidate_knowledge_scope_id,
                )
            else:
                candidate_knowledge_baseline = sealed_baseline
                self._candidate_knowledge_review_baselines[baseline_key] = (
                    candidate_knowledge_baseline
                )
        elif candidate_knowledge_baseline is None:
            candidate_knowledge_baseline = seal_candidate_knowledge_invocation_baseline(
                apex_domain_id=job.apex_domain_id,
                candidate_scope_id=candidate_knowledge_scope_id,
            )
            self._candidate_knowledge_review_baselines[baseline_key] = (
                candidate_knowledge_baseline
            )
        reference_root = (
            self._agent_reference_root
            if self._agent_reference_root is not None
            else self._run_root / run_id / "reference"
        )
        invocation = self._invocations.invoke(
            request=request,
            inputs=inputs,
            operation=operation,
            model_context=model_context,
            validation_revision=validation_revision,
            conversation_scope=conversation_scope,
            claim_workspace=claim_workspace,
            run_id=run_id,
            invocation_index=invocation_index,
            usage_binding=usage_binding,
            reference_root=reference_root,
            reference_sha256=self._agent_reference_sha256,
            candidate_knowledge_scope_id=candidate_knowledge_scope_id,
            candidate_knowledge_baseline=candidate_knowledge_baseline,
        )
        result = invocation.payload
        raw_reference = result.get("reference_snapshot")
        if isinstance(raw_reference, Mapping):
            digest = raw_reference.get("sha256")
            if (
                isinstance(digest, str)
                and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
            ):
                self.last_reference_snapshot = dict(raw_reference)
        # When the caller did not pre-pin a round snapshot, the first complete
        # generation result becomes this adapter's immutable source/runtime
        # baseline.  Later validation revisions must not rebuild MCP imports
        # from a concurrently changing checkout.
        if (
            self._agent_reference_root is None
            and self.last_reference_snapshot is not None
        ):
            self._agent_reference_root = reference_root.resolve(strict=True)
            self._agent_reference_sha256 = str(self.last_reference_snapshot["sha256"])
        if self._agent_reference_sha256 is not None and (
            self.last_reference_snapshot is None
            or self.last_reference_snapshot.get("sha256")
            != self._agent_reference_sha256
        ):
            raise AgentWorkflowAdapterError(
                "generation did not attest the pinned agent reference snapshot"
            )
        status = result.get("status")
        if status == "candidate_ready":
            candidate = require_ready_candidate(
                result,
                claim_workspace=claim_workspace,
            )
            self._candidate_publication.publish(candidate)
            if conversation_scope is not None:
                conversation_scope.complete_candidate(candidate.tree.digest)
            return GenerationDisposition.READY
        if status == "refused":
            candidate = audited_refused_candidate(
                broker=invocation.broker,
                authoring_mcp_environment=invocation.authoring_mcp_environment,
                claim_workspace=claim_workspace,
                repo_root=self._repo_root,
                reference_root=reference_root,
                run_root=self._run_root,
                run_id=run_id,
                apex_hostname=str(inputs.apex.apex_hostname),
                sensitive_audit_values=inputs.sensitive_audit_values,
            )
            if candidate is not None:
                self._candidate_publication.publish(candidate)
            return GenerationDisposition.STOP
        raise AgentWorkflowAdapterError("agent generation returned an unknown status")

__all__ = [
    "AgentWorkflowGenerator",
    "agent_workflow_generation_failure",
]
