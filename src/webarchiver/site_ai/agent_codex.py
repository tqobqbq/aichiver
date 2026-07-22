"""Codex-backed transport for the autonomous site-AI supervisor.

Spawns the on-machine agent with ``codex exec`` or ``codex exec resume <session>``
and constrains the final message with the schema supplied by the supervisor. The
autonomous build keeps the same MCP context across a resumed turn; the adapter
only spawns and parses the CLI process.

The process is launched through ``run_process_tree`` so child processes are in a
separate process group and can be cleaned up after each hard permission boundary.
Argv construction is unit-tested; top-level ``--cd``/``--sandbox`` flags are placed
before ``resume`` so the CLI applies them to the resumed process.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from webarchiver.ai.cli_runtime import (
    _session_id_from_events,
    append_codex_config_flags,
    codex_session_token_usage,
    codex_config_overrides,
    codex_mcp_config_flags,
    codex_shell_environment_exclusions,
    parse_codex_jsonl_telemetry,
    run_process_tree,
    site_ai_agent_env,
)
from webarchiver.runtime_safety import sqlalchemy_cext_disabled_env
from webarchiver.site_ai.agent_lease import parse_control_envelope_json
from webarchiver.site_ai.agent_supervisor import AgentTurnResult


class CodexAgentTurnError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: dict[str, object] | None = None,
        timed_out: bool = False,
    ) -> None:
        self.metrics = dict(metrics or {})
        self.timed_out = bool(timed_out)
        super().__init__(message)


SITE_AI_CODEX_DEFAULT_MODEL = "gpt-5.6-luna"
SITE_AI_CODEX_MODEL = SITE_AI_CODEX_DEFAULT_MODEL
SITE_AI_CODEX_ALLOWED_MODELS = (
    SITE_AI_CODEX_DEFAULT_MODEL,
    "gpt-5.6-terra",
    "gpt-5.6-sol",
)
SITE_AI_CODEX_MODEL_ENV = "WEBARCHIVER_SITE_AI_CODEX_MODEL"
SITE_AI_CODEX_FALLBACK_MODE = "explicit_new_run_only"
SITE_AI_CODEX_REASONING_EFFORT = "xhigh"
SITE_AI_CODEX_TIMEOUT_SECONDS: float | None = None
SITE_AI_CODEX_SELECT_TIMEOUT_SECONDS = 180.0
SITE_AI_CODEX_SELECT_TIMEOUT_ENV = "WEBARCHIVER_SITE_AI_SELECT_TIMEOUT_SECONDS"
SITE_AI_CODEX_UNIFIED_EXEC = True
SITE_AI_CODEX_SHELL_SNAPSHOT = False
# A provider can finish a useful tool turn without writing the structured
# envelope. Autonomous builds continue while each turn makes successful tool
# progress; operators may still set an explicit watchdog through the env var.
SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT: int | None = None
SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV = (
    "WEBARCHIVER_SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT"
)
SITE_AI_CODEX_PROTOCOL_RECOVERY_LIMIT = 1
SITE_AI_CODEX_INVALID_ENVELOPE_RECOVERY_LIMIT = 1
_PROVIDER_CONTINUE_ACTION = "continue"


def site_ai_codex_model_policy(model: str | None = None) -> dict[str, object]:
    """Describe the selected model and the deliberately non-automatic fallback policy."""
    if model is not None:
        selected = model.strip()
        source = "argument"
    else:
        selected = os.environ.get(SITE_AI_CODEX_MODEL_ENV, "").strip()
        source = "environment" if selected else "default"
    if not selected:
        selected = SITE_AI_CODEX_DEFAULT_MODEL
    valid = selected in SITE_AI_CODEX_ALLOWED_MODELS
    allowed_fallbacks = (
        list(SITE_AI_CODEX_ALLOWED_MODELS[SITE_AI_CODEX_ALLOWED_MODELS.index(selected) + 1 :])
        if valid
        else []
    )
    return {
        "model": selected,
        "selection_source": source,
        "selection_valid": valid,
        "default_model": SITE_AI_CODEX_DEFAULT_MODEL,
        "allowed_models": list(SITE_AI_CODEX_ALLOWED_MODELS),
        "reasoning_effort": SITE_AI_CODEX_REASONING_EFFORT,
        "fallback_policy": {
            "mode": SITE_AI_CODEX_FALLBACK_MODE,
            "automatic_retry": False,
            "allowed_alternatives": allowed_fallbacks,
        },
    }


def resolve_site_ai_codex_model(model: str | None = None) -> tuple[str, str]:
    policy = _validated_model_policy(model)
    return str(policy["model"]), str(policy["selection_source"])


def _validated_model_policy(model: str | None) -> dict[str, object]:
    policy = site_ai_codex_model_policy(model)
    selected = str(policy["model"])
    if not policy["selection_valid"]:
        allowed = ", ".join(SITE_AI_CODEX_ALLOWED_MODELS)
        raise CodexAgentTurnError(
            f"unsupported site-ai Codex model {selected!r}; allowed models: {allowed}"
        )
    return policy


def _resolve_incomplete_resume_limit(value: int | None) -> int | None:
    if value is None:
        raw = os.environ.get(SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV, "").strip()
        if not raw:
            return SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT
        try:
            limit = int(raw)
        except ValueError as exc:
            raise CodexAgentTurnError(
                f"{SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV} must be an integer"
            ) from exc
    else:
        if isinstance(value, bool) or not isinstance(value, int):
            raise CodexAgentTurnError("incomplete_resume_limit must be an integer")
        limit = value
    if limit < 0:
        raise CodexAgentTurnError("incomplete_resume_limit must be non-negative")
    return limit


def _resolve_turn_timeout(value: float | None) -> float | None:
    source: object = value
    source_name = "timeout"
    if source is None:
        raw = os.environ.get("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS", "").strip()
        if raw:
            source = raw
            source_name = "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS"
        else:
            source = SITE_AI_CODEX_TIMEOUT_SECONDS
    if source is None:
        return None
    if isinstance(source, bool):
        raise CodexAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        )
    try:
        timeout = float(source)
    except (TypeError, ValueError) as exc:
        raise CodexAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        ) from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise CodexAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        )
    return timeout


def codex_agent_turn(
    *,
    phase: str,
    sandbox: str,
    cwd: str | Path,
    resume_session: str | None,
    prompt: str,
    output_schema: dict[str, Any],
    model: str | None = None,
    profile: str | None = None,
    config_overrides: list[str] | None = None,
    add_dirs: list[str] | None = None,
    mcp_env: dict[str, str] | None = None,
    timeout: float | None = None,
    allow_fresh_fallback: bool = True,
    allow_incomplete_resume: bool = False,
    incomplete_resume_limit: int | None = None,
) -> AgentTurnResult:
    model_policy = _validated_model_policy(model)
    effective_model = str(model_policy["model"])
    model_audit = {
        "model": effective_model,
        "reasoning_effort": SITE_AI_CODEX_REASONING_EFFORT,
        "model_selection_source": str(model_policy["selection_source"]),
        "model_policy": model_policy,
    }
    effective_profile = (profile or "").strip() or None
    effective_timeout = _resolve_turn_timeout(timeout)
    effective_incomplete_resume_limit = _resolve_incomplete_resume_limit(
        incomplete_resume_limit
    ) if allow_incomplete_resume else 0
    provider_output_schema = _provider_output_schema(
        phase=phase,
        output_schema=output_schema,
        allow_incomplete_resume=allow_incomplete_resume,
    )
    overrides = list(
        config_overrides if config_overrides is not None else codex_config_overrides()
    )
    _reject_reserved_overrides(overrides)
    effective_mcp_env = sqlalchemy_cext_disabled_env(mcp_env) if mcp_env else None
    run_env = site_ai_agent_env()
    # The MCP broker receives an explicit, phase-scoped environment below.
    # Keep repository/evaluation control paths out of the agent shell so a
    # normal exploration cannot discover the harness by inspecting ``env``.
    for hidden_name in (
        "WEBARCHIVER_LLM_CLI_ROOT",
        "WEBARCHIVER_SITE_AI_AGENT_REFERENCE_ROOT",
        "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL",
        "WEBARCHIVER_SITE_AI_RUN_ROOT",
        "WEBARCHIVER_GENERATED_SCRIPTS_DIR",
        "WEBARCHIVER_CODEX_CONFIG_OVERRIDES_JSON",
        SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV,
        "PWD",
        "OLDPWD",
    ):
        run_env.pop(hidden_name, None)
    run_env.update(effective_mcp_env or {})
    attempts: list[dict[str, object]] = []
    strict_config_ignored_fields: list[str] = []
    session_id = resume_session
    continuation_stop_reason = (
        "pending" if allow_incomplete_resume else "not_enabled"
    )
    usage_session_groups: dict[str, int] = {}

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
        observed_total = (
            int(raw_usage.get("total_tokens") or 0)
            if isinstance(raw_usage, dict)
            else 0
        )
        if not force and observed_total > 0:
            return
        recovered_usage = codex_session_token_usage(
            usage_session_id,
            codex_home=run_env.get("CODEX_HOME"),
        )
        if recovered_usage is None:
            return
        attempt_metrics["usage"] = recovered_usage
        attempt_metrics["usage_source"] = "host_session_rollout"
        attempt_metrics["usage_scope"] = "session_cumulative"

    def run_attempt(
        kind: str,
        attempt_argv: list[str],
        *,
        attempt_prompt: str = prompt,
    ) -> Any:
        nonlocal session_id
        # Every CLI attempt shares this output path. Clear it before launch so
        # a compatibility retry cannot accept an envelope left by a failure.
        out_path.unlink(missing_ok=True)
        started = time.perf_counter()
        try:
            proc = run_process_tree(
                attempt_argv,
                input=attempt_prompt,
                timeout=effective_timeout,
                env=run_env,
                cwd=str(cwd),
            )
        except subprocess.TimeoutExpired as exc:
            timeout_attempt = _timeout_attempt_metrics(kind, exc, started, cwd=cwd)
            observed_session_id = _session_id_from_events(
                _subprocess_text(exc.stdout if exc.stdout is not None else exc.output)
            )
            if observed_session_id:
                if session_id is None:
                    session_id = observed_session_id
                elif observed_session_id != session_id:
                    timeout_attempt["session_identity_mismatch"] = True
            attach_session_usage(
                timeout_attempt,
                observed_session_id or session_id,
                force=True,
            )
            attempts.append(timeout_attempt)
            timeout_metrics = _codex_turn_metrics(
                model_audit=model_audit,
                prompt=prompt,
                output_schema=provider_output_schema,
                final="",
                effective_model=effective_model,
                effective_profile=effective_profile,
                overrides=overrides,
                effective_mcp_env=effective_mcp_env,
                sandbox=sandbox,
                strict_config_ignored_fields=strict_config_ignored_fields,
                effective_timeout=effective_timeout,
                same_session_continuation_limit=effective_incomplete_resume_limit,
                same_session_continuation_stop_reason=continuation_stop_reason,
                protocol_recovery_count=0,
                invalid_envelope_recovery_count=0,
                attempts=attempts,
            )
            timeout_metrics["timed_out"] = True
            timeout_suffix = (
                f" after {effective_timeout:g}s"
                if effective_timeout is not None
                else ""
            )
            raise CodexAgentTurnError(
                f"codex agent turn timed out{timeout_suffix}",
                metrics=timeout_metrics,
                timed_out=True,
            ) from exc
        attempt_metrics = _attempt_metrics(kind, proc, started, cwd=cwd)
        observed_session_id = _session_id_from_events(proc.stdout)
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
        attempts.append(attempt_metrics)
        return proc

    with tempfile.TemporaryDirectory(prefix="wa-siteai-turn-") as tmp:
        schema_path = Path(tmp) / "control_schema.json"
        out_path = Path(tmp) / "envelope.json"
        schema_path.write_text(
            json.dumps(provider_output_schema, ensure_ascii=False),
            encoding="utf-8",
        )
        argv = [
            "codex",
            "exec",
            "--strict-config",
            "--cd", str(cwd),
            "--sandbox", sandbox,
            "--output-schema", str(schema_path),
            "--output-last-message", str(out_path),
            "--json",
            "--enable", "unified_exec",
            "--disable", "shell_snapshot",
            "-c", 'approval_policy="never"',
        ]
        # Reference and draft roots are intentionally not git repositories.
        # Skip the repository check for every phase; the supervisor owns the
        # write boundary and the select root is an allowlisted copy.
        argv.append("--skip-git-repo-check")
        for directory in add_dirs or []:
            argv += ["--add-dir", directory]
        if effective_profile:
            argv += ["-p", effective_profile]
        append_codex_config_flags(argv, overrides)
        # Keep broker/runtime values available to the Codex and MCP processes,
        # while exposing only a minimal non-secret shell environment.  The
        # exclusion contains names, never values; the MCP receives its explicit
        # variables through the registered server configuration below.
        hidden_env_names = codex_shell_environment_exclusions(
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
            f'model_reasoning_effort="{SITE_AI_CODEX_REASONING_EFFORT}"',
        ]
        if effective_mcp_env:
            import sys

            argv += codex_mcp_config_flags(
                "webarchiver",
                command=sys.executable,
                args=["-m", "webarchiver.site_ai.mcp_server"],
                env_vars=tuple(effective_mcp_env),
                default_tools_approval_mode="approve",
                required=True,
            )
        if resume_session:
            argv += ["resume", resume_session, "-"]
        else:
            argv += ["-"]
        proc = run_attempt("resume" if resume_session else "fresh", argv)
        active_argv = argv
        if _strict_config_compatibility_failure(proc):
            strict_config_ignored_fields = _unknown_config_fields(proc.stderr)
            active_argv = list(argv)
            active_argv.remove("--strict-config")
            proc = run_attempt("local_config_compat", active_argv)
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
                "Make concrete forward progress with the available tools and local files, "
                "using action=continue with payload_json exactly '{}' if another provider turn "
                "is needed. Emit finish only when the work is genuinely complete and validated."
            )
            while not final_is_valid:
                aggregate = _aggregate_attempts(attempts)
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
                    and int(last_attempt.get("simulated_tool_call_message_count") or 0) > 0
                )
                protocol_recovery = (
                    simulated_tool_text
                    and protocol_recovery_count < SITE_AI_CODEX_PROTOCOL_RECOVERY_LIMIT
                )
                if (
                    simulated_tool_text
                    and protocol_recovery_count >= SITE_AI_CODEX_PROTOCOL_RECOVERY_LIMIT
                ):
                    continuation_stop_reason = "protocol_recovery_exhausted"
                    break
                invalid_envelope_text = (
                    bool(final.strip())
                    and not simulated_tool_text
                    and not final_is_continue
                )
                invalid_envelope_recovery = (
                    invalid_envelope_text
                    and invalid_envelope_recovery_count
                    < SITE_AI_CODEX_INVALID_ENVELOPE_RECOVERY_LIMIT
                )
                if (
                    invalid_envelope_text
                    and invalid_envelope_recovery_count
                    >= SITE_AI_CODEX_INVALID_ENVELOPE_RECOVERY_LIMIT
                ):
                    continuation_stop_reason = "invalid_envelope_recovery_exhausted"
                    break
                if (
                    final_is_continue_action
                    and not final_is_continue
                    and not last_attempt_has_progress
                ):
                    continuation_stop_reason = "invalid_provider_continue"
                    break
                if (
                    not protocol_recovery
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
                        "commands as prose. Work only in draft `.` and read production interfaces only through the MCP "
                        "reference tools. Use action=continue with payload_json exactly '{}' while work remains."
                    )
                elif invalid_envelope_recovery:
                    invalid_envelope_recovery_count += 1
                    continuation_stop_reason = "invalid_envelope_recovery"
                    attempt_prompt = (
                        "PROTOCOL RECOVERY: the previous final message did not satisfy the required control schema. "
                        "Continue the same autonomous work with real tools. Use action=continue with payload_json exactly "
                        "'{}' while work remains; emit finish only after the draft is complete and validated."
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
                    out_path.read_text(encoding="utf-8")
                    if out_path.exists()
                    else ""
                )
                final_is_valid = _is_valid_control_envelope(final)
                final_is_continue = _is_provider_continue_envelope(final)
                final_is_continue_action = _is_provider_continue_action(final)
                provider_continue_count += int(final_is_continue)
            if final_is_valid:
                continuation_stop_reason = "envelope_emitted"
        # Autonomous validation continuations must remain in the original
        # conversation. Fresh fallback is retained only for explicit legacy
        # callers; the production supervisor disables it.
        aggregate = _aggregate_attempts(attempts)
        if (
            not final.strip()
            and resume_session
            and allow_fresh_fallback
            and not allow_incomplete_resume
            and int(aggregate.get("filesystem_boundary_violation_count") or 0) == 0
            and int(aggregate.get("session_identity_mismatch_count") or 0) == 0
        ):
            fresh_argv = _argv_for_fresh(active_argv)
            if fresh_argv is not None:
                session_id = None
                proc = run_attempt("fresh_fallback", fresh_argv)
                final = (
                    out_path.read_text(encoding="utf-8")
                    if out_path.exists()
                    else ""
                )
    turn_metrics = _codex_turn_metrics(
        model_audit=model_audit,
        prompt=prompt,
        output_schema=provider_output_schema,
        final=final,
        effective_model=effective_model,
        effective_profile=effective_profile,
        overrides=overrides,
        effective_mcp_env=effective_mcp_env,
        sandbox=sandbox,
        strict_config_ignored_fields=strict_config_ignored_fields,
        effective_timeout=effective_timeout,
        same_session_continuation_limit=effective_incomplete_resume_limit,
        same_session_continuation_stop_reason=continuation_stop_reason,
        protocol_recovery_count=protocol_recovery_count,
        invalid_envelope_recovery_count=invalid_envelope_recovery_count,
        attempts=attempts,
    )
    turn_metrics["provider_continue_enabled"] = (
        _PROVIDER_CONTINUE_ACTION
        in _schema_action_values(provider_output_schema)
    )
    turn_metrics["provider_continue_count"] = provider_continue_count
    if int(turn_metrics.get("filesystem_boundary_violation_count") or 0) > 0:
        raise CodexAgentTurnError(
            "codex agent turn crossed the permitted filesystem reference boundary",
            metrics=turn_metrics,
        )
    if int(turn_metrics.get("session_identity_mismatch_count") or 0) > 0:
        raise CodexAgentTurnError(
            "codex agent continuation changed session identity",
            metrics=turn_metrics,
        )
    if proc.returncode != 0:
        raise CodexAgentTurnError(
            f"codex agent turn failed (rc={proc.returncode}): {proc.stderr.strip()[:500]}",
            metrics=turn_metrics,
        )
    if not final.strip():
        raise CodexAgentTurnError(
            f"codex agent turn produced no envelope (rc={proc.returncode}): {proc.stderr.strip()[:500]}",
            metrics=turn_metrics,
        )
    try:
        envelope = parse_control_envelope_json(final)
    except Exception as exc:
        raise CodexAgentTurnError(
            f"codex agent turn produced an invalid control envelope: {str(exc)[:500]}",
            metrics=turn_metrics,
        ) from exc
    return AgentTurnResult(
        envelope=envelope,
        session_id=session_id,
        metrics=turn_metrics,
    )


_UNKNOWN_CONFIG_FIELD_RE = re.compile(r"unknown configuration field `([^`]+)`")


def _unknown_config_fields(stderr: str) -> list[str]:
    return sorted(set(_UNKNOWN_CONFIG_FIELD_RE.findall(stderr or "")))


def _strict_config_compatibility_failure(proc: Any) -> bool:
    if int(proc.returncode) == 0 or not _unknown_config_fields(str(proc.stderr or "")):
        return False
    telemetry = parse_codex_jsonl_telemetry(str(proc.stdout or ""))
    return int(telemetry.get("event_count") or 0) == 0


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


def _provider_output_schema(
    *,
    phase: str,
    output_schema: dict[str, Any],
    allow_incomplete_resume: bool,
) -> dict[str, Any]:
    """Add a transport-only continuation discriminator for autonomous builds.

    ``continue`` is deliberately absent from :class:`ControlEnvelope`: it is
    never a business decision and is consumed only by this Codex adapter to
    resume the same provider session after useful tool progress.
    """
    if phase != "build" or not allow_incomplete_resume:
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
        "phase" in properties
        or values != ["finish"]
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
    return isinstance(decoded, dict) and decoded.get("action") == _PROVIDER_CONTINUE_ACTION


def _argv_for_resume(argv: list[str], session_id: str) -> list[str] | None:
    """Replace only the trailing Codex prompt/resume suffix."""
    if len(argv) >= 3 and argv[-3] == "resume" and argv[-1] == "-":
        prefix = argv[:-3]
    elif argv and argv[-1] == "-":
        prefix = argv[:-1]
    else:
        return None
    return [*prefix, "resume", session_id, "-"]


def _argv_for_fresh(argv: list[str]) -> list[str] | None:
    """Drop only a trailing Codex resume suffix, preserving launch flags."""
    if len(argv) < 3 or argv[-3] != "resume" or argv[-1] != "-":
        return None
    return [*argv[:-3], "-"]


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


def _config_fingerprint(
    *,
    model: str,
    reasoning_effort: str,
    profile: str | None,
    overrides: list[str],
    mcp_env: dict[str, str] | None,
    sandbox: str,
) -> str:
    payload = {
        "strict_config": True,
        "approval_policy": "never",
        "mcp_default_tools_approval_mode": "approve",
        "unified_exec": SITE_AI_CODEX_UNIFIED_EXEC,
        "shell_snapshot": SITE_AI_CODEX_SHELL_SNAPSHOT,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "profile": profile,
        "override_keys": sorted(item.split("=", 1)[0].strip() for item in overrides),
        "mcp_env_names": sorted(mcp_env or {}),
        "shell_environment_exclude_names": sorted(
            {*((mcp_env or {}).keys()), "PYTHONPATH"}
        ),
        "sandbox": sandbox,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _codex_turn_metrics(
    *,
    model_audit: dict[str, object],
    prompt: str,
    output_schema: dict[str, Any],
    final: str,
    effective_model: str,
    effective_profile: str | None,
    overrides: list[str],
    effective_mcp_env: dict[str, str] | None,
    sandbox: str,
    strict_config_ignored_fields: list[str],
    effective_timeout: float | None,
    same_session_continuation_limit: int | None,
    same_session_continuation_stop_reason: str,
    protocol_recovery_count: int,
    invalid_envelope_recovery_count: int,
    attempts: list[dict[str, object]],
) -> dict[str, object]:
    aggregate = _aggregate_attempts(attempts)
    prompt_bytes = prompt.encode("utf-8")
    schema_bytes = json.dumps(
        output_schema,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    final_bytes = final.encode("utf-8")
    return {
        "profile": "webarchiver-codex-turn-v3",
        **model_audit,
        "model_invoked": bool(final.strip()) or _aggregate_shows_model_invocation(aggregate),
        "prompt_chars": len(prompt),
        "prompt_bytes": len(prompt_bytes),
        "prompt_sha256": hashlib.sha256(prompt_bytes).hexdigest(),
        "output_schema_bytes": len(schema_bytes),
        "output_schema_sha256": hashlib.sha256(schema_bytes).hexdigest(),
        "final_message_chars": len(final),
        "final_message_bytes": len(final_bytes),
        **(
            {"final_message_sha256": hashlib.sha256(final_bytes).hexdigest()}
            if final_bytes
            else {}
        ),
        "launch_config_fingerprint_sha256": _config_fingerprint(
            model=effective_model,
            reasoning_effort=SITE_AI_CODEX_REASONING_EFFORT,
            profile=effective_profile,
            overrides=overrides,
            mcp_env=effective_mcp_env,
            sandbox=sandbox,
        ),
        "strict_config_requested": True,
        "strict_config_effective": not strict_config_ignored_fields,
        "strict_config_compatibility_reason": (
            "unknown_local_config_field" if strict_config_ignored_fields else None
        ),
        "ignored_local_config_field_count": len(strict_config_ignored_fields),
        "unified_exec_enabled": SITE_AI_CODEX_UNIFIED_EXEC,
        "shell_snapshot_enabled": SITE_AI_CODEX_SHELL_SNAPSHOT,
        "mcp_tool_transport": "unified_exec",
        "timeout_seconds": effective_timeout,
        "same_session_continuation_limit": same_session_continuation_limit,
        "same_session_continuation_stop_reason": same_session_continuation_stop_reason,
        "same_session_continuation_limit_reached": (
            same_session_continuation_stop_reason == "limit_reached"
        ),
        "protocol_recovery_count": protocol_recovery_count,
        "invalid_envelope_recovery_count": invalid_envelope_recovery_count,
        **aggregate,
        "attempts": attempts,
    }


def _reject_reserved_overrides(overrides: list[str]) -> None:
    reserved = {
        "model",
        "model_reasoning_effort",
        "features.shell_snapshot",
        "shell_environment_policy.exclude",
    }
    conflicts = sorted(
        item.split("=", 1)[0].strip()
        for item in overrides
        if item.split("=", 1)[0].strip() in reserved
    )
    if conflicts:
        raise CodexAgentTurnError(
            "site-ai protected settings are fixed; remove config override(s): "
            + ", ".join(conflicts)
        )


def _attempt_metrics(
    kind: str,
    proc: Any,
    started: float,
    *,
    cwd: str | Path,
) -> dict[str, object]:
    stderr = str(proc.stderr or "")
    return {
        "kind": kind,
        "returncode": int(proc.returncode),
        "elapsed_seconds": time.perf_counter() - started,
        **_stderr_telemetry(stderr),
        **parse_codex_jsonl_telemetry(proc.stdout, reference_root=cwd),
    }


def _timeout_attempt_metrics(
    kind: str,
    exc: subprocess.TimeoutExpired,
    started: float,
    *,
    cwd: str | Path,
) -> dict[str, object]:
    stdout = _subprocess_text(exc.stdout if exc.stdout is not None else exc.output)
    stderr = _subprocess_text(exc.stderr)
    return {
        "kind": kind,
        "returncode": None,
        "timed_out": True,
        "elapsed_seconds": time.perf_counter() - started,
        **_stderr_telemetry(stderr),
        **parse_codex_jsonl_telemetry(stdout, reference_root=cwd),
    }


def _subprocess_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


def _stderr_telemetry(stderr: str) -> dict[str, object]:
    """Keep only bounded, category-level stderr diagnostics."""
    text = str(stderr or "")
    lowered = text.casefold()
    categories = (
        ("unknown_config", "unknown configuration field"),
        ("permission", "permission"),
        ("network", "network"),
        ("mcp", "mcp"),
        ("model", "model"),
        ("session", "session"),
        ("schema", "schema"),
        ("timeout", "timeout"),
    )
    return {
        "stderr_present": bool(text.strip()),
        "stderr_line_count": min(100, len(text.splitlines())),
        "stderr_category_counts": {
            name: 1 for name, marker in categories if marker in lowered
        },
    }


def _aggregate_attempts(attempts: list[dict[str, object]]) -> dict[str, object]:
    usage: Counter[str] = Counter()
    event_types: Counter[str] = Counter()
    completed_item_types: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    command_shapes: Counter[str] = Counter()
    command_error_kinds: Counter[str] = Counter()
    failure_event_kinds: Counter[str] = Counter()
    stderr_categories: Counter[str] = Counter()
    stderr_present_count = 0
    stderr_line_count = 0
    boundary_reasons: Counter[str] = Counter()
    session_identity_mismatch_count = 0
    simulated_tool_call_message_count = 0
    event_count = 0
    tool_call_count = 0
    boundary_violation_count = 0
    elapsed = 0.0
    incremental_usage_by_session: dict[int, Counter[str]] = {}
    cumulative_usage_by_session: dict[int, dict[str, int]] = {}
    for attempt in attempts:
        elapsed += float(attempt.get("elapsed_seconds") or 0.0)
        event_count += int(attempt.get("event_count") or 0)
        tool_call_count += int(attempt.get("tool_call_count") or 0)
        stderr_present_count += int(bool(attempt.get("stderr_present")))
        stderr_line_count += min(100, int(attempt.get("stderr_line_count") or 0))
        boundary_violation_count += int(
            attempt.get("filesystem_boundary_violation_count") or 0
        )
        session_identity_mismatch_count += int(
            bool(attempt.get("session_identity_mismatch"))
        )
        simulated_tool_call_message_count += int(
            attempt.get("simulated_tool_call_message_count") or 0
        )
        raw_usage = attempt.get("usage")
        if isinstance(raw_usage, dict):
            raw_group = attempt.get("_usage_session_group")
            usage_group = (
                raw_group
                if isinstance(raw_group, int)
                and not isinstance(raw_group, bool)
                and raw_group > 0
                else None
            )
            if attempt.get("usage_scope") == "session_cumulative" and usage_group:
                cumulative_usage_by_session[usage_group] = {
                    str(key): value
                    for key, value in raw_usage.items()
                    if key != "total_tokens" and isinstance(value, int)
                }
            else:
                target_usage = (
                    incremental_usage_by_session.setdefault(usage_group, Counter())
                    if usage_group is not None
                    else usage
                )
                for key, value in raw_usage.items():
                    if key != "total_tokens" and isinstance(value, int):
                        target_usage[key] += value
        for field, counter in (
            ("event_type_counts", event_types),
            ("completed_item_type_counts", completed_item_types),
            ("tool_name_counts", tools),
            ("tool_error_name_counts", tool_errors),
            ("command_shape_counts", command_shapes),
            ("command_error_kind_counts", command_error_kinds),
            ("failure_event_kind_counts", failure_event_kinds),
            ("stderr_category_counts", stderr_categories),
            ("filesystem_boundary_violation_reasons", boundary_reasons),
        ):
            raw_counts = attempt.get(field)
            if isinstance(raw_counts, dict):
                for key, value in raw_counts.items():
                    if isinstance(value, int):
                        counter[str(key)] += value
    for usage_group in (
        incremental_usage_by_session.keys() | cumulative_usage_by_session.keys()
    ):
        usage.update(
            cumulative_usage_by_session.get(usage_group)
            or incremental_usage_by_session[usage_group]
        )
    input_tokens = int(usage["input_tokens"])
    cached_tokens = int(usage["cached_input_tokens"])
    return {
        "attempt_count": len(attempts),
        "resume_attempted": any(
            item.get("kind") in {"resume", "incomplete_resume"}
            for item in attempts
        ),
        "same_session_continuation_count": sum(
            item.get("kind") == "incomplete_resume" for item in attempts
        ),
        "fresh_fallback": any(item.get("kind") == "fresh_fallback" for item in attempts),
        "elapsed_seconds": elapsed,
        "event_count": event_count,
        "event_type_counts": dict(sorted(event_types.items())),
        "completed_item_count": sum(completed_item_types.values()),
        "completed_item_type_counts": dict(sorted(completed_item_types.items())),
        "completed_agent_message_item_count": int(completed_item_types["agent_message"]),
        "tool_call_count": tool_call_count,
        "tool_name_counts": dict(sorted(tools.items())),
        "tool_error_name_counts": dict(sorted(tool_errors.items())),
        "command_shape_counts": dict(sorted(command_shapes.items())),
        "command_error_kind_counts": dict(sorted(command_error_kinds.items())),
        "failure_event_kind_counts": dict(sorted(failure_event_kinds.items())),
        "stderr_present_attempt_count": stderr_present_count,
        "stderr_line_count": min(200, stderr_line_count),
        "stderr_category_counts": dict(sorted(stderr_categories.items())),
        "filesystem_boundary_violation_count": boundary_violation_count,
        "filesystem_boundary_violation_reasons": dict(
            sorted(boundary_reasons.items())
        ),
        "session_identity_mismatch_count": session_identity_mismatch_count,
        "simulated_tool_call_message_count": simulated_tool_call_message_count,
        "usage": {
            **{key: int(usage[key]) for key in sorted(usage)},
            "uncached_input_tokens": max(0, input_tokens - cached_tokens),
            "total_tokens": input_tokens + int(usage["output_tokens"]),
        },
    }


def _aggregate_shows_model_invocation(aggregate: dict[str, object]) -> bool:
    usage = aggregate.get("usage")
    if isinstance(usage, dict) and (
        int(usage.get("input_tokens") or 0) > 0
        or int(usage.get("output_tokens") or 0) > 0
    ):
        return True
    event_types = aggregate.get("event_type_counts")
    return isinstance(event_types, dict) and (
        int(event_types.get("turn.started") or 0) > 0
        or int(event_types.get("turn.completed") or 0) > 0
    )
