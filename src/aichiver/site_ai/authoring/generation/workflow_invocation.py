"""One direct-capability generation invocation inside a workflow conversation."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import aichiver.site_ai.authoring.generation.provider as generation_provider
from aichiver.site_ai.authoring.agents.supervisor import AgentTurn
from aichiver.site_ai.authoring.generation.prompts import AUTONOMOUS_BUILD_PROMPT
from aichiver.site_ai.package.contract import validate_package_contract
from aichiver.site_ai.workflow.runner import GenerationRequest

from .constraints import PackageOperation
from .capabilities import DirectAuthoringCapabilities
from .conversation import AgentGenerationConversation
from .errors import (
    AgentWorkflowAdapterError,
    agent_generation_failure_projection,
    agent_generation_failure_seal,
)
from .metrics import GenerationMetricsRecorder
from .workflow_conversation import WorkflowGenerationConversation
from .workflow_inputs import AuthoringInputs
from .workflow_policy import current_authoring_budget_limits


GenerationFunction = Callable[..., Mapping[str, object]]


@dataclass(frozen=True, slots=True)
class WorkflowInvocationResult:
    payload: Mapping[str, object]


class WorkflowGenerationInvocationHost:
    """Own the resources and failure settlement for generation invocations."""

    def __init__(
        self,
        *,
        run_root: Path,
        repo_root: Path,
        authoring_cgroup_root: Path,
        generation: GenerationFunction,
        generation_agent_turn: AgentTurn | None,
        max_candidate_bytes: int | None,
        metrics: GenerationMetricsRecorder,
        direct_capabilities: DirectAuthoringCapabilities,
    ) -> None:
        self._run_root = run_root
        self._repo_root = repo_root
        self._authoring_cgroup_root = authoring_cgroup_root
        self._generation = generation
        self._generation_agent_turn = generation_agent_turn
        self._max_candidate_bytes = max_candidate_bytes
        self._metrics = metrics
        self._direct_capabilities = direct_capabilities

    def invoke(
        self,
        *,
        request: GenerationRequest,
        inputs: AuthoringInputs,
        operation: PackageOperation,
        model_context: Mapping[str, object],
        conversation_scope: WorkflowGenerationConversation | None,
        claim_workspace: Path,
        knowledge_proposal_workspace: Path,
        run_id: str,
        invocation_index: int,
        usage_binding: str,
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
                    agent_turn=self._generation_agent_turn,
                )
            agent_conversation = conversation_scope.runtime

        tool_call_limit, uncached_token_limit = current_authoring_budget_limits()
        wall_time_limit = generation_provider.autonomous_session_timeout_seconds()
        direct_access = self._direct_capabilities.bind(
            candidate_workspace=claim_workspace,
            knowledge_proposal_workspace=knowledge_proposal_workspace,
            run_root=self._run_root,
        )
        try:
            generation_kwargs: dict[str, object] = {
                "apex": inputs.apex,
                "target_package_id": job.target_package_id,
                "operation": operation,
                "workspace": request.workspace,
                "validate_candidate": _claim_validator(claim_workspace),
                "run_root": self._run_root,
                "run_id": run_id,
                "repo_root": self._repo_root,
                "direct_access": direct_access,
                "authoring_tool_call_limit": tool_call_limit,
                "authoring_uncached_token_limit": uncached_token_limit,
                "authoring_wall_time_limit_seconds": wall_time_limit,
                "authoring_handoff": request.authoring_handoff,
                "authoring_cgroup_root": self._authoring_cgroup_root,
                "context": dict(model_context),
                "agent_turn": self._generation_agent_turn,
                "build_prompt": AUTONOMOUS_BUILD_PROMPT,
                "max_candidate_bytes": self._max_candidate_bytes,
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
                run_id=run_id,
                usage_binding=usage_binding,
                invocation_index=invocation_index,
                generation_failure=agent_generation_failure_projection(exc),
                generation_failure_seal=agent_generation_failure_seal(exc),
            )
            raise

        if not isinstance(result, Mapping):
            self._metrics.record(
                None,
                run_id=run_id,
                usage_binding=usage_binding,
                invocation_index=invocation_index,
            )
            raise AgentWorkflowAdapterError(
                "agent generation returned an invalid result"
            )
        self._metrics.record(
            result.get("agent"),
            run_id=run_id,
            usage_binding=usage_binding,
            invocation_index=invocation_index,
        )
        return WorkflowInvocationResult(payload=result)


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
        contract = validate_package_contract(candidate_source)
        return {
            "status": "ok",
            "files": len(contract.paths),
            "python_files": len(contract.python_files),
        }

    return validate


__all__ = [
    "GenerationFunction",
    "WorkflowGenerationInvocationHost",
    "WorkflowInvocationResult",
]
