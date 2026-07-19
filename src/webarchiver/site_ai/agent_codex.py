"""Codex-backed agent turn for the supervisor.

Spawns the on-machine agent for one supervised turn: ``codex exec`` (select phase,
read-only) or ``codex exec resume <session>`` (write phase, resuming context), with
the control envelope as ``--output-schema`` so the agent's final message is the
schema-validated :class:`ControlEnvelope`. The sandbox + writable cwd are chosen by
the supervisor per phase; this adapter only spawns and parses.

The process is launched through ``run_process_tree`` so child processes are in a
separate process group and can be cleaned up after each hard permission boundary.
Argv construction is unit-tested; top-level ``--cd``/``--sandbox`` flags are placed
before ``resume`` so the CLI applies them to the resumed process.
"""

from __future__ import annotations

import hashlib
import json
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
    codex_config_overrides,
    codex_mcp_config_flags,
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
SITE_AI_CODEX_TIMEOUT_SECONDS = 900.0
SITE_AI_CODEX_SELECT_TIMEOUT_SECONDS = 180.0
SITE_AI_CODEX_SELECT_TIMEOUT_ENV = "WEBARCHIVER_SITE_AI_SELECT_TIMEOUT_SECONDS"
SITE_AI_CODEX_UNIFIED_EXEC = True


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
    effective_timeout = float(
        timeout
        if timeout is not None
        else os.environ.get("WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS")
        or SITE_AI_CODEX_TIMEOUT_SECONDS
    )
    overrides = list(
        config_overrides if config_overrides is not None else codex_config_overrides()
    )
    _reject_reserved_overrides(overrides)
    effective_mcp_env = sqlalchemy_cext_disabled_env(mcp_env) if mcp_env else None
    run_env = site_ai_agent_env()
    run_env.update(effective_mcp_env or {})
    attempts: list[dict[str, object]] = []
    strict_config_ignored_fields: list[str] = []

    def run_attempt(kind: str, attempt_argv: list[str]) -> Any:
        started = time.perf_counter()
        try:
            proc = run_process_tree(
                attempt_argv,
                input=prompt,
                timeout=effective_timeout,
                env=run_env,
            )
        except subprocess.TimeoutExpired as exc:
            attempts.append(_timeout_attempt_metrics(kind, exc, started))
            timeout_metrics = _codex_turn_metrics(
                model_audit=model_audit,
                prompt=prompt,
                output_schema=output_schema,
                final="",
                effective_model=effective_model,
                effective_profile=effective_profile,
                overrides=overrides,
                effective_mcp_env=effective_mcp_env,
                sandbox=sandbox,
                strict_config_ignored_fields=strict_config_ignored_fields,
                effective_timeout=effective_timeout,
                attempts=attempts,
            )
            timeout_metrics["timed_out"] = True
            raise CodexAgentTurnError(
                f"codex agent turn timed out after {effective_timeout:g}s",
                metrics=timeout_metrics,
                timed_out=True,
            ) from exc
        attempts.append(_attempt_metrics(kind, proc, started))
        return proc

    with tempfile.TemporaryDirectory(prefix="wa-siteai-turn-") as tmp:
        schema_path = Path(tmp) / "control_schema.json"
        out_path = Path(tmp) / "envelope.json"
        schema_path.write_text(json.dumps(output_schema, ensure_ascii=False), encoding="utf-8")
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
            "-c", 'approval_policy="never"',
        ]
        if phase == "write":
            argv.append("--skip-git-repo-check")
        for directory in add_dirs or []:
            argv += ["--add-dir", directory]
        if effective_profile:
            argv += ["-p", effective_profile]
        append_codex_config_flags(argv, overrides)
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
            active_argv = [item for item in argv if item != "--strict-config"]
            proc = run_attempt("local_config_compat", active_argv)
        final = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
        if not final.strip() and resume_session:
            out_path.unlink(missing_ok=True)
            fresh_argv = [item for item in active_argv]
            resume_index = fresh_argv.index("resume")
            fresh_argv = fresh_argv[:resume_index] + ["-"]
            proc = run_attempt("fresh_fallback", fresh_argv)
            final = out_path.read_text(encoding="utf-8") if out_path.exists() else ""
    turn_metrics = _codex_turn_metrics(
        model_audit=model_audit,
        prompt=prompt,
        output_schema=output_schema,
        final=final,
        effective_model=effective_model,
        effective_profile=effective_profile,
        overrides=overrides,
        effective_mcp_env=effective_mcp_env,
        sandbox=sandbox,
        strict_config_ignored_fields=strict_config_ignored_fields,
        effective_timeout=effective_timeout,
        attempts=attempts,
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
        session_id=_session_id_from_events(proc.stdout) or resume_session,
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
        "model": model,
        "reasoning_effort": reasoning_effort,
        "profile": profile,
        "override_keys": sorted(item.split("=", 1)[0].strip() for item in overrides),
        "mcp_env_names": sorted(mcp_env or {}),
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
    effective_timeout: float,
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
        "mcp_tool_transport": "unified_exec",
        "timeout_seconds": effective_timeout,
        **aggregate,
        "attempts": attempts,
    }


def _reject_reserved_overrides(overrides: list[str]) -> None:
    reserved = {"model", "model_reasoning_effort"}
    conflicts = sorted(
        item.split("=", 1)[0].strip()
        for item in overrides
        if item.split("=", 1)[0].strip() in reserved
    )
    if conflicts:
        raise CodexAgentTurnError(
            "site-ai model settings are fixed; remove config override(s): "
            + ", ".join(conflicts)
        )


def _attempt_metrics(kind: str, proc: Any, started: float) -> dict[str, object]:
    return {
        "kind": kind,
        "returncode": int(proc.returncode),
        "elapsed_seconds": time.perf_counter() - started,
        **parse_codex_jsonl_telemetry(proc.stdout),
    }


def _timeout_attempt_metrics(
    kind: str,
    exc: subprocess.TimeoutExpired,
    started: float,
) -> dict[str, object]:
    stdout = _subprocess_text(exc.stdout if exc.stdout is not None else exc.output)
    return {
        "kind": kind,
        "returncode": None,
        "timed_out": True,
        "elapsed_seconds": time.perf_counter() - started,
        **parse_codex_jsonl_telemetry(stdout),
    }


def _subprocess_text(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value or "")


def _aggregate_attempts(attempts: list[dict[str, object]]) -> dict[str, object]:
    usage: Counter[str] = Counter()
    event_types: Counter[str] = Counter()
    completed_item_types: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    event_count = 0
    tool_call_count = 0
    elapsed = 0.0
    for attempt in attempts:
        elapsed += float(attempt.get("elapsed_seconds") or 0.0)
        event_count += int(attempt.get("event_count") or 0)
        tool_call_count += int(attempt.get("tool_call_count") or 0)
        raw_usage = attempt.get("usage")
        if isinstance(raw_usage, dict):
            for key, value in raw_usage.items():
                if key != "total_tokens" and isinstance(value, int):
                    usage[key] += value
        for field, counter in (
            ("event_type_counts", event_types),
            ("completed_item_type_counts", completed_item_types),
            ("tool_name_counts", tools),
            ("tool_error_name_counts", tool_errors),
        ):
            raw_counts = attempt.get(field)
            if isinstance(raw_counts, dict):
                for key, value in raw_counts.items():
                    if isinstance(value, int):
                        counter[str(key)] += value
    input_tokens = int(usage["input_tokens"])
    cached_tokens = int(usage["cached_input_tokens"])
    return {
        "attempt_count": len(attempts),
        "resume_attempted": any(item.get("kind") == "resume" for item in attempts),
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
