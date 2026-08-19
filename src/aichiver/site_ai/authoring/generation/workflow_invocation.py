"""One broker-backed generation invocation inside a workflow conversation."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import aichiver.site_ai.authoring.generation.provider as generation_provider
import aichiver.site_ai.authoring.tools.broker as authoring_broker
from aichiver.site_ai.authoring.agents.supervisor import AgentTurn
from aichiver.site_ai.authoring.generation.prompts import AUTONOMOUS_BUILD_PROMPT
from aichiver.site_ai.authoring.inputs import AuthoringTopicContext
from aichiver.site_ai.authoring.review.snapshots import (
    ApprovedKnowledgeSnapshot,
    CandidateKnowledgeBaseline,
)
from aichiver.site_ai.package.contract import validate_package_contract
from aichiver.site_ai.package.tree import (
    SITE_AI_CANDIDATE_TREE_LIMITS,
    PackageTree,
)
from aichiver.site_ai.workflow.runner import GenerationRequest

from .constraints import PackageOperation
from .conversation import AgentGenerationConversation
from .errors import (
    AgentWorkflowAdapterError,
    agent_generation_failure_projection,
    agent_generation_failure_seal,
)
from .metrics import GenerationMetricsRecorder
from .workflow_conversation import WorkflowGenerationConversation
from .workflow_inputs import AuthoringInputs, SessionScope
from .workflow_policy import current_authoring_budget_limits


GenerationFunction = Callable[..., Mapping[str, object]]


@dataclass(frozen=True, slots=True)
class WorkflowInvocationResult:
    payload: Mapping[str, object]
    broker: authoring_broker.AuthoringToolBroker
    authoring_mcp_environment: dict[str, str]


class WorkflowGenerationInvocationHost:
    """Own the resources and failure settlement for generation invocations."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        run_root: Path,
        repo_root: Path,
        authoring_cgroup_root: Path,
        generation: GenerationFunction,
        generation_agent_turn: AgentTurn | None,
        max_draft_bytes: int | None,
        approved_knowledge_snapshot: ApprovedKnowledgeSnapshot,
        authoring_topic_context: AuthoringTopicContext | None,
        metrics: GenerationMetricsRecorder,
    ) -> None:
        self._sessions = session_scope
        self._run_root = run_root
        self._repo_root = repo_root
        self._authoring_cgroup_root = authoring_cgroup_root
        self._generation = generation
        self._generation_agent_turn = generation_agent_turn
        self._max_draft_bytes = max_draft_bytes
        self._approved_knowledge_snapshot = approved_knowledge_snapshot
        self._authoring_topic_context = authoring_topic_context
        self._metrics = metrics

    def invoke(
        self,
        *,
        request: GenerationRequest,
        inputs: AuthoringInputs,
        operation: PackageOperation,
        model_context: Mapping[str, object],
        validation_revision: bool,
        conversation_scope: WorkflowGenerationConversation | None,
        claim_workspace: Path,
        run_id: str,
        invocation_index: int,
        usage_binding: str,
        reference_root: Path,
        reference_sha256: str | None,
        candidate_knowledge_scope_id: str,
        candidate_knowledge_baseline: CandidateKnowledgeBaseline,
    ) -> WorkflowInvocationResult:
        job = request.job
        agent_conversation: AgentGenerationConversation | None = None
        if conversation_scope is not None:
            if conversation_scope.runtime is None:
                conversation_scope.runtime = AgentGenerationConversation(
                    workspace=claim_workspace,
                    target_package_id=job.target_package_id,
                    run_root=self._run_root,
                    run_id=run_id,
                    repo_root=self._repo_root,
                    reference_root=reference_root,
                    reference_sha256=reference_sha256,
                    agent_turn=self._generation_agent_turn,
                )
            agent_conversation = conversation_scope.runtime

        tool_call_limit, uncached_token_limit = current_authoring_budget_limits()
        wall_time_limit = generation_provider.autonomous_session_timeout_seconds()
        broker = authoring_broker.AuthoringToolBroker(
            session_scope=self._sessions,
            apex_domain_id=job.apex_domain_id,
            apex_hostname=str(inputs.apex.apex_hostname),
            package_path=claim_workspace,
            reference_root=reference_root,
            candidate_knowledge_scope_id=candidate_knowledge_scope_id,
            reference_sha256=reference_sha256,
            candidate_knowledge_baseline=candidate_knowledge_baseline.as_dict(),
            approved_knowledge_snapshot=self._approved_knowledge_snapshot,
            authoring_topic_context=self._authoring_topic_context,
            entry_urls=(),
            tool_call_limit=tool_call_limit,
            wall_time_limit_seconds=wall_time_limit,
            usage_binding=usage_binding,
            capability_profile=(
                authoring_broker.VALIDATION_REVISION_CAPABILITY_PROFILE
                if validation_revision
                else authoring_broker.FRESH_AUTHORING_CAPABILITY_PROFILE
            ),
        )
        try:
            with broker.serve() as capability:
                authoring_mcp_environment = capability.environment()
                generation_kwargs: dict[str, object] = {
                    "apex": inputs.apex,
                    "target_package_id": job.target_package_id,
                    "operation": operation,
                    "workspace": request.workspace,
                    "validate_candidate": _claim_validator(claim_workspace),
                    "run_root": self._run_root,
                    "run_id": run_id,
                    "repo_root": self._repo_root,
                    "authoring_mcp_env": authoring_mcp_environment,
                    "authoring_tool_call_limit": tool_call_limit,
                    "authoring_uncached_token_limit": uncached_token_limit,
                    "authoring_wall_time_limit_seconds": wall_time_limit,
                    "authoring_handoff": request.authoring_handoff,
                    "authoring_cgroup_root": self._authoring_cgroup_root,
                    "context": dict(model_context),
                    "forbidden_boundary_values": inputs.sensitive_audit_values,
                    "agent_reference_root": reference_root,
                    "agent_reference_sha256": reference_sha256,
                    "agent_turn": self._generation_agent_turn,
                    "build_prompt": AUTONOMOUS_BUILD_PROMPT,
                    "max_draft_bytes": self._max_draft_bytes,
                }
                if agent_conversation is not None:
                    if not _accepts_keyword(self._generation, "conversation"):
                        conversation_scope.poisoned = True
                        raise AgentWorkflowAdapterError(
                            "generation backend cannot preserve a CLI conversation"
                        )
                    generation_kwargs["conversation"] = agent_conversation
                result = self._generation(**generation_kwargs)
        except BaseException as exc:
            if conversation_scope is not None:
                conversation_scope.poisoned = True
            try:
                raw_error_metrics = getattr(exc, "metrics", None)
            except BaseException:
                raw_error_metrics = None
            self._metrics.record(
                raw_error_metrics,
                broker=broker,
                run_id=run_id,
                usage_binding=usage_binding,
                invocation_index=invocation_index,
                expected_limit=tool_call_limit,
                preserve_error=True,
                generation_failure=agent_generation_failure_projection(exc),
                generation_failure_seal=agent_generation_failure_seal(exc),
            )
            raise

        if not isinstance(result, Mapping):
            self._metrics.record(
                None,
                broker=broker,
                run_id=run_id,
                usage_binding=usage_binding,
                invocation_index=invocation_index,
                expected_limit=tool_call_limit,
                preserve_error=True,
            )
            raise AgentWorkflowAdapterError(
                "agent generation returned an invalid result"
            )
        self._metrics.record(
            result.get("agent"),
            broker=broker,
            run_id=run_id,
            usage_binding=usage_binding,
            invocation_index=invocation_index,
            expected_limit=tool_call_limit,
            preserve_error=False,
        )
        return WorkflowInvocationResult(
            payload=result,
            broker=broker,
            authoring_mcp_environment=authoring_mcp_environment,
        )


def _accepts_keyword(callable_object: object, name: str) -> bool:
    try:
        parameters = inspect.signature(callable_object).parameters.values()
    except (TypeError, ValueError):
        return True
    return any(
        parameter.name == name or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


def _claim_validator(
    claim_workspace: Path,
) -> Callable[[Path], Mapping[str, object]]:
    def validate(source: Path) -> Mapping[str, object]:
        try:
            candidate_source = source.resolve(strict=True)
        except OSError as exc:
            raise AgentWorkflowAdapterError(
                "agent candidate workspace is unavailable"
            ) from exc
        if candidate_source != claim_workspace:
            raise AgentWorkflowAdapterError(
                "agent attempted to validate outside the claim workspace"
            )
        contract = validate_package_contract(
            PackageTree.capture(
                candidate_source,
                limits=SITE_AI_CANDIDATE_TREE_LIMITS,
            )
        )
        return {"status": "ok", "candidate_digest": contract.digest}

    return validate


__all__ = [
    "GenerationFunction",
    "WorkflowGenerationInvocationHost",
    "WorkflowInvocationResult",
]
