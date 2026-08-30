"""Workflow adapter for target selection and candidate generation."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Iterator
from uuid import uuid4

from aichiver.integer_limits import validate_nonzero_signed_int32
from aichiver.site_ai.authoring.agents.supervisor import AgentTurn
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext
from aichiver.site_ai.package.path_safety import PathSafetyError, require_outside
from aichiver.site_ai.source.exports import CommitExportStore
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
from .capabilities import DirectAuthoringCapabilities
from .flow import run_agent_generation
from .metrics import GenerationMetricsRecorder
from .target_catalog import (
    TargetCatalog,
    TargetCatalogLimits,
    make_catalog_writable,
    target_prompt,
)
from .target_selection import AgentTargetSelection, run_agent_target_selection
from .workflow_admission import require_ready_candidate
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
        exports: CommitExportStore,
        selection_root: str | Path,
        run_root: str | Path,
        repo_root: str | Path,
        authoring_cgroup_root: str | Path,
        direct_capabilities: DirectAuthoringCapabilities,
        catalog_limits: TargetCatalogLimits = TargetCatalogLimits(),
        target_agent_turn: AgentTurn | None = None,
        generation_agent_turn: AgentTurn | None = None,
        target_selection: TargetSelectionFunction = run_agent_target_selection,
        generation: GenerationFunction = run_agent_generation,
        max_candidate_bytes: int | None = None,
        authoring_topic_context: AuthoringTopicContext | None = None,
    ) -> None:
        if not callable(session_scope):
            raise TypeError("session_scope must be callable")
        if not isinstance(catalog_limits, TargetCatalogLimits):
            raise TypeError("catalog_limits must be TargetCatalogLimits")
        if not callable(target_selection) or not callable(generation):
            raise TypeError("target_selection and generation must be callable")
        if max_candidate_bytes is not None and (
            isinstance(max_candidate_bytes, bool)
            or not isinstance(max_candidate_bytes, int)
            or max_candidate_bytes <= 0
        ):
            raise ValueError("max_candidate_bytes must be positive or None")
        if not isinstance(direct_capabilities, DirectAuthoringCapabilities):
            raise TypeError(
                "direct_capabilities must be DirectAuthoringCapabilities"
            )
        self._sessions = session_scope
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
        if authoring_topic_context is not None and not isinstance(
            authoring_topic_context,
            AuthoringTopicContext,
        ):
            raise TypeError(
                "authoring_topic_context must be an AuthoringTopicContext or None"
            )
        self._authoring_topic_context = authoring_topic_context
        self.catalog_limits = catalog_limits
        self._catalog = TargetCatalog(
            session_scope=session_scope,
            exports=exports,
            limits=catalog_limits,
        )
        self._target_agent_turn = target_agent_turn
        self._target_selection = target_selection
        self._generation_metrics = GenerationMetricsRecorder(
            run_root=self._run_root,
            repo_root=self._repo_root,
        )
        self._invocations = WorkflowGenerationInvocationHost(
            run_root=self._run_root,
            repo_root=self._repo_root,
            authoring_cgroup_root=raw_authoring_cgroup_root,
            generation=generation,
            generation_agent_turn=generation_agent_turn,
            max_candidate_bytes=max_candidate_bytes,
            metrics=self._generation_metrics,
            direct_capabilities=direct_capabilities,
        )
        self._active_generation_conversation: ContextVar[
            WorkflowGenerationConversation | None
        ] = ContextVar(
            f"site_ai_generation_conversation_{id(self)}",
            default=None,
        )

    @property
    def last_generation_metrics(self) -> dict[str, object] | None:
        return self._generation_metrics.last

    @contextmanager
    def generation_conversation(
        self,
        job: JobSnapshot,
        *,
        knowledge_proposal_workspace: Path,
    ) -> Iterator[None]:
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
        proposal_workspace = _prepared_proposal_workspace(
            knowledge_proposal_workspace
        )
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
            knowledge_proposal_workspace=proposal_workspace,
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
        if job.apex_domain_id is None:
            raise AgentWorkflowAdapterError("target-selection job has no apex")
        snapshot = self._catalog.snapshot(job.apex_domain_id)
        apex_hostname = snapshot.apex_hostname
        packages = snapshot.packages
        if not packages:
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
        prepared_proposal_workspace = _prepared_proposal_workspace(
            request.knowledge_proposal_workspace
        )
        conversation_scope = self._active_generation_conversation.get()
        if conversation_scope is None:
            run_id = (
                f"job-{job.job_id}-epoch-{job.claim_epoch}-" f"authoring-{uuid4().hex}"
            )
            invocation_index = 1
            usage_binding = f"{run_id}-invocation-1-{uuid4().hex}"
            knowledge_proposal_workspace = prepared_proposal_workspace
        else:
            if (
                prepared_proposal_workspace
                != conversation_scope.knowledge_proposal_workspace
            ):
                conversation_scope.poisoned = True
                raise AgentWorkflowAdapterError(
                    "knowledge proposal workspace changed within the conversation"
                )
            invocation_index, usage_binding = conversation_scope.bind_request(
                request,
                workspace=claim_workspace,
                authoring_identity=authoring_identity,
            )
            run_id = conversation_scope.run_id
            knowledge_proposal_workspace = (
                conversation_scope.knowledge_proposal_workspace
            )

        invocation = self._invocations.invoke(
            request=request,
            inputs=inputs,
            operation=operation,
            model_context=model_context,
            conversation_scope=conversation_scope,
            claim_workspace=claim_workspace,
            knowledge_proposal_workspace=knowledge_proposal_workspace,
            run_id=run_id,
            invocation_index=invocation_index,
            usage_binding=usage_binding,
        )
        result = invocation.payload
        status = result.get("status")
        if status == "candidate_ready":
            require_ready_candidate(
                result,
                claim_workspace=claim_workspace,
            )
            return GenerationDisposition.READY
        if status == "refused":
            return GenerationDisposition.STOP
        raise AgentWorkflowAdapterError("agent generation returned an unknown status")


def _prepared_proposal_workspace(value: Path) -> Path:
    if not isinstance(value, Path) or not value.is_absolute() or value.is_symlink():
        raise AgentWorkflowAdapterError(
            "knowledge proposal workspace is unavailable"
        )
    try:
        workspace = value.resolve(strict=True)
    except OSError as exc:
        raise AgentWorkflowAdapterError(
            "knowledge proposal workspace is unavailable"
        ) from exc
    if not workspace.is_dir():
        raise AgentWorkflowAdapterError(
            "knowledge proposal workspace is unavailable"
        )
    return workspace

__all__ = [
    "AgentWorkflowGenerator",
    "agent_workflow_generation_failure",
]
