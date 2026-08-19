"""Fresh/resume Codex turn orchestration and protocol recovery."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from aichiver.runtime_safety import sqlalchemy_cext_disabled_env
import aichiver.site_ai.authoring.agents.codex.errors as errors
import aichiver.site_ai.authoring.agents.codex.home as home
import aichiver.site_ai.authoring.agents.codex.native_runtime as native_runtime
import aichiver.site_ai.authoring.agents.codex.permissions as permissions
import aichiver.site_ai.authoring.agents.codex.policy as policy
import aichiver.site_ai.authoring.agents.codex.provider as provider
import aichiver.site_ai.authoring.agents.codex.stream_budget as stream_budget
import aichiver.site_ai.authoring.agents.codex.telemetry as telemetry
from aichiver.site_ai.authoring.agents.lease import parse_control_envelope_json
from aichiver.site_ai.authoring.agents.supervisor import AgentTurnResult
from aichiver.site_ai.authoring.mcp.runtime import (
    site_ai_mcp_pythonpath,
    validated_site_ai_mcp_runtime_root,
)
from aichiver.site_ai.authoring.process.tree import run_process_tree
from aichiver.site_ai.authoring.visibility.codex_rollout import (
    audit_codex_jsonl_model_visible_output,
    audit_codex_rollout,
)
from aichiver.site_ai.authoring.visibility.credentials import (
    model_boundary_forbidden_values,
)
from aichiver.site_ai.authoring.visibility.scan import (
    audit_model_visible_value,
)
from aichiver.site_ai.authoring.visibility.aggregate import (
    ModelVisibleLeakageError,
    merge_model_visibility_audits,
)
from aichiver.site_ai.package.asset_lock import AuthoringProcessHandoff

_PROVIDER_CONTINUE_ACTION = "continue"


def codex_agent_turn(
    *,
    phase: str,
    sandbox: str,
    cwd: str | Path,
    resume_session: str | None,
    prompt: str,
    output_schema: dict[str, Any],
    model: str | None = None,
    reasoning_effort: str | None = None,
    profile: str | None = None,
    codex_home: str | Path | None = None,
    anonymous_cli_runtime: bool = False,
    config_overrides: list[str] | None = None,
    add_dirs: list[str] | None = None,
    mcp_env: dict[str, str] | None = None,
    mcp_runtime_root: str | Path | None = None,
    mcp_runtime_sha256: str | None = None,
    timeout: float | None = None,
    deadline_monotonic: float | None = None,
    allow_incomplete_resume: bool = False,
    incomplete_resume_limit: int | None = None,
    authoring_handoff: AuthoringProcessHandoff | None = None,
    authoring_cgroup_root: str | Path | None = None,
    validation_revision: bool = False,
    host_only_forbidden_values: Mapping[str, object] | None = None,
) -> AgentTurnResult:
    if phase != "build":
        raise errors.CodexAgentTurnError("site-ai Codex phase must be exactly 'build'")
    if type(anonymous_cli_runtime) is not bool:
        raise errors.CodexAgentTurnError("anonymous_cli_runtime must be bool")
    if type(validation_revision) is not bool:
        raise errors.CodexAgentTurnError("validation_revision must be bool")
    if host_only_forbidden_values is not None and not isinstance(
        host_only_forbidden_values,
        Mapping,
    ):
        raise errors.CodexAgentTurnError(
            "host-only model-boundary inventory must be a mapping"
        )
    if (authoring_handoff is None) != (authoring_cgroup_root is None):
        raise errors.CodexAgentTurnError(
            "authoring handoff and host-only cgroup root must be supplied together"
        )
    resolved_authoring_cgroup_root: Path | None = None
    if authoring_cgroup_root is not None:
        resolved_authoring_cgroup_root = Path(authoring_cgroup_root).expanduser()
        if not resolved_authoring_cgroup_root.is_absolute():
            raise errors.CodexAgentTurnError("authoring cgroup root must be absolute")
    _reject_phase_field(output_schema)
    if add_dirs:
        raise errors.CodexAgentTurnError(
            "site-ai Codex additional workspace roots are forbidden"
        )
    if profile is not None and profile.strip():
        raise errors.CodexAgentTurnError(
            "site-ai Codex config profiles are forbidden; provider config is run-isolated"
        )
    if mcp_env and not anonymous_cli_runtime:
        raise errors.CodexAgentTurnError(
            "site-AI authoring MCP requires the anonymous CLI runtime"
        )
    raw_isolated_home = (
        os.fspath(codex_home)
        if codex_home is not None
        else os.environ.get(home.SITE_AI_CODEX_HOME_ENV, "").strip()
    )
    if not raw_isolated_home:
        raise errors.CodexAgentTurnError("site-ai isolated Codex home is required")
    isolated_home = Path(raw_isolated_home).expanduser()
    if not isolated_home.is_absolute():
        raise errors.CodexAgentTurnError(
            "site-ai isolated Codex home path must be absolute"
        )
    workspace = Path(cwd).expanduser().resolve(strict=True)
    runtime_root: Path | None = None
    runtime_sha256: str | None = None
    if mcp_runtime_root is not None:
        runtime_root = Path(mcp_runtime_root).expanduser()
        if not runtime_root.is_absolute() or runtime_root.is_symlink():
            raise errors.CodexAgentTurnError(
                "site-AI MCP runtime source root must be an absolute plain directory"
            )
        runtime_sha256 = str(mcp_runtime_sha256 or "").strip()
        if re.fullmatch(r"[0-9a-f]{64}", runtime_sha256) is None:
            raise errors.CodexAgentTurnError(
                "site-AI MCP runtime source digest is invalid"
            )
        try:
            runtime_root = validated_site_ai_mcp_runtime_root(
                runtime_root,
                runtime_source_sha256=runtime_sha256,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise errors.CodexAgentTurnError(
                "site-AI MCP runtime source snapshot is unavailable or invalid"
            ) from exc
        if home._paths_overlap(workspace, runtime_root):
            raise errors.CodexAgentTurnError(
                "site-AI MCP runtime source snapshot must be outside the agent workspace"
            )
    elif mcp_runtime_sha256 is not None:
        raise errors.CodexAgentTurnError(
            "site-AI MCP runtime digest requires its source snapshot"
        )
    if anonymous_cli_runtime and mcp_env and runtime_root is None:
        raise errors.CodexAgentTurnError(
            "site-AI anonymous MCP runtime source snapshot is required"
        )
    resolved_isolated_home = isolated_home.resolve(strict=False)
    if home._paths_overlap(workspace, resolved_isolated_home):
        raise errors.CodexAgentTurnError(
            "site-ai isolated Codex home must be outside the agent workspace"
        )
    anonymous_cli_literals = (
        native_runtime._anonymous_cli_path_literals(workspace, resolved_isolated_home)
        if anonymous_cli_runtime
        else ()
    )
    home_audit = home.prepare_site_ai_codex_home(resolved_isolated_home)
    native_helper = native_runtime._resolve_native_codex_helper()
    native_executable = "codex"
    if anonymous_cli_runtime:
        native_helper, native_root = (
            native_runtime._prepare_anonymous_codex_native_runtime(
                resolved_isolated_home,
                native_helper,
            )
        )
        native_executable = str(native_helper)
        anonymous_cli_literals = (*anonymous_cli_literals, str(native_root))
    model_policy = policy._validated_model_policy(model, reasoning_effort)
    effective_model = str(model_policy["model"])
    effective_reasoning_effort = str(model_policy["reasoning_effort"])
    model_audit = {
        "model": effective_model,
        "reasoning_effort": effective_reasoning_effort,
        "reasoning_effort_selection_source": str(
            model_policy["reasoning_effort_selection_source"]
        ),
        "model_selection_source": str(model_policy["selection_source"]),
        "model_policy": model_policy,
        "anonymous_cli_runtime": anonymous_cli_runtime,
        "mcp_runtime_source_pinned": runtime_root is not None,
        "mcp_runtime_source_sha256": runtime_sha256,
    }
    effective_profile = None
    effective_timeout = policy._resolve_turn_timeout(timeout)
    stream_configuration = stream_budget._validated_stream_budget()
    time_only_generation = (
        stream_configuration.get("enforcement_mode") == "telemetry_only"
    )
    stream_watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_configuration,
        codex_home=resolved_isolated_home,
    )
    if deadline_monotonic is not None:
        if isinstance(deadline_monotonic, bool):
            raise errors.CodexAgentTurnError(
                "deadline_monotonic must be a finite monotonic timestamp"
            )
        try:
            shared_deadline = float(deadline_monotonic)
        except (TypeError, ValueError) as exc:
            raise errors.CodexAgentTurnError(
                "deadline_monotonic must be a finite monotonic timestamp"
            ) from exc
        if not math.isfinite(shared_deadline):
            raise errors.CodexAgentTurnError(
                "deadline_monotonic must be a finite monotonic timestamp"
            )
    else:
        shared_deadline = None
    effective_incomplete_resume_limit = (
        policy._resolve_incomplete_resume_limit(incomplete_resume_limit)
        if allow_incomplete_resume
        else 0
    )
    if time_only_generation and allow_incomplete_resume:
        effective_incomplete_resume_limit = None
    effective_protocol_recovery_limit = (
        None if time_only_generation else policy.SITE_AI_CODEX_PROTOCOL_RECOVERY_LIMIT
    )
    effective_invalid_envelope_recovery_limit = (
        None
        if time_only_generation
        else policy.SITE_AI_CODEX_INVALID_ENVELOPE_RECOVERY_LIMIT
    )
    effective_mcp_startup_retry_limit = (
        None if time_only_generation else policy.SITE_AI_CODEX_MCP_STARTUP_RETRY_LIMIT
    )
    model_audit.update(
        {
            "generation_budget_profile": stream_configuration.get(
                "generation_budget_profile"
            ),
            "stream_enforcement_mode": stream_configuration.get("enforcement_mode"),
            "protocol_recovery_limit": effective_protocol_recovery_limit,
            "invalid_envelope_recovery_limit": (
                effective_invalid_envelope_recovery_limit
            ),
            "mcp_startup_retry_limit": effective_mcp_startup_retry_limit,
        }
    )
    provider_output_schema = _provider_output_schema(
        output_schema=output_schema,
        allow_incomplete_resume=allow_incomplete_resume,
    )
    overrides = list(
        config_overrides
        if config_overrides is not None
        else policy.codex_config_overrides()
    )
    policy.validate_site_ai_codex_config_overrides(overrides)
    rtk_path = (
        None
        if anonymous_cli_runtime
        else native_runtime._resolve_site_ai_codex_rtk_path()
    )
    permission_flags, permission_audit = permissions._site_ai_codex_permission_flags(
        sandbox=sandbox,
        native_helper=native_helper,
        rtk_path=rtk_path,
        discover_rtk=False,
    )
    capability_profile = "bounded_repair" if validation_revision else "fresh_authoring"
    capability = permissions._site_ai_codex_capability_descriptor(capability_profile)
    web_search_mode = permissions._site_ai_codex_web_search_mode(
        validation_revision=validation_revision
    )
    model_audit.update(permission_audit)
    model_audit.update(
        {
            "validation_revision_capability_profile": capability_profile,
            "web_search_enabled": web_search_mode != "disabled",
            "web_search_mode": web_search_mode,
            "apps_enabled": False,
            "apps_open_world_enabled": False,
        }
    )
    model_audit.update(
        {
            "native_tool_guard_enabled": True,
            "native_tool_guard_profile": permissions.SITE_AI_CODEX_TOOL_GUARD_PROFILE,
            "native_tool_guard_mode": capability["guard_mode"],
            "native_tool_guard_allowed_local_tools": list(capability["local_tools"]),
            "native_tool_guard_mcp_tools": list(capability["mcp_tools"]),
            "native_tool_guard_allowed_prefixes": list(capability["tool_prefixes"]),
            "native_tool_guard_hook_sources_isolated": True,
            "native_tool_guard_trust_bypass_scoped": True,
        }
    )
    model_audit.update(home_audit)
    effective_mcp_env = (
        sqlalchemy_cext_disabled_env(permissions._authoring_mcp_env(mcp_env))
        if mcp_env
        else None
    )
    if effective_mcp_env is not None:
        # Every MCP entry point, including direct diagnostics, must resolve
        # this checkout from an anonymous CLI cwd. Never trust a relative
        # inherited PYTHONPATH such as ``src:.`` for the broker process.
        effective_mcp_env["PYTHONPATH"] = site_ai_mcp_pythonpath(
            scripts_root=effective_mcp_env.get("AICHIVER_SCRIPTS_ROOT"),
            runtime_source_root=runtime_root,
        )
    # Codex discovers user skills from ``~/.agents/skills`` independently of
    # CODEX_HOME. Every Site-AI turn therefore receives a run-scoped HOME as
    # well as CODEX_HOME. The shared builder starts from an explicit allowlist;
    # shell exclusions below are defense in depth rather than the secret
    # boundary.
    run_env = provider.build_site_ai_codex_subprocess_env(
        codex_home=resolved_isolated_home,
        home=resolved_isolated_home.parent,
        mcp_env=effective_mcp_env,
    )
    isolated_credential_environment = {
        f"CODEX_ISOLATED_CREDENTIAL_{index}": value
        for index, value in enumerate(
            provider._isolated_codex_credential_values(
                resolved_isolated_home,
                environment=run_env,
            ),
            start=1,
        )
    }
    model_visibility_forbidden = model_boundary_forbidden_values(
        run_env,
        effective_mcp_env,
        isolated_credential_environment,
        # Keep the source user's skills root out of the model boundary even
        # though the isolated child HOME above is anonymous. This catches
        # bootstrap metadata that accidentally names the host ``~/.agents``.
        {"AICHIVER_SOURCE_USER_AGENTS_PATH": str(Path.home() / ".agents")},
        (
            {
                "AICHIVER_SITE_AI_AUTHORING_CGROUP_ROOT": str(
                    resolved_authoring_cgroup_root
                )
            }
            if resolved_authoring_cgroup_root is not None
            else {}
        ),
        host_only_forbidden_values or {},
    )
    # Only host-validated anonymous/native/RTK paths may receive the narrow
    # code-owned path exemption. Target apex and subject values are model data,
    # not path authority, even when their text happens to look absolute.
    allowed_model_literals = anonymous_cli_literals + (
        (str(rtk_path),) if rtk_path is not None else ()
    )
    prompt_visibility_audit = audit_model_visible_value(
        prompt,
        forbidden_values=model_visibility_forbidden,
        allowed_literals=allowed_model_literals,
    )
    model_audit["model_visible_prompt_audit"] = prompt_visibility_audit
    if prompt_visibility_audit["passed"] is not True:
        failure = ModelVisibleLeakageError(
            "prompt",
            prompt_visibility_audit,
        )
        raise errors.CodexAgentTurnError(
            str(failure),
            metrics={
                "profile": "aichiver-codex-turn-v3",
                **model_audit,
                "model_invoked": False,
                "model_visible_leakage_audit": prompt_visibility_audit,
            },
        ) from failure
    zero_usage_baseline = {key: 0 for key in telemetry._CODEX_USAGE_COMPONENTS}
    resume_usage_baseline = (
        telemetry.codex_session_token_usage(
            resume_session,
            codex_home=run_env.get("CODEX_HOME"),
        )
        if resume_session
        else zero_usage_baseline
    )
    attempts: list[dict[str, object]] = []
    session_id = resume_session
    continuation_stop_reason = "pending" if allow_incomplete_resume else "not_enabled"
    usage_session_groups: dict[str, int] = {}
    # ``timeout`` is a total adapter-turn budget, not a fresh allowance for
    # every strict-config retry or same-session continuation.  When the
    # supervisor supplies its absolute deadline, all adapter invocations and
    # validation resumes share exactly that same monotonic boundary.
    adapter_deadline = shared_deadline
    timeout_deadline: float | None = None

    def remaining_attempt_timeout() -> float | None:
        nonlocal adapter_deadline, timeout_deadline
        now = time.monotonic()
        first_timeout_attempt = False
        if effective_timeout is not None and timeout_deadline is None:
            first_timeout_attempt = True
            timeout_deadline = now + effective_timeout
            adapter_deadline = (
                min(adapter_deadline, timeout_deadline)
                if adapter_deadline is not None
                else timeout_deadline
            )
            if shared_deadline is None:
                # Preserve the exact configured value for the first
                # timeout-only call; later calls use the shared deadline.
                return effective_timeout
        if adapter_deadline is None:
            return None
        if first_timeout_attempt and timeout_deadline == adapter_deadline:
            return effective_timeout
        remaining = max(0.0, adapter_deadline - now)
        return remaining

    def attach_deadline_metrics(metrics: dict[str, object]) -> None:
        metrics["timeout_scope"] = (
            "shared_autonomous_session_deadline"
            if shared_deadline is not None
            else "adapter_total" if effective_timeout is not None else "unlimited"
        )
        metrics["deadline_exhausted"] = bool(
            adapter_deadline is not None and time.monotonic() >= adapter_deadline
        )
        metrics["deadline_remaining_seconds"] = (
            round(max(0.0, adapter_deadline - time.monotonic()), 6)
            if adapter_deadline is not None
            else None
        )

    def attach_session_usage(
        attempt_metrics: dict[str, object],
        usage_session_id: str | None,
        *,
        force: bool,
    ) -> None:
        if not usage_session_id:
            return
        group = usage_session_groups.setdefault(
            usage_session_id,
            len(usage_session_groups) + 1,
        )
        attempt_metrics["_usage_session_group"] = group
        raw_usage = attempt_metrics.get("usage")

        def apply_cumulative_usage(
            cumulative: Mapping[str, object],
            *,
            source: str,
        ) -> None:
            baseline: Mapping[str, object] | None
            if resume_session is None:
                baseline = zero_usage_baseline
            elif str(usage_session_id).casefold() == str(resume_session).casefold():
                baseline = resume_usage_baseline
            else:
                baseline = None
            delta = (
                telemetry._cumulative_usage_delta(cumulative, baseline)
                if baseline is not None
                else None
            )
            attempt_metrics["usage_baseline_available"] = baseline is not None
            attempt_metrics["usage_accounting_complete"] = delta is not None
            attempt_metrics["usage"] = delta or {}
            attempt_metrics["usage_source"] = source
            attempt_metrics["usage_scope"] = "session_cumulative"

        observed_total = (
            int(raw_usage.get("total_tokens") or 0)
            if isinstance(raw_usage, dict)
            else 0
        )
        if not force and observed_total > 0:
            if attempt_metrics.get("usage_scope") == "session_cumulative":
                apply_cumulative_usage(raw_usage, source="provider_stream")
            else:
                attempt_metrics["usage_accounting_complete"] = True
            return
        recovered_usage = telemetry.codex_session_token_usage(
            usage_session_id,
            codex_home=run_env.get("CODEX_HOME"),
        )
        if recovered_usage is not None:
            apply_cumulative_usage(
                recovered_usage,
                source="host_session_rollout",
            )
            return
        if (
            isinstance(raw_usage, Mapping)
            and attempt_metrics.get("usage_scope") == "session_cumulative"
        ):
            apply_cumulative_usage(raw_usage, source="provider_stream")
            return
        attempt_metrics["usage_accounting_complete"] = (
            isinstance(raw_usage, Mapping)
            and attempt_metrics.get("usage_scope") == "stream_incremental"
        )

    def assert_runtime_binding(stage: str) -> None:
        if runtime_root is None or runtime_sha256 is None:
            return
        try:
            validated_site_ai_mcp_runtime_root(
                runtime_root,
                runtime_source_sha256=runtime_sha256,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            try:
                integrity_final = (
                    out_path.read_text(encoding="utf-8") if out_path.exists() else ""
                )
            except (OSError, UnicodeError):
                integrity_final = ""
            integrity_metrics = telemetry._codex_turn_metrics(
                model_audit=model_audit,
                prompt=prompt,
                output_schema=provider_output_schema,
                final=integrity_final,
                effective_model=effective_model,
                effective_reasoning_effort=effective_reasoning_effort,
                effective_profile=effective_profile,
                overrides=overrides,
                effective_mcp_env=effective_mcp_env,
                sandbox=sandbox,
                effective_timeout=effective_timeout,
                same_session_continuation_limit=effective_incomplete_resume_limit,
                same_session_continuation_stop_reason="runtime_integrity_failure",
                protocol_recovery_count=0,
                invalid_envelope_recovery_count=0,
                attempts=attempts,
            )
            integrity_metrics.update(
                {
                    "mcp_runtime_integrity_failure": True,
                    "mcp_runtime_integrity_failure_stage": stage,
                    "stop_reason": "mcp_runtime_integrity_failure",
                    "evaluation_classification": "failed",
                    "quality_failure": False,
                }
            )
            attach_deadline_metrics(integrity_metrics)
            raise errors.CodexAgentTurnError(
                "site-AI MCP runtime source snapshot changed during the turn",
                metrics=integrity_metrics,
            ) from exc

    def run_attempt(
        kind: str,
        attempt_argv: list[str],
        *,
        attempt_prompt: str = prompt,
    ) -> Any:
        nonlocal session_id
        # Every CLI attempt shares this output path. Clear it before launch so
        # a resumed attempt cannot accept an envelope left by a failure.
        out_path.unlink(missing_ok=True)
        started = time.perf_counter()
        assert_runtime_binding("before_spawn")
        attempt_timeout = remaining_attempt_timeout()
        session_store_before = telemetry._codex_session_store_snapshot(
            run_env.get("CODEX_HOME")
        )

        def attach_session_store_evidence(
            attempt_metrics: dict[str, object],
        ) -> None:
            session_store_after = telemetry._codex_session_store_snapshot(
                run_env.get("CODEX_HOME")
            )
            scan_complete = (
                session_store_before is not None and session_store_after is not None
            )
            attempt_metrics.update(
                {
                    "codex_session_store_scan_complete": scan_complete,
                    "codex_session_store_changed": (
                        session_store_before != session_store_after
                    ),
                    "codex_session_store_file_count_before": (
                        len(session_store_before)
                        if session_store_before is not None
                        else None
                    ),
                    "codex_session_store_file_count_after": (
                        len(session_store_after)
                        if session_store_after is not None
                        else None
                    ),
                }
            )

        try:
            if attempt_timeout is not None and attempt_timeout <= 0:
                raise subprocess.TimeoutExpired(
                    attempt_argv,
                    attempt_timeout,
                    output="",
                    stderr="",
                )
            stream_watchdog.begin_attempt(session_id)
            run_kwargs: dict[str, object] = {
                "input": attempt_prompt,
                "timeout": attempt_timeout,
                "env": run_env,
                "cwd": str(cwd),
            }
            if authoring_handoff is not None:
                run_kwargs["authoring_handoff"] = authoring_handoff
                run_kwargs["authoring_cgroup_root"] = resolved_authoring_cgroup_root
            stream_watchdog.mark_observer_attached()
            run_kwargs["stdout_line_observer"] = stream_watchdog.observe
            proc = run_process_tree(attempt_argv, **run_kwargs)
            # Catch a final token_count appended after the last stdout item but
            # before the CLI process exits.
            stream_watchdog.refresh()
        except errors._CodexStreamProgressTimeout as exc:
            partial_stdout = telemetry._subprocess_text(getattr(exc, "output", ""))
            partial_stderr = telemetry._subprocess_text(getattr(exc, "stderr", ""))
            observed_session_id = telemetry.session_id_from_events(partial_stdout)
            session_identity_mismatch = False
            if observed_session_id:
                if session_id is None:
                    session_id = observed_session_id
                elif observed_session_id != session_id:
                    session_identity_mismatch = True
            stream_watchdog.reconcile_terminated_attempt(
                observed_session_id or session_id
            )
            stream_watchdog.checkpoint()
            stall_attempt = {
                "kind": kind,
                "returncode": None,
                "elapsed_seconds": time.perf_counter() - started,
                **telemetry._stderr_telemetry(partial_stderr),
                **telemetry.parse_codex_jsonl_telemetry(
                    partial_stdout,
                    reference_root=cwd,
                ),
                "timeout_seconds": attempt_timeout,
                "provider_stall": True,
                "progress_timeout_stage": exc.stage,
                "progress_timeout_seconds": exc.timeout_seconds,
                "stream_budget": stream_watchdog.snapshot(),
            }
            if session_identity_mismatch:
                stall_attempt["session_identity_mismatch"] = True
            attach_session_usage(
                stall_attempt,
                observed_session_id or session_id,
                force=True,
            )
            stall_attempt["model_visible_leakage_audit"] = (
                merge_model_visibility_audits(
                    audit_codex_jsonl_model_visible_output(
                        partial_stdout,
                        forbidden_values=model_visibility_forbidden,
                        allowed_literals=allowed_model_literals,
                    ),
                    audit_codex_rollout(
                        run_env.get("CODEX_HOME"),
                        observed_session_id or session_id,
                        forbidden_values=model_visibility_forbidden,
                        allowed_literals=allowed_model_literals,
                    ),
                )
            )
            attach_session_store_evidence(stall_attempt)
            attempts.append(stall_attempt)
            stall_metrics = telemetry._codex_turn_metrics(
                model_audit=model_audit,
                prompt=prompt,
                output_schema=provider_output_schema,
                final="",
                effective_model=effective_model,
                effective_reasoning_effort=effective_reasoning_effort,
                effective_profile=effective_profile,
                overrides=overrides,
                effective_mcp_env=effective_mcp_env,
                sandbox=sandbox,
                effective_timeout=effective_timeout,
                same_session_continuation_limit=effective_incomplete_resume_limit,
                same_session_continuation_stop_reason="provider_stall",
                protocol_recovery_count=0,
                invalid_envelope_recovery_count=0,
                attempts=attempts,
            )
            stall_metrics.update(
                {
                    "timed_out": True,
                    "inconclusive": True,
                    "quality_failure": False,
                    "provider_stall": True,
                    "progress_timeout_stage": exc.stage,
                    "progress_timeout_seconds": exc.timeout_seconds,
                    "stop_reason": "provider_stall",
                    "evaluation_classification": "inconclusive",
                    "stream_budget": stream_watchdog.snapshot(),
                }
            )
            attach_deadline_metrics(stall_metrics)
            stall_leakage = stall_metrics.get("model_visible_leakage_audit")
            if (
                isinstance(stall_leakage, dict)
                and stall_leakage.get("passed") is not True
            ):
                failure = ModelVisibleLeakageError(
                    "rollout_jsonl",
                    stall_leakage,
                )
                raise errors.CodexAgentTurnError(
                    str(failure),
                    metrics=stall_metrics,
                    timed_out=True,
                    inconclusive=True,
                ) from failure
            assert_runtime_binding("after_spawn")
            stage_text = (
                "before first substantive model progress"
                if exc.stage == "first_progress"
                else "after substantive model progress"
            )
            raise errors.CodexAgentTurnError(
                f"codex agent turn provider stalled {stage_text}",
                metrics=stall_metrics,
                timed_out=True,
                inconclusive=True,
            ) from exc
        except errors._CodexStreamBudgetExceeded as exc:
            partial_stdout = telemetry._subprocess_text(getattr(exc, "output", ""))
            partial_stderr = telemetry._subprocess_text(getattr(exc, "stderr", ""))
            observed_session_id = telemetry.session_id_from_events(partial_stdout)
            session_identity_mismatch = False
            if observed_session_id:
                if session_id is None:
                    session_id = observed_session_id
                elif observed_session_id != session_id:
                    session_identity_mismatch = True
            stream_watchdog.reconcile_terminated_attempt(
                observed_session_id or session_id
            )
            stream_watchdog.checkpoint()
            budget_attempt = {
                "kind": kind,
                "returncode": None,
                "elapsed_seconds": time.perf_counter() - started,
                **telemetry._stderr_telemetry(partial_stderr),
                **telemetry.parse_codex_jsonl_telemetry(
                    partial_stdout,
                    reference_root=cwd,
                ),
            }
            budget_attempt["timeout_seconds"] = attempt_timeout
            budget_attempt["budget_exhausted"] = True
            budget_attempt["inconclusive"] = True
            budget_attempt["stream_budget"] = stream_watchdog.snapshot()
            if session_identity_mismatch:
                budget_attempt["session_identity_mismatch"] = True
            attach_session_usage(
                budget_attempt,
                observed_session_id or session_id,
                force=True,
            )
            budget_attempt["model_visible_leakage_audit"] = (
                merge_model_visibility_audits(
                    audit_codex_jsonl_model_visible_output(
                        partial_stdout,
                        forbidden_values=model_visibility_forbidden,
                        allowed_literals=allowed_model_literals,
                    ),
                    audit_codex_rollout(
                        run_env.get("CODEX_HOME"),
                        observed_session_id or session_id,
                        forbidden_values=model_visibility_forbidden,
                        allowed_literals=allowed_model_literals,
                    ),
                )
            )
            attach_session_store_evidence(budget_attempt)
            attempts.append(budget_attempt)
            budget_metrics = telemetry._codex_turn_metrics(
                model_audit=model_audit,
                prompt=prompt,
                output_schema=provider_output_schema,
                final="",
                effective_model=effective_model,
                effective_reasoning_effort=effective_reasoning_effort,
                effective_profile=effective_profile,
                overrides=overrides,
                effective_mcp_env=effective_mcp_env,
                sandbox=sandbox,
                effective_timeout=effective_timeout,
                same_session_continuation_limit=effective_incomplete_resume_limit,
                same_session_continuation_stop_reason="budget_exhausted",
                protocol_recovery_count=0,
                invalid_envelope_recovery_count=0,
                attempts=attempts,
            )
            budget_metrics.update(
                {
                    "budget_exhausted": True,
                    "inconclusive": True,
                    "evaluation_classification": "inconclusive",
                    "quality_failure": False,
                    "stop_reason": "budget_exhausted",
                    "stream_budget": stream_watchdog.snapshot(),
                }
            )
            attach_deadline_metrics(budget_metrics)
            budget_leakage = budget_metrics.get("model_visible_leakage_audit")
            if (
                isinstance(budget_leakage, dict)
                and budget_leakage.get("passed") is not True
            ):
                failure = ModelVisibleLeakageError(
                    "rollout_jsonl",
                    budget_leakage,
                )
                raise errors.CodexAgentTurnError(
                    str(failure),
                    metrics=budget_metrics,
                ) from failure
            assert_runtime_binding("after_spawn")
            raise errors.CodexAgentTurnError(
                "codex agent turn stream budget exhausted",
                metrics=budget_metrics,
                budget_exhausted=True,
                inconclusive=True,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            partial_stdout = telemetry._subprocess_text(
                exc.stdout if exc.stdout is not None else exc.output
            )
            observed_session_id = telemetry.session_id_from_events(partial_stdout)
            session_identity_mismatch = False
            if observed_session_id:
                if session_id is None:
                    session_id = observed_session_id
                elif observed_session_id != session_id:
                    session_identity_mismatch = True
            stream_watchdog.reconcile_terminated_attempt(
                observed_session_id or session_id
            )
            stream_watchdog.checkpoint()
            timeout_attempt = telemetry._timeout_attempt_metrics(
                kind, exc, started, cwd=cwd
            )
            timeout_attempt["timeout_seconds"] = attempt_timeout
            timeout_attempt["stream_budget"] = stream_watchdog.snapshot()
            if session_identity_mismatch:
                timeout_attempt["session_identity_mismatch"] = True
            attach_session_usage(
                timeout_attempt,
                observed_session_id or session_id,
                force=True,
            )
            timeout_attempt["model_visible_leakage_audit"] = (
                merge_model_visibility_audits(
                    audit_codex_jsonl_model_visible_output(
                        partial_stdout,
                        forbidden_values=model_visibility_forbidden,
                        allowed_literals=allowed_model_literals,
                    ),
                    audit_codex_rollout(
                        run_env.get("CODEX_HOME"),
                        observed_session_id or session_id,
                        forbidden_values=model_visibility_forbidden,
                        allowed_literals=allowed_model_literals,
                    ),
                )
            )
            attach_session_store_evidence(timeout_attempt)
            attempts.append(timeout_attempt)
            timeout_metrics = telemetry._codex_turn_metrics(
                model_audit=model_audit,
                prompt=prompt,
                output_schema=provider_output_schema,
                final="",
                effective_model=effective_model,
                effective_reasoning_effort=effective_reasoning_effort,
                effective_profile=effective_profile,
                overrides=overrides,
                effective_mcp_env=effective_mcp_env,
                sandbox=sandbox,
                effective_timeout=effective_timeout,
                same_session_continuation_limit=effective_incomplete_resume_limit,
                same_session_continuation_stop_reason=continuation_stop_reason,
                protocol_recovery_count=0,
                invalid_envelope_recovery_count=0,
                attempts=attempts,
            )
            timeout_metrics["timed_out"] = True
            timeout_metrics["attempt_timeout_seconds"] = attempt_timeout
            timeout_metrics["stream_budget"] = stream_watchdog.snapshot()
            attach_deadline_metrics(timeout_metrics)
            timeout_leakage = timeout_metrics.get("model_visible_leakage_audit")
            if (
                isinstance(timeout_leakage, dict)
                and timeout_leakage.get("passed") is not True
            ):
                failure = ModelVisibleLeakageError(
                    "rollout_jsonl",
                    timeout_leakage,
                )
                raise errors.CodexAgentTurnError(
                    str(failure),
                    metrics=timeout_metrics,
                    timed_out=True,
                ) from failure
            assert_runtime_binding("after_spawn")
            timeout_suffix = (
                f" after {attempt_timeout:g}s" if attempt_timeout is not None else ""
            )
            raise errors.CodexAgentTurnError(
                f"codex agent turn timed out{timeout_suffix}",
                metrics=timeout_metrics,
                timed_out=True,
            ) from exc
        except Exception:
            assert_runtime_binding("after_spawn")
            raise
        stream_watchdog.checkpoint()
        attempt_metrics = telemetry._attempt_metrics(kind, proc, started, cwd=cwd)
        attempt_metrics["timeout_seconds"] = attempt_timeout
        attempt_metrics["stream_budget"] = stream_watchdog.snapshot()
        observed_session_id = telemetry.session_id_from_events(proc.stdout)
        if observed_session_id:
            if session_id is None:
                session_id = observed_session_id
            elif observed_session_id != session_id:
                # A resumed CLI must never silently turn into a new thread.
                # Keep the original opaque ID and record only a boolean audit
                # flag; IDs are deliberately not exposed in metrics.
                attempt_metrics["session_identity_mismatch"] = True
        attach_session_usage(
            attempt_metrics,
            observed_session_id or session_id,
            force=False,
        )
        attempt_metrics["model_visible_leakage_audit"] = merge_model_visibility_audits(
            audit_codex_jsonl_model_visible_output(
                proc.stdout,
                forbidden_values=model_visibility_forbidden,
                allowed_literals=allowed_model_literals,
            ),
            audit_codex_rollout(
                run_env.get("CODEX_HOME"),
                observed_session_id or session_id,
                forbidden_values=model_visibility_forbidden,
                allowed_literals=allowed_model_literals,
            ),
        )
        attach_session_store_evidence(attempt_metrics)
        attempts.append(attempt_metrics)
        attempt_leakage = attempt_metrics["model_visible_leakage_audit"]
        if (
            attempt_leakage["passed"] is not True
            and int(attempt_metrics.get("filesystem_boundary_violation_count") or 0)
            == 0
        ):
            failure = ModelVisibleLeakageError(
                "rollout_jsonl",
                attempt_leakage,
            )
            raise errors.CodexAgentTurnError(
                str(failure),
                metrics={
                    "profile": "aichiver-codex-turn-v3",
                    **model_audit,
                    "model_invoked": True,
                    "model_visible_leakage_audit": merge_model_visibility_audits(
                        prompt_visibility_audit,
                        attempt_leakage,
                    ),
                    "attempts": attempts,
                },
            ) from failure
        assert_runtime_binding("after_spawn")
        return proc

    with tempfile.TemporaryDirectory(prefix="wa-siteai-turn-") as tmp:
        schema_path = Path(tmp) / "control_schema.json"
        out_path = Path(tmp) / "envelope.json"
        schema_path.write_text(
            json.dumps(provider_output_schema, ensure_ascii=False),
            encoding="utf-8",
        )
        argv = [
            native_executable,
            "exec",
            "--strict-config",
            "--cd",
            str(cwd),
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(out_path),
            "--json",
            "--enable",
            "unified_exec",
            "--disable",
            "shell_snapshot",
        ]
        argv += permissions._site_ai_codex_tool_guard_flags(
            validation_revision=validation_revision
        )
        for enabled_feature in permissions.SITE_AI_CODEX_ENABLED_FEATURES:
            argv += ["--enable", enabled_feature]
        for disabled_feature in permissions.SITE_AI_CODEX_DISABLED_FEATURES:
            argv += ["--disable", disabled_feature]
        argv += permissions._site_ai_codex_app_policy_flags()
        argv += permissions._site_ai_codex_skill_isolation_flags()
        # The CLI workspace is intentionally empty and not a Git repository;
        # the draft remains available only through the MCP boundary.
        argv.append("--skip-git-repo-check")
        policy.append_codex_config_flags(argv, overrides)
        argv += ["-c", 'approval_policy="never"']
        argv += [
            "-c",
            'web_search="'
            + permissions._site_ai_codex_web_search_mode(
                validation_revision=validation_revision
            )
            + '"',
        ]
        argv += permission_flags
        # Keep broker/runtime values available to the Codex and MCP processes,
        # while exposing only a minimal non-secret shell environment.  The
        # exclusion contains names, never values; the MCP receives its explicit
        # variables through the registered server configuration below.
        hidden_env_names = provider.codex_shell_environment_exclusions(
            run_env,
            extra=effective_mcp_env or {},
        )
        argv += [
            "-c",
            "shell_environment_policy.exclude="
            + json.dumps(hidden_env_names, separators=(",", ":")),
        ]
        argv += [
            "-m",
            effective_model,
            "-c",
            f'model_reasoning_effort="{effective_reasoning_effort}"',
        ]
        # The run-scoped CODEX_HOME contains no user MCP definitions.  Keep an
        # empty-table override as defense in depth, register the one broker, and
        # verify the resulting effective surface before any model request.
        argv += ["-c", "mcp_servers={}"]
        argv += permissions.codex_mcp_config_flags(
            permissions.SITE_AI_CODEX_MCP_SERVER,
            command=sys.executable,
            args=["-B", "-m", "aichiver.site_ai.authoring.mcp.server"],
            env_vars=tuple(effective_mcp_env or {}),
            default_tools_approval_mode="approve",
            required=True,
        )
        argv += [
            "-c",
            f"mcp_servers.{permissions.SITE_AI_CODEX_MCP_SERVER}.enabled=true",
        ]
        permissions._assert_effective_site_ai_mcp_surface(
            native_helper=native_helper,
            exec_argv=argv,
            run_env=run_env,
            expected_command=sys.executable,
            expected_args=["-B", "-m", "aichiver.site_ai.authoring.mcp.server"],
            expected_env_names=sorted(effective_mcp_env or {}),
        )
        if resume_session:
            argv += ["resume", resume_session, "-"]
        else:
            argv += ["-"]
        proc = run_attempt("resume" if resume_session else "fresh", argv)
        mcp_startup_retry_count = 0
        while (
            effective_mcp_startup_retry_limit is None
            or mcp_startup_retry_count < effective_mcp_startup_retry_limit
        ) and telemetry._retryable_required_mcp_startup_failure(
            attempts[-1],
            session_id=session_id,
            final=(out_path.read_text(encoding="utf-8") if out_path.exists() else ""),
        ):
            mcp_startup_retry_count += 1
            proc = run_attempt("mcp_startup_retry", argv)
        active_argv = argv
        final = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
        final_is_valid = _is_valid_control_envelope(final)
        final_is_continue = _is_provider_continue_envelope(final)
        final_is_continue_action = _is_provider_continue_action(final)
        provider_continue_count = int(final_is_continue)
        protocol_recovery_count = 0
        invalid_envelope_recovery_count = 0
        # A provider can complete a useful tool turn without emitting the
        # structured envelope.  Resume the *same* conversation until it emits
        # one, or until a bounded safety gate says that no further recovery is
        # justified.  The gate deliberately examines only the immediately
        # preceding attempt: aggregate progress from an older attempt must not
        # keep a stalled provider in an unbounded loop.
        if allow_incomplete_resume and final_is_valid:
            continuation_stop_reason = "envelope_emitted"
        elif allow_incomplete_resume:
            continuation_prompt = (
                "Continue the same autonomous session from the current workspace. "
                "Make concrete forward progress with the available MCP tools and isolated draft, "
                "using action=continue with payload_json exactly '{}' if another provider turn "
                "is needed. Emit finish only when the work is genuinely complete and validated, "
                "or refuse with a concrete reason and an empty payload only when the evidence "
                "proves no reliable package can be produced."
            )
            while not final_is_valid:
                aggregate = telemetry._aggregate_attempts(attempts)
                if int(aggregate.get("filesystem_boundary_violation_count") or 0) > 0:
                    continuation_stop_reason = "filesystem_boundary_violation"
                    break
                if int(aggregate.get("session_identity_mismatch_count") or 0) > 0:
                    continuation_stop_reason = "session_identity_mismatch"
                    break
                if not session_id:
                    continuation_stop_reason = "missing_session"
                    break
                last_attempt = attempts[-1] if attempts else None
                last_attempt_has_progress = bool(
                    last_attempt and _attempt_has_substantive_progress(last_attempt)
                )
                simulated_tool_text = bool(
                    last_attempt
                    and int(last_attempt.get("simulated_tool_call_message_count") or 0)
                    > 0
                )
                protocol_recovery = simulated_tool_text and (
                    effective_protocol_recovery_limit is None
                    or protocol_recovery_count < effective_protocol_recovery_limit
                )
                if (
                    simulated_tool_text
                    and effective_protocol_recovery_limit is not None
                    and protocol_recovery_count >= effective_protocol_recovery_limit
                ):
                    continuation_stop_reason = "protocol_recovery_exhausted"
                    break
                invalid_envelope_text = (
                    bool(final.strip())
                    and not simulated_tool_text
                    and not final_is_continue
                )
                invalid_envelope_recovery = invalid_envelope_text and (
                    effective_invalid_envelope_recovery_limit is None
                    or invalid_envelope_recovery_count
                    < effective_invalid_envelope_recovery_limit
                )
                if (
                    invalid_envelope_text
                    and effective_invalid_envelope_recovery_limit is not None
                    and invalid_envelope_recovery_count
                    >= effective_invalid_envelope_recovery_limit
                ):
                    continuation_stop_reason = "invalid_envelope_recovery_exhausted"
                    break
                if (
                    not time_only_generation
                    and final_is_continue_action
                    and not final_is_continue
                    and not last_attempt_has_progress
                ):
                    continuation_stop_reason = "invalid_provider_continue"
                    break
                if (
                    not time_only_generation
                    and not protocol_recovery
                    and not invalid_envelope_recovery
                    and not last_attempt_has_progress
                ):
                    continuation_stop_reason = _continuation_progress_stop_reason(
                        last_attempt
                    )
                    break
                if (
                    effective_incomplete_resume_limit is not None
                    and int(aggregate.get("same_session_continuation_count") or 0)
                    >= effective_incomplete_resume_limit
                ):
                    continuation_stop_reason = "limit_reached"
                    break
                continuation_argv = _argv_for_resume(active_argv, session_id)
                if continuation_argv is None:
                    continuation_stop_reason = "invalid_resume_argv"
                    break
                attempt_prompt = continuation_prompt
                if protocol_recovery:
                    protocol_recovery_count += 1
                    continuation_stop_reason = "protocol_recovery"
                    attempt_prompt = (
                        "PROTOCOL RECOVERY: the previous response printed a tool invocation as assistant text, so it did "
                        "nothing. Call the real registered custom tool `exec` now and put JavaScript only in that tool "
                        "call; inside it use `tools.*` and wait for returned output. Never print tool syntax, patches, or "
                        "commands as prose. Access the draft only through MCP draft-file tools; read production "
                        "interfaces only through MCP reference tools. Use action=continue with payload_json exactly '{}' "
                        "while work remains."
                    )
                elif invalid_envelope_recovery:
                    invalid_envelope_recovery_count += 1
                    continuation_stop_reason = "invalid_envelope_recovery"
                    attempt_prompt = (
                        "PROTOCOL RECOVERY: the previous final message did not satisfy the required control schema. "
                        "Continue the same autonomous work with real tools. Use action=continue with payload_json exactly "
                        "'{}' while work remains; emit finish only after the draft is complete and validated, or emit a "
                        "strict evidence-backed refusal with payload_json exactly '{}'."
                    )
                else:
                    continuation_stop_reason = "in_progress"
                proc = run_attempt(
                    "incomplete_resume",
                    continuation_argv,
                    attempt_prompt=attempt_prompt,
                )
                active_argv = continuation_argv
                final = (
                    out_path.read_text(encoding="utf-8") if out_path.exists() else ""
                )
                final_is_valid = _is_valid_control_envelope(final)
                final_is_continue = _is_provider_continue_envelope(final)
                final_is_continue_action = _is_provider_continue_action(final)
                provider_continue_count += int(final_is_continue)
            if final_is_valid:
                continuation_stop_reason = "envelope_emitted"
    turn_metrics = telemetry._codex_turn_metrics(
        model_audit=model_audit,
        prompt=prompt,
        output_schema=provider_output_schema,
        final=final,
        effective_model=effective_model,
        effective_reasoning_effort=effective_reasoning_effort,
        effective_profile=effective_profile,
        overrides=overrides,
        effective_mcp_env=effective_mcp_env,
        sandbox=sandbox,
        effective_timeout=effective_timeout,
        same_session_continuation_limit=effective_incomplete_resume_limit,
        same_session_continuation_stop_reason=continuation_stop_reason,
        protocol_recovery_count=protocol_recovery_count,
        invalid_envelope_recovery_count=invalid_envelope_recovery_count,
        attempts=attempts,
    )
    turn_metrics["provider_continue_enabled"] = (
        _PROVIDER_CONTINUE_ACTION in _schema_action_values(provider_output_schema)
    )
    turn_metrics["provider_continue_count"] = provider_continue_count
    turn_metrics["mcp_startup_retry_recovered"] = bool(
        int(turn_metrics.get("mcp_startup_retry_count") or 0) > 0
        and proc.returncode == 0
        and session_id
    )
    turn_metrics["budget_exhausted"] = False
    turn_metrics["inconclusive"] = False
    turn_metrics["stream_budget"] = stream_watchdog.snapshot()
    attach_deadline_metrics(turn_metrics)
    if int(turn_metrics.get("filesystem_boundary_violation_count") or 0) > 0:
        raise errors.CodexAgentTurnError(
            "codex agent turn crossed the permitted filesystem reference boundary",
            metrics=turn_metrics,
        )
    if int(turn_metrics.get("session_identity_mismatch_count") or 0) > 0:
        raise errors.CodexAgentTurnError(
            "codex agent continuation changed session identity",
            metrics=turn_metrics,
        )
    if proc.returncode != 0:
        stderr = telemetry._stderr_telemetry(proc.stderr)
        categories = (
            ",".join(sorted(stderr["stderr_category_counts"])) or "uncategorized"
        )
        raise errors.CodexAgentTurnError(
            "codex agent turn failed "
            f"(rc={proc.returncode}; stderr_categories={categories})",
            metrics=turn_metrics,
        )
    if not final.strip():
        stderr = telemetry._stderr_telemetry(proc.stderr)
        categories = (
            ",".join(sorted(stderr["stderr_category_counts"])) or "uncategorized"
        )
        raise errors.CodexAgentTurnError(
            "codex agent turn produced no envelope "
            f"(rc={proc.returncode}; stderr_categories={categories})",
            metrics=turn_metrics,
        )
    try:
        envelope = parse_control_envelope_json(final)
    except Exception as exc:
        raise errors.CodexAgentTurnError(
            f"codex agent turn produced an invalid control envelope: {str(exc)[:500]}",
            metrics=turn_metrics,
        ) from exc
    # A successful CLI exit plus a valid control envelope is the first point
    # at which this adapter accepts that a provider turn completed.  Only now
    # require the canonical on-disk conversation boundary: startup failures,
    # failed providers, and envelope-less attempts must retain their native
    # failure classification instead of being masked by a missing rollout.
    terminal_rollout_audit = audit_codex_rollout(
        run_env.get("CODEX_HOME"),
        session_id,
        forbidden_values=model_visibility_forbidden,
        allowed_literals=allowed_model_literals,
        required=True,
    )
    if terminal_rollout_audit["passed"] is not True:
        turn_metrics["model_visible_rollout_audit"] = merge_model_visibility_audits(
            turn_metrics.get("model_visible_rollout_audit", {}),
            terminal_rollout_audit,
        )
        turn_metrics["model_visible_leakage_audit"] = merge_model_visibility_audits(
            turn_metrics.get("model_visible_leakage_audit", {}),
            terminal_rollout_audit,
        )
        failure = ModelVisibleLeakageError(
            "rollout_jsonl",
            terminal_rollout_audit,
        )
        raise errors.CodexAgentTurnError(
            str(failure),
            metrics=turn_metrics,
        ) from failure
    return AgentTurnResult(
        envelope=envelope,
        session_id=session_id,
        metrics=turn_metrics,
    )


def _is_valid_control_envelope(value: str) -> bool:
    if not str(value or "").strip():
        return False
    try:
        parse_control_envelope_json(value)
    except Exception:
        return False
    return True


def _schema_action_values(schema: dict[str, Any]) -> tuple[str, ...]:
    properties = schema.get("properties")
    action = properties.get("action") if isinstance(properties, dict) else None
    values = action.get("enum") if isinstance(action, dict) else None
    if not isinstance(values, list):
        return ()
    return tuple(str(value) for value in values)


def _reject_phase_field(output_schema: dict[str, Any]) -> None:
    properties = output_schema.get("properties")
    required = output_schema.get("required")
    phase_property = isinstance(properties, dict) and "phase" in properties
    phase_required = isinstance(required, list) and "phase" in required
    if phase_property or phase_required:
        raise errors.CodexAgentTurnError(
            "site-ai Codex output schema must not expose a phase field"
        )


def _provider_output_schema(
    *,
    output_schema: dict[str, Any],
    allow_incomplete_resume: bool,
) -> dict[str, Any]:
    """Add a transport-only continuation discriminator for autonomous builds.

    ``continue`` is deliberately absent from :class:`ControlEnvelope`: it is
    never a business decision and is consumed only by this Codex adapter to
    resume the same provider session after useful tool progress.
    """
    if not allow_incomplete_resume:
        return output_schema
    schema = json.loads(json.dumps(output_schema, ensure_ascii=False))
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return output_schema
    action = properties.get("action")
    if not isinstance(action, dict):
        return output_schema
    values = action.get("enum")
    if (
        not isinstance(values, list)
        or "finish" not in values
        or _PROVIDER_CONTINUE_ACTION in values
    ):
        return schema
    action["enum"] = [_PROVIDER_CONTINUE_ACTION, *values]
    payload = properties.get("payload_json")
    if isinstance(payload, dict):
        description = str(payload.get("description") or "").strip()
        payload["description"] = (
            f"{description} For action=continue, payload_json must be exactly '{{}}'; "
            "continue is a provider transport signal, not a business action."
        ).strip()
    return schema


def _is_provider_continue_envelope(value: str) -> bool:
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return False
    if not isinstance(decoded, dict):
        return False
    if set(decoded) != {"action", "reason", "payload_json"}:
        return False
    if decoded.get("action") != _PROVIDER_CONTINUE_ACTION:
        return False
    if not isinstance(decoded.get("reason"), str):
        return False
    return decoded.get("payload_json") == "{}"


def _is_provider_continue_action(value: str) -> bool:
    try:
        decoded = json.loads(value)
    except (TypeError, ValueError):
        return False
    return (
        isinstance(decoded, dict) and decoded.get("action") == _PROVIDER_CONTINUE_ACTION
    )


def _argv_for_resume(argv: list[str], session_id: str) -> list[str] | None:
    """Replace only the trailing Codex prompt/resume suffix."""
    if len(argv) >= 3 and argv[-3] == "resume" and argv[-1] == "-":
        prefix = argv[:-3]
    elif argv and argv[-1] == "-":
        prefix = argv[:-1]
    else:
        return None
    return [*prefix, "resume", session_id, "-"]


def _attempt_has_substantive_progress(attempt: dict[str, object]) -> bool:
    """Require a newly completed successful tool call.

    Codex JSONL may mark an internal thinking/message item as completed before
    the provider ends a turn.  That item is not a response boundary (the
    telemetry parser deliberately documents this), so it must not suppress a
    same-session continuation when the turn also made successful tool
    progress.
    """
    tool_call_count = int(attempt.get("tool_call_count") or 0)
    raw_errors = attempt.get("tool_error_name_counts")
    tool_error_count = (
        sum(value for value in raw_errors.values() if isinstance(value, int))
        if isinstance(raw_errors, dict)
        else 0
    )
    return tool_call_count > tool_error_count


def _continuation_progress_stop_reason(
    attempt: dict[str, object] | None,
) -> str:
    if attempt is None:
        return "missing_attempt"
    if int(attempt.get("completed_agent_message_item_count") or 0) > 0:
        return "agent_message_without_envelope"
    if int(attempt.get("tool_call_count") or 0) <= 0:
        return "no_substantive_progress"
    return "no_successful_tool_progress"
