"""Autonomous authoring of one workflow-selected package candidate."""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from aichiver.db.models import ApexDomain
import aichiver.site_ai.authoring.agents.failures as agent_failures
import aichiver.site_ai.authoring.agents.session_driver as agent_session_driver
import aichiver.site_ai.authoring.agents.supervisor as agent_supervisor
from aichiver.site_ai.authoring.agents.lease import FolderRequest
from aichiver.site_ai.authoring.generation.prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    PROMPT_PROFILE,
)
from aichiver.site_ai.authoring.review.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CandidateVisibilityAttestationError,
    audit_candidate_visibility,
    require_candidate_visibility_attestation,
)
from aichiver.site_ai.authoring.visibility.credentials import (
    model_boundary_forbidden_values,
)
from aichiver.site_ai.package.asset_lock import AuthoringProcessHandoff
from aichiver.site_ai.package.path_safety import (
    PathSafetyError,
    assert_no_symlinks,
    require_outside,
)
from aichiver.site_ai.package.tree import (
    PackageTree,
    SITE_AI_CANDIDATE_TREE_LIMITS,
)

from .conversation import AgentGenerationConversation, AgentGenerationInvocation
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
    reference_snapshot_summary,
)
from .prompt_routing import (
    autonomous_prompt_and_context,
    effective_authoring_prompt,
)
from .visibility_inputs import model_visibility_inputs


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
    authoring_mcp_env: Mapping[str, str],
    authoring_tool_call_limit: int,
    authoring_uncached_token_limit: int,
    authoring_wall_time_limit_seconds: float | None,
    authoring_handoff: AuthoringProcessHandoff,
    authoring_cgroup_root: str | Path,
    context: dict[str, object] | None = None,
    forbidden_boundary_values: Mapping[str, object] | None = None,
    agent_reference_root: str | Path | None = None,
    agent_reference_sha256: str | None = None,
    agent_turn: agent_supervisor.AgentTurn | None = None,
    build_prompt: str = AUTONOMOUS_BUILD_PROMPT,
    max_draft_bytes: int | None = None,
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
    if not isinstance(authoring_mcp_env, Mapping):
        raise AgentGenerationError("authoring MCP capability is required")
    candidate_workspace = Path(workspace).expanduser()
    if candidate_workspace.is_symlink():
        raise AgentGenerationError("candidate workspace must not be a symlink")
    try:
        candidate_workspace = candidate_workspace.resolve(strict=True)
    except OSError as exc:
        raise AgentGenerationError("candidate workspace is unavailable") from exc
    if not candidate_workspace.is_dir():
        raise AgentGenerationError("candidate workspace is not a directory")
    try:
        require_outside(
            candidate_workspace,
            repo_root,
            label="site-ai candidate workspace",
        )
        assert_no_symlinks(candidate_workspace, label="site-ai candidate workspace")
    except (OSError, PathSafetyError) as exc:
        raise AgentGenerationError("candidate workspace is unsafe") from exc

    requested_reference_root = (
        Path(
            agent_reference_root
            if agent_reference_root is not None
            else Path(run_root) / run_id / "reference"
        )
        .expanduser()
        .resolve(strict=False)
    )
    owned_conversation = conversation is None
    if conversation is None:
        conversation = AgentGenerationConversation(
            workspace=candidate_workspace,
            target_package_id=package_id,
            run_root=run_root,
            run_id=run_id,
            repo_root=repo_root,
            reference_root=requested_reference_root,
            reference_sha256=agent_reference_sha256,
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
            reference_root=requested_reference_root,
            reference_sha256=agent_reference_sha256,
            agent_turn=agent_turn,
        )
    provider = conversation.provider
    folder_key = conversation.folder_key
    run = conversation.run
    reference_root = conversation.reference_root
    expected_reference_sha256 = conversation.reference_sha256
    if reference_root.exists() and not reference_root.is_dir():
        raise AgentGenerationError("agent reference root is not a directory")

    from aichiver.site_ai.authoring.generation.reference import (
        build_agent_reference_tree,
        validate_agent_reference_tree,
    )

    visibility_values = model_visibility_inputs(
        repo_root=repo_root,
        reference_root=reference_root,
        run=run,
        authoring_mcp_env=authoring_mcp_env,
        forbidden_boundary_values=forbidden_boundary_values,
    )
    forbidden = model_boundary_forbidden_values(os.environ, visibility_values)
    forbidden_literals = tuple(
        literal for values in forbidden.values() for literal in values
    )
    try:
        reference_available = reference_root.exists() and any(reference_root.iterdir())
        if expected_reference_sha256 is not None and not reference_available:
            raise AgentGenerationError("pinned agent reference snapshot is unavailable")
        if not reference_available:
            build_agent_reference_tree(
                repo_root,
                reference_root,
                forbidden_literals=forbidden_literals,
            )
        validated_reference = validate_agent_reference_tree(
            reference_root,
            expected_sha256=expected_reference_sha256,
            forbidden_literals=forbidden_literals,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        conversation.fail_invocation(None)
        raise AgentGenerationError(
            "agent reference root failed the current public profile validation"
        ) from exc
    validated_reference_sha256 = (
        validated_reference.get("sha256")
        if isinstance(validated_reference, Mapping)
        else None
    )
    if (
        not isinstance(validated_reference_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", validated_reference_sha256) is None
    ):
        conversation.fail_invocation(None)
        raise AgentGenerationError(
            "agent reference validation did not return a trustworthy digest"
        )
    conversation.bind_reference_sha256(validated_reference_sha256)

    expected_request = FolderRequest(
        choice=operation,
        target_package_id=package_id,
    )

    def validate_target(request: FolderRequest) -> agent_supervisor.ResolvedTarget:
        if request != expected_request:
            raise AgentGenerationError("authoring target changed after workflow freeze")
        return agent_supervisor.ResolvedTarget(
            folder_key=folder_key,
            source_dir=None,
            target_package_id=package_id,
        )

    invocation: AgentGenerationInvocation | None = None
    supervisor: agent_supervisor.SiteAiAgentSupervisor | None = None
    try:
        invocation = conversation.begin_invocation()

        supervisor_kwargs: dict[str, object] = {
            "run": run,
            "repo_root": repo_root,
            "reference_root": reference_root,
            "apex_domain_id": apex.id,
            "apex_hostname": apex.apex_hostname,
            "authoring_mcp_env": authoring_mcp_env,
            "authoring_handoff": authoring_handoff,
            "authoring_cgroup_root": raw_authoring_cgroup_root,
            "agent_turn": conversation.agent_turn,
            "validate_target": validate_target,
            "provider": provider,
            "model_workspace": conversation.model_workspace,
            "max_draft_bytes": max_draft_bytes,
            "mcp_runtime_sha256": validated_reference_sha256,
            # This inventory is host-only.  It is forwarded directly to the
            # terminal rollout audit and must never be serialized into model
            # input, the CLI environment, telemetry, or an exception.
            "host_only_forbidden_values": visibility_values,
        }
        if not owned_conversation:
            supervisor_kwargs["expected_session_id"] = invocation.expected_session_id
        supervisor = agent_supervisor.SiteAiAgentSupervisor(**supervisor_kwargs)
        allowed_literals: list[object] = [apex.apex_hostname]
        allowed_literals.extend(
            value
            for value in dict(context or {}).get("entry_urls", ())
            if isinstance(value, str)
        )

        def validate_finish(lease: Any, _envelope: Any) -> dict[str, object]:
            try:
                candidate_tree = PackageTree.capture(
                    lease.draft_root,
                    limits=SITE_AI_CANDIDATE_TREE_LIMITS,
                )
            except (OSError, ValueError) as exc:
                raise AgentGenerationError(
                    "candidate source could not be captured for visibility audit"
                ) from exc
            raw_attestation = audit_candidate_visibility(
                candidate_tree,
                forbidden_values=forbidden,
                allowed_literals=allowed_literals,
            )
            raw_audit = raw_attestation.get("audit")
            audit = dict(raw_audit) if isinstance(raw_audit, Mapping) else {}
            supervisor.run.append_supervisor_event(
                {"event": "model_visible_leakage_audit", "source": "draft", **audit}
            )
            if audit.get("passed") is not True:
                raise AgentGenerationError(
                    "model-visible leakage blocked in candidate source"
                )
            report = dict(validate_candidate(Path(lease.draft_root)))
            if report.get("status") != "ok":
                error = AgentGenerationError("candidate validation did not succeed")
                error.report = report  # type: ignore[attr-defined]
                raise error
            if report.get("candidate_digest") != candidate_tree.digest:
                raise AgentGenerationError(
                    "candidate changed between visibility and static validation"
                )
            try:
                attestation = require_candidate_visibility_attestation(
                    raw_attestation,
                    candidate_digest=candidate_tree.digest,
                    file_count=len(candidate_tree.entries),
                    total_bytes=sum(
                        len(entry.data) for entry in candidate_tree.entries
                    ),
                )
            except CandidateVisibilityAttestationError as exc:
                raise AgentGenerationError(
                    "candidate visibility attestation is unavailable"
                ) from exc
            report["model_visible_leakage_audit"] = audit
            report[CANDIDATE_VISIBILITY_ATTESTATION_KEY] = attestation
            return report

        effective_prompt = effective_authoring_prompt(
            provider=provider,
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
            target=expected_request,
            context=target_context,
            validate_finish=validate_finish,
            session_timeout_seconds=wall_time_limit,
            initial_resume=invocation.initial_resume,
        )
        try:
            final_validated_reference = validate_agent_reference_tree(
                reference_root,
                expected_sha256=validated_reference_sha256,
                forbidden_literals=forbidden_literals,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            supervisor._record_generation_failure(
                phase="post_generation",
                action="host_integrity_error",
            )
            raise AgentGenerationError(
                "agent reference snapshot changed during generation"
            ) from exc
        result = complete_agent_generation_result(
            supervisor=supervisor,
            outcome=outcome,
            provider_name=provider,
            operation=operation,
            reference_snapshot=reference_snapshot_summary(final_validated_reference),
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
