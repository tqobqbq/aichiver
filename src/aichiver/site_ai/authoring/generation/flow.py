"""Autonomous authoring of one workflow-selected package candidate."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from aichiver.db.models import ApexDomain
import aichiver.site_ai.authoring.agents.failures as agent_failures
import aichiver.site_ai.authoring.agents.session_driver as agent_session_driver
import aichiver.site_ai.authoring.agents.supervisor as agent_supervisor
from aichiver.site_ai.authoring.generation.prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    PROMPT_PROFILE,
)
from aichiver.site_ai.package.asset_lock import AuthoringProcessHandoff
from aichiver.site_ai.package.path_safety import (
    PathSafetyError,
    assert_no_symlinks,
    require_outside,
)

from .conversation import AgentGenerationConversation, AgentGenerationInvocation
from .capabilities import DirectAuthoringAccess
from .constraints import (
    PackageOperation,
    nondefault_package_id,
    optional_positive_wall_time_limit,
    positive_tool_call_limit,
    positive_uncached_token_limit,
)
from .errors import (
    AgentGenerationError,
    bind_agent_generation_failure,
)
from .metrics import (
    agent_metrics,
    complete_agent_generation_result,
)
from .prompt_routing import (
    autonomous_prompt_and_context,
    effective_authoring_prompt,
)


_LOGGER = logging.getLogger(__name__)
_TRUSTED_SUPERVISOR_TYPE = agent_supervisor.SiteAiAgentSupervisor

CandidateValidator = Callable[[Path], Mapping[str, object]]


def _trusted_supervisor_generation_failure(supervisor: object) -> object | None:
    """Accept failure evidence only from the concrete host supervisor."""

    if type(supervisor) is not _TRUSTED_SUPERVISOR_TYPE:
        return None
    return agent_failures.trusted_generation_failure_projection(
        supervisor._generation_failure_projection()
    )


def run_agent_generation(
    *,
    apex: ApexDomain,
    target_package_id: int,
    operation: PackageOperation,
    workspace: str | Path,
    validate_candidate: CandidateValidator,
    run_root: str | Path,
    run_id: str,
    repo_root: str | Path,
    direct_access: DirectAuthoringAccess,
    authoring_tool_call_limit: int,
    authoring_uncached_token_limit: int,
    authoring_wall_time_limit_seconds: float | None,
    authoring_handoff: AuthoringProcessHandoff,
    authoring_cgroup_root: str | Path,
    context: dict[str, object] | None = None,
    agent_turn: agent_supervisor.AgentTurn | None = None,
    build_prompt: str = AUTONOMOUS_BUILD_PROMPT,
    max_candidate_bytes: int | None = None,
    conversation: AgentGenerationConversation | None = None,
) -> dict[str, object]:
    """Author and validate one workflow-owned package candidate.

    The workflow allocates/freezes the target before this function. The host
    validator must execute the authoritative static and rollback lifecycle pass;
    this function never trusts a digest or manifest supplied by the model.
    """

    package_id = nondefault_package_id(target_package_id)
    tool_call_limit = positive_tool_call_limit(authoring_tool_call_limit)
    uncached_token_limit = positive_uncached_token_limit(
        authoring_uncached_token_limit
    )
    wall_time_limit = optional_positive_wall_time_limit(
        authoring_wall_time_limit_seconds
    )
    if operation not in {"create", "reuse", "repair"}:
        raise AgentGenerationError(f"unsupported package operation: {operation!r}")
    if not isinstance(authoring_handoff, AuthoringProcessHandoff):
        raise AgentGenerationError("authoring process handoff is required")
    if authoring_handoff.package_id != package_id:
        raise AgentGenerationError(
            "authoring process handoff differs from target package"
        )
    raw_authoring_cgroup_root = Path(authoring_cgroup_root).expanduser()
    if not raw_authoring_cgroup_root.is_absolute():
        raise AgentGenerationError("authoring cgroup root must be absolute")
    if not isinstance(direct_access, DirectAuthoringAccess):
        raise AgentGenerationError("direct authoring access is required")
    candidate_workspace = Path(workspace).expanduser()
    if candidate_workspace.is_symlink():
        raise AgentGenerationError("candidate workspace must not be a symlink")
    try:
        candidate_workspace = candidate_workspace.resolve(strict=True)
    except OSError as exc:
        raise AgentGenerationError("candidate workspace is unavailable") from exc
    if not candidate_workspace.is_dir():
        raise AgentGenerationError("candidate workspace is not a directory")
    if direct_access.candidate_workspace != candidate_workspace:
        raise AgentGenerationError("direct authoring access targets another workspace")
    try:
        require_outside(
            candidate_workspace,
            repo_root,
            label="site-ai candidate workspace",
        )
        assert_no_symlinks(candidate_workspace, label="site-ai candidate workspace")
    except (OSError, PathSafetyError) as exc:
        raise AgentGenerationError("candidate workspace is unsafe") from exc

    owned_conversation = conversation is None
    if conversation is None:
        conversation = AgentGenerationConversation(
            workspace=candidate_workspace,
            target_package_id=package_id,
            run_root=run_root,
            run_id=run_id,
            repo_root=repo_root,
            agent_turn=agent_turn,
        )
    else:
        if not isinstance(conversation, AgentGenerationConversation):
            raise AgentGenerationError("generation conversation has an invalid type")
        conversation.assert_binding(
            workspace=candidate_workspace,
            target_package_id=package_id,
            run_root=run_root,
            run_id=run_id,
            repo_root=repo_root,
            agent_turn=agent_turn,
        )
    provider = conversation.provider
    run = conversation.run
    run.append_supervisor_event(
        {"event": "direct_authoring_inputs", **direct_access.clean_room_audit}
    )

    invocation: AgentGenerationInvocation | None = None
    supervisor: agent_supervisor.SiteAiAgentSupervisor | None = None
    try:
        invocation = conversation.begin_invocation()

        supervisor_kwargs: dict[str, object] = {
            "run": run,
            "repo_root": repo_root,
            "apex_domain_id": apex.id,
            "apex_hostname": apex.apex_hostname,
            "candidate_workspace": candidate_workspace,
            "target_package_id": package_id,
            "direct_access": direct_access,
            "authoring_handoff": authoring_handoff,
            "authoring_cgroup_root": raw_authoring_cgroup_root,
            "agent_turn": conversation.agent_turn,
            "provider": provider,
            "max_candidate_bytes": max_candidate_bytes,
        }
        if not owned_conversation:
            supervisor_kwargs["expected_session_id"] = invocation.expected_session_id
        supervisor = agent_supervisor.SiteAiAgentSupervisor(**supervisor_kwargs)
        def validate_submit(candidate: Path, _envelope: object) -> dict[str, object]:
            report = dict(validate_candidate(candidate))
            if report.get("status") != "ok":
                error = AgentGenerationError("candidate validation did not succeed")
                error.report = report  # type: ignore[attr-defined]
                raise error
            return report

        effective_prompt = effective_authoring_prompt(
            build_prompt=build_prompt,
            context=context,
        )
        prompt, target_context = autonomous_prompt_and_context(
            apex=apex,
            base_prompt=effective_prompt,
            context=context,
            target_package_id=package_id,
            tool_call_limit=tool_call_limit,
            uncached_token_limit=uncached_token_limit,
            wall_time_limit_seconds=wall_time_limit,
            operation=operation,
        )
        run.append_supervisor_event(
            {
                "event": "autonomous_build_start",
                "profile": PROMPT_PROFILE,
                "operation": operation,
                "target_package_id": package_id,
                "context_keys": sorted(target_context),
            }
        )
        outcome = agent_session_driver.drive_autonomous_session(
            supervisor,
            prompt=prompt,
            context=target_context,
            validate_submit=validate_submit,
            session_timeout_seconds=wall_time_limit,
            initial_resume=invocation.initial_resume,
        )
        result = complete_agent_generation_result(
            supervisor=supervisor,
            outcome=outcome,
            provider_name=provider,
            operation=operation,
        )
        if not owned_conversation:
            conversation.complete_invocation(
                invocation=invocation,
                session_id=supervisor.session_id,
            )
        return result
    except agent_failures.SupervisorStateError as exc:
        conversation.fail_invocation(invocation)
        projection = (
            _trusted_supervisor_generation_failure(supervisor)
            if supervisor is not None
            else None
        )
        if projection is None:
            projection = agent_failures.seal_generation_failure(
                phase="post_generation",
                action="host_integrity_error",
            )
        raise AgentGenerationError(
            f"agent supervisor failed: {type(exc).__name__}",
            metrics=(
                agent_metrics(provider, supervisor) if supervisor is not None else None
            ),
            _generation_failure=projection,
        ) from exc
    except Exception as exc:
        conversation.fail_invocation(invocation)
        if supervisor is None:
            raise
        metrics = agent_metrics(provider, supervisor)
        projection = _trusted_supervisor_generation_failure(supervisor)
        if projection is None:
            projection = agent_failures.seal_generation_failure(
                phase="post_generation",
                action="host_integrity_error",
            )
        if isinstance(exc, AgentGenerationError):
            exc.metrics = metrics
            bind_agent_generation_failure(exc, projection)
            raise
        raise AgentGenerationError(
            f"agent generation failed: {type(exc).__name__}",
            metrics=metrics,
            _generation_failure=projection,
        ) from exc
    finally:
        if owned_conversation:
            primary_error = sys.exception()
            try:
                conversation.close()
            except Exception as cleanup_error:
                if primary_error is None:
                    raise
                _LOGGER.error(
                    "isolated Codex home cleanup failed while preserving the primary generation error; error_kind=%s",
                    type(cleanup_error).__name__,
                )


__all__ = [
    "CandidateValidator",
    "run_agent_generation",
]
