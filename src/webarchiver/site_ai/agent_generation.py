"""Autonomous authoring of one already-selected fresh package candidate."""

from __future__ import annotations

import logging
import math
import os
import re
import shutil
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Literal

from webarchiver.db.models import ApexDomain
from webarchiver.site_ai.agent_claude import claude_agent_turn
from webarchiver.site_ai.agent_codex import (
    cleanup_site_ai_codex_home,
    codex_agent_turn,
    prepare_site_ai_codex_runtime,
    scrub_stale_site_ai_codex_homes,
    site_ai_codex_model_policy,
)
from webarchiver.site_ai.agent_lease import FolderRequest
from webarchiver.site_ai.agent_prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    CLAUDE_AUTONOMOUS_BUILD_PROMPT,
    PROMPT_PROFILE,
    TARGET_CONTEXT_KEYS,
    build_autonomous_prompt,
)
from webarchiver.site_ai.agent_run import AgentRun
from webarchiver.site_ai.agent_supervisor import (
    AgentTurn,
    ResolvedTarget,
    SiteAiAgentSupervisor,
    SupervisorStateError,
    drive_autonomous_session,
)
from webarchiver.site_ai.model_visibility import (
    audit_model_visible_tree,
    merge_model_visibility_audits,
    model_boundary_forbidden_values,
)
from webarchiver.site_ai.package_asset_lock import AuthoringProcessHandoff
from webarchiver.site_ai.path_safety import (
    PathSafetyError,
    assert_no_symlinks,
    require_outside,
)


AUTONOMOUS_SESSION_TIMEOUT_ENV = (
    "WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS"
)
_LOGGER = logging.getLogger(__name__)

PackageOperation = Literal["create", "reuse", "repair"]
CandidateValidator = Callable[[Path], Mapping[str, object]]

_TARGET_SELECTION_RE = re.compile(r"(?:none|create|reuse:([1-9][0-9]{0,18}))\Z")
TARGET_SELECTION_OUTPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["finish"]},
        "reason": {
            "type": "string",
            "pattern": r"^(?:none|create|reuse:[1-9][0-9]{0,18})$",
            "maxLength": 32,
        },
        "payload_json": {"type": "string", "enum": ["{}"]},
    },
    "required": ["action", "reason", "payload_json"],
    "additionalProperties": False,
}


class AgentGenerationError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: dict[str, object] | None = None,
    ) -> None:
        self.metrics = dict(metrics) if metrics is not None else None
        super().__init__(message)


@dataclass(frozen=True, slots=True)
class AgentTargetSelection:
    choice: Literal["none", "create", "reuse"]
    package_id: int | None
    metrics: dict[str, object]


class _WorkflowWorkspaceRun(AgentRun):
    """Keep AgentRun telemetry while the DB-claimed candidate is the draft."""

    def __init__(
        self,
        run_root: str | Path,
        run_id: str,
        *,
        repo_root: str | Path,
        workspace: Path,
        folder_key: str,
    ) -> None:
        super().__init__(run_root, run_id, repo_root=repo_root)
        self._workspace = workspace
        self._folder_key = folder_key

    def _require_folder(self, folder_key: str) -> None:
        if folder_key != self._folder_key:
            raise AgentGenerationError("authoring folder differs from the workflow target")

    def draft_root(self, folder_key: str) -> Path:
        self._require_folder(folder_key)
        return self._workspace

    def create_draft(
        self,
        folder_key: str,
        *,
        source_dir: str | Path | None = None,
    ) -> Path:
        self._require_folder(folder_key)
        if source_dir is not None:
            raise AgentGenerationError(
                "workflow candidate must be seeded before authoring starts"
            )
        if not self._workspace.is_dir() or self._workspace.is_symlink():
            raise AgentGenerationError("workflow candidate workspace is unavailable")
        return self._workspace

    def discard_draft(self, folder_key: str) -> bool:
        # CandidateStore owns deletion after the job's abort CAS settles.
        self._require_folder(folder_key)
        return False


def resolve_cli_provider_name(provider: str | None = None) -> str:
    chosen = (
        provider
        if provider is not None
        else os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER", "")
    )
    return str(chosen).strip().lower() or "codex"


def resolve_agent_turn(provider: str | None = None) -> AgentTurn:
    chosen = resolve_cli_provider_name(provider)
    if chosen == "codex":
        return codex_agent_turn
    if chosen == "claude":
        return claude_agent_turn
    raise AgentGenerationError(
        f"unsupported WEBARCHIVER_LLM_CLI_PROVIDER: {chosen!r}"
    )


def _resolve_agent_turn_for_run(provider: str) -> AgentTurn:
    turn = resolve_agent_turn(provider)
    if provider != "codex":
        return turn
    policy = site_ai_codex_model_policy()
    model = str(policy["model"])
    effort = str(policy["reasoning_effort"])
    if not policy["selection_valid"]:
        raise AgentGenerationError(f"unsupported site-ai Codex model: {model!r}")
    if not policy["reasoning_effort_selection_valid"]:
        raise AgentGenerationError(
            f"unsupported site-ai Codex reasoning effort: {effort!r}"
        )
    return partial(turn, model=model, reasoning_effort=effort)


def _autonomous_session_timeout_seconds() -> float | None:
    raw = os.environ.get(AUTONOMOUS_SESSION_TIMEOUT_ENV, "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise AgentGenerationError(
            f"{AUTONOMOUS_SESSION_TIMEOUT_ENV} must be a finite number greater than zero"
        ) from exc
    if not math.isfinite(value) or value <= 0:
        raise AgentGenerationError(
            f"{AUTONOMOUS_SESSION_TIMEOUT_ENV} must be a finite number greater than zero"
        )
    return value


def run_agent_target_selection(
    *,
    workspace: str | Path,
    prompt: str,
    agent_turn: AgentTurn | None = None,
    provider: str | None = None,
) -> AgentTargetSelection:
    """Ask the CLI model for one strict, bounded package target decision.

    ``workspace`` is a host-built, read-only catalog containing only verified
    active package snapshots.  The model cannot create a package row; the
    workflow runner performs that allocation later under its claim CAS.
    """

    catalog = Path(workspace).expanduser()
    if catalog.is_symlink():
        raise AgentGenerationError("target catalog workspace must not be a symlink")
    try:
        catalog = catalog.resolve(strict=True)
    except OSError as exc:
        raise AgentGenerationError("target catalog workspace is unavailable") from exc
    if not catalog.is_dir():
        raise AgentGenerationError("target catalog workspace is not a directory")
    try:
        assert_no_symlinks(catalog, label="target catalog")
    except (OSError, PathSafetyError) as exc:
        raise AgentGenerationError("target catalog workspace is unsafe") from exc
    if not isinstance(prompt, str) or not prompt.strip():
        raise AgentGenerationError("target selection prompt is required")

    provider_name = resolve_cli_provider_name(provider)
    isolated_home: Path | None = None
    model_workspace = catalog
    try:
        if agent_turn is None:
            agent_turn = _resolve_agent_turn_for_run(provider_name)
            if provider_name == "codex":
                runtime = prepare_site_ai_codex_runtime()
                isolated_home = runtime["codex_home"]
                model_workspace = runtime["workspace"]
                _copy_target_catalog(catalog, model_workspace)
                agent_turn = partial(
                    agent_turn,
                    codex_home=isolated_home,
                    anonymous_cli_runtime=True,
                )
        result = agent_turn(
            phase="build",
            sandbox="read-only",
            cwd=model_workspace,
            resume_session=None,
            prompt=prompt,
            output_schema=TARGET_SELECTION_OUTPUT_SCHEMA,
            add_dirs=None,
            mcp_env={},
            timeout=_autonomous_session_timeout_seconds(),
        )
        envelope = result.envelope
        raw = str(envelope.reason)
        match = _TARGET_SELECTION_RE.fullmatch(raw)
        if (
            envelope.action != "finish"
            or envelope.payload_json != "{}"
            or match is None
        ):
            raise AgentGenerationError(
                "target selector returned an invalid bounded decision"
            )
        if raw == "none":
            choice: Literal["none", "create", "reuse"] = "none"
            package_id = None
        elif raw == "create":
            choice = "create"
            package_id = None
        else:
            choice = "reuse"
            package_id = _positive_package_id(match.group(1))
        return AgentTargetSelection(
            choice=choice,
            package_id=package_id,
            metrics=dict(result.metrics),
        )
    finally:
        if isolated_home is not None:
            primary_error = sys.exception()
            try:
                cleanup_site_ai_codex_home(isolated_home)
            except Exception as cleanup_error:
                if primary_error is None:
                    raise
                _LOGGER.error(
                    "isolated Codex home cleanup failed while preserving the primary target-selection error; error_kind=%s",
                    type(cleanup_error).__name__,
                )


def _copy_target_catalog(source: Path, destination: Path) -> None:
    """Materialize one read-only catalog inside an anonymous Codex workspace."""

    if destination.is_symlink() or not destination.is_dir():
        raise AgentGenerationError("anonymous target catalog workspace is invalid")
    if any(destination.iterdir()):
        raise AgentGenerationError("anonymous target catalog workspace is not empty")
    try:
        for item in sorted(source.rglob("*"), key=lambda path: path.parts):
            relative = item.relative_to(source)
            target = destination.joinpath(*relative.parts)
            if item.is_symlink():
                raise AgentGenerationError("target catalog contains a symlink")
            if item.is_dir():
                target.mkdir(mode=0o700)
                continue
            if not item.is_file():
                raise AgentGenerationError("target catalog contains a special file")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(item, target, follow_symlinks=False)
            target.chmod(0o400)
        directories = [
            destination,
            *(path for path in destination.rglob("*") if path.is_dir()),
        ]
        for directory in sorted(
            directories,
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            directory.chmod(0o500)
    except AgentGenerationError:
        raise
    except OSError as exc:
        raise AgentGenerationError(
            "anonymous target catalog materialization failed"
        ) from exc


def _positive_package_id(value: object) -> int:
    if isinstance(value, bool):
        raise AgentGenerationError("target_package_id must be a positive integer")
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise AgentGenerationError(
            "target_package_id must be a positive integer"
        ) from exc
    if parsed <= 0:
        raise AgentGenerationError("target_package_id must be a positive integer")
    return parsed


def _autonomous_prompt_and_context(
    *,
    apex: ApexDomain,
    base_prompt: str,
    context: Mapping[str, object] | None,
    target_package_id: int,
    operation: PackageOperation,
) -> tuple[str, dict[str, object]]:
    target_context = {
        str(key): value
        for key, value in dict(context or {}).items()
        if str(key).casefold() in TARGET_CONTEXT_KEYS
    }
    target_context.update(
        {"target_package_id": target_package_id, "operation": operation}
    )
    subject = str(target_context.pop("subject_term", "") or "").strip()
    prompt = build_autonomous_prompt(
        apex_hostname=str(apex.apex_hostname),
        apex_domain_id=int(apex.id),
        subject_term=subject or None,
        context=target_context,
        base_prompt=base_prompt,
    )
    return prompt, target_context


def _model_visibility_inputs(
    *,
    repo_root: str | Path,
    reference_root: Path,
    run: AgentRun,
    authoring_mcp_env: Mapping[str, str],
    forbidden_boundary_values: Mapping[str, object] | None,
) -> dict[str, object]:
    """Build the host-only inventory used to reject leaked literals.

    The returned mapping is consumed only by
    :func:`model_boundary_forbidden_values`.  It must never be added to a
    prompt, agent environment, event, metric, or exception.
    """

    values: dict[str, object] = {
        "WEBARCHIVER_LLM_CLI_ROOT": str(repo_root),
        "WEBARCHIVER_SITE_AI_AGENT_REFERENCE_ROOT": str(reference_root),
        "WEBARCHIVER_SITE_AI_AGENT_RUN_ROOT": str(run.root),
        **{str(name): str(value) for name, value in authoring_mcp_env.items()},
    }
    values.update(
        {
            str(key): value
            for key, value in dict(forbidden_boundary_values or {}).items()
            if isinstance(key, str)
        }
    )
    return values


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
    authoring_handoff: AuthoringProcessHandoff,
    context: dict[str, object] | None = None,
    forbidden_boundary_values: Mapping[str, object] | None = None,
    agent_reference_root: str | Path | None = None,
    agent_turn: AgentTurn | None = None,
    build_prompt: str = AUTONOMOUS_BUILD_PROMPT,
    max_draft_bytes: int | None = None,
) -> dict[str, object]:
    """Author and validate one workflow-owned package candidate.

    The workflow allocates/freezes the target before this function. The host
    validator must execute the authoritative static and rollback lifecycle pass;
    this function never trusts a digest or manifest supplied by the model.
    """

    package_id = _positive_package_id(target_package_id)
    if operation not in {"create", "reuse", "repair"}:
        raise AgentGenerationError(f"unsupported package operation: {operation!r}")
    if not isinstance(authoring_handoff, AuthoringProcessHandoff):
        raise AgentGenerationError("authoring process handoff is required")
    if authoring_handoff.package_id != package_id:
        raise AgentGenerationError(
            "authoring process handoff differs from target package"
        )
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

    provider = resolve_cli_provider_name()
    folder_key = f"package-{package_id}"
    run = _WorkflowWorkspaceRun(
        run_root,
        run_id,
        repo_root=repo_root,
        workspace=candidate_workspace,
        folder_key=folder_key,
    ).ensure_dirs()
    if agent_turn is None and provider == "codex":
        scrub_stale_site_ai_codex_homes(run.root.parent)

    reference_root = Path(
        agent_reference_root
        if agent_reference_root is not None
        else run.root / "reference"
    ).expanduser().resolve(strict=False)
    if reference_root.exists() and not reference_root.is_dir():
        raise AgentGenerationError("agent reference root is not a directory")

    from webarchiver.site_ai.agent_reference import (
        build_agent_reference_tree,
        validate_agent_reference_tree,
    )

    visibility_values = _model_visibility_inputs(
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
        if not reference_root.exists() or not any(reference_root.iterdir()):
            build_agent_reference_tree(
                repo_root,
                reference_root,
                forbidden_literals=forbidden_literals,
            )
        validate_agent_reference_tree(
            reference_root,
            forbidden_literals=forbidden_literals,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        raise AgentGenerationError(
            "agent reference root failed the current public profile validation"
        ) from exc

    expected_request = FolderRequest(
        choice=operation,
        target_package_id=package_id,
    )

    def validate_target(request: FolderRequest) -> ResolvedTarget:
        if request != expected_request:
            raise AgentGenerationError("authoring target changed after workflow freeze")
        return ResolvedTarget(
            folder_key=folder_key,
            source_dir=None,
            target_package_id=package_id,
        )

    isolated_home: Path | None = None
    model_workspace: Path | None = None
    try:
        if agent_turn is None:
            agent_turn = _resolve_agent_turn_for_run(provider)
            if provider == "codex":
                runtime = prepare_site_ai_codex_runtime()
                isolated_home = runtime["codex_home"]
                model_workspace = runtime["workspace"]
                run.append_supervisor_event(
                    {"event": "anonymous_codex_runtime", "session_root": str(runtime["session_root"])}
                )
                agent_turn = partial(
                    agent_turn,
                    codex_home=isolated_home,
                    anonymous_cli_runtime=True,
                )

        supervisor = SiteAiAgentSupervisor(
            run=run,
            repo_root=repo_root,
            reference_root=reference_root,
            apex_domain_id=apex.id,
            apex_hostname=apex.apex_hostname,
            authoring_mcp_env=authoring_mcp_env,
            authoring_handoff=authoring_handoff,
            agent_turn=agent_turn,
            validate_target=validate_target,
            provider=provider,
            model_workspace=model_workspace,
            max_draft_bytes=max_draft_bytes,
        )
        allowed_literals: list[object] = [apex.apex_hostname]
        allowed_literals.extend(
            value
            for value in dict(context or {}).get("entry_urls", ())
            if isinstance(value, str)
        )

        def validate_finish(lease: Any, _envelope: Any) -> dict[str, object]:
            audit = audit_model_visible_tree(
                lease.draft_root,
                forbidden_values=forbidden,
                allowed_literals=allowed_literals,
            )
            supervisor.run.append_supervisor_event(
                {"event": "model_visible_leakage_audit", "source": "draft", **audit}
            )
            if audit["passed"] is not True:
                raise AgentGenerationError(
                    "model-visible leakage blocked in candidate source"
                )
            report = dict(validate_candidate(Path(lease.draft_root)))
            if report.get("status") != "ok":
                error = AgentGenerationError("candidate validation did not succeed")
                error.report = report  # type: ignore[attr-defined]
                raise error
            report["model_visible_leakage_audit"] = audit
            return report

        effective_prompt = (
            CLAUDE_AUTONOMOUS_BUILD_PROMPT
            if provider == "claude" and build_prompt is AUTONOMOUS_BUILD_PROMPT
            else build_prompt
        )
        prompt, target_context = _autonomous_prompt_and_context(
            apex=apex,
            base_prompt=effective_prompt,
            context=context,
            target_package_id=package_id,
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
        outcome = drive_autonomous_session(
            supervisor,
            prompt=prompt,
            target=expected_request,
            context=target_context,
            validate_finish=validate_finish,
            session_timeout_seconds=_autonomous_session_timeout_seconds(),
        )
        return _complete_agent_generation_result(
            supervisor=supervisor,
            outcome=outcome,
            provider_name=provider,
            operation=operation,
        )
    except SupervisorStateError as exc:
        raise AgentGenerationError(str(exc)) from exc
    finally:
        if isolated_home is not None:
            primary_error = sys.exception()
            try:
                cleanup_site_ai_codex_home(isolated_home)
            except Exception as cleanup_error:
                if primary_error is None:
                    raise
                _LOGGER.error(
                    "isolated Codex home cleanup failed while preserving the primary generation error; error_kind=%s",
                    type(cleanup_error).__name__,
                )


def _complete_agent_generation_result(
    *,
    supervisor: SiteAiAgentSupervisor,
    outcome: Any,
    provider_name: str,
    operation: PackageOperation,
) -> dict[str, object]:
    lease = outcome.lease
    if outcome.envelope.action == "refuse":
        return {
            "status": "refused",
            "target_package_id": lease.target_package_id,
            "operation": operation,
            "reason": outcome.envelope.reason,
            "candidate_discarded": not Path(lease.draft_root).exists(),
            "agent": _agent_metrics(provider_name, supervisor),
        }
    return {
        "status": "candidate_ready",
        "target_package_id": lease.target_package_id,
        "operation": operation,
        "candidate_dir": lease.draft_root,
        "validation": outcome.validation_report,
        "agent": _agent_metrics(provider_name, supervisor),
    }


def _agent_metrics(
    provider: str,
    supervisor: SiteAiAgentSupervisor,
) -> dict[str, object]:
    normalized = [dict(turn) for turn in supervisor.turn_metrics]
    usage: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    events: Counter[str] = Counter()
    visibility: list[dict[str, object]] = []
    stream_budgets: list[dict[str, object]] = []
    for turn in normalized:
        for source, counter in (
            (turn.get("usage"), usage),
            (turn.get("tool_name_counts"), tools),
            (turn.get("tool_error_name_counts"), tool_errors),
            (turn.get("event_type_counts"), events),
        ):
            if isinstance(source, Mapping):
                for key, value in source.items():
                    if isinstance(value, int) and not isinstance(value, bool):
                        counter[str(key)] += value
        if isinstance(turn.get("model_visible_leakage_audit"), dict):
            visibility.append(turn["model_visible_leakage_audit"])
        if isinstance(turn.get("stream_budget"), dict):
            stream_budgets.append(turn["stream_budget"])
    budget_exhausted = any(
        item.get("exhausted") is True for item in stream_budgets
    ) or any(turn.get("budget_exhausted") is True for turn in normalized)
    return {
        "profile": "webarchiver-site-ai-agent-metrics-v3",
        "prompt_profile": PROMPT_PROFILE,
        "run_id": supervisor.run.run_id,
        "run_root": str(supervisor.run.root),
        "provider": provider,
        "budget_exhausted": budget_exhausted,
        "inconclusive": budget_exhausted,
        "model_invoked": any(_turn_shows_model_invocation(turn) for turn in normalized),
        "turn_count": len(normalized),
        "prompt_chars": sum(int(turn.get("prompt_chars") or 0) for turn in normalized),
        "elapsed_seconds": sum(float(turn.get("elapsed_seconds") or 0.0) for turn in normalized),
        "event_type_counts": dict(sorted(events.items())),
        "tool_call_count": sum(int(turn.get("tool_call_count") or 0) for turn in normalized),
        "tool_name_counts": dict(sorted(tools.items())),
        "tool_error_name_counts": dict(sorted(tool_errors.items())),
        "model_visible_leakage_audit": merge_model_visibility_audits(*visibility),
        "usage": {
            **{key: int(usage[key]) for key in sorted(usage) if key != "total_tokens"},
            "total_tokens": int(usage["input_tokens"] + usage["output_tokens"]),
        },
        "turns": normalized,
    }


def _turn_shows_model_invocation(turn: Mapping[str, object]) -> bool:
    if turn.get("model_invoked") is True or int(turn.get("final_message_bytes") or 0) > 0:
        return True
    usage = turn.get("usage")
    if isinstance(usage, Mapping) and (
        int(usage.get("input_tokens") or 0) > 0
        or int(usage.get("output_tokens") or 0) > 0
    ):
        return True
    event_types = turn.get("event_type_counts")
    return isinstance(event_types, Mapping) and (
        int(event_types.get("turn.started") or 0) > 0
        or int(event_types.get("turn.completed") or 0) > 0
    )


__all__ = [
    "AUTONOMOUS_SESSION_TIMEOUT_ENV",
    "AgentGenerationError",
    "AgentTargetSelection",
    "CandidateValidator",
    "PackageOperation",
    "TARGET_SELECTION_OUTPUT_SCHEMA",
    "resolve_agent_turn",
    "resolve_cli_provider_name",
    "run_agent_generation",
    "run_agent_target_selection",
]
