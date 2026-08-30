"""Direct, zero-MCP Codex transport for one strict authoring turn."""

from __future__ import annotations

import json
import math
import os
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import aichiver.site_ai.authoring.agents.codex.errors as errors
import aichiver.site_ai.authoring.agents.codex.home as home
import aichiver.site_ai.authoring.agents.codex.native_runtime as native_runtime
import aichiver.site_ai.authoring.agents.codex.permissions as permissions
import aichiver.site_ai.authoring.agents.codex.policy as policy
import aichiver.site_ai.authoring.agents.codex.provider as provider
import aichiver.site_ai.authoring.agents.codex.stream_budget as stream_budget
import aichiver.site_ai.authoring.agents.codex.telemetry as telemetry
from aichiver.site_ai.authoring.agents.terminal import (
    parse_control_envelope_json,
    parse_discovery_envelope_json,
)
from aichiver.site_ai.authoring.agents.supervisor import AgentTurnResult
from aichiver.site_ai.authoring.process.tree import run_process_tree
from aichiver.site_ai.package.asset_lock import AuthoringProcessHandoff


def _reject_phase_field(output_schema: Mapping[str, object]) -> None:
    properties = output_schema.get("properties")
    required = output_schema.get("required")
    if (
        isinstance(properties, Mapping)
        and "phase" in properties
        or isinstance(required, list)
        and "phase" in required
    ):
        raise errors.CodexAgentTurnError(
            "site-ai Codex output schema must not expose a phase field"
        )


def _direct_environment(values: Mapping[str, str] | None) -> dict[str, str]:
    if not isinstance(values, Mapping) or not values:
        raise errors.CodexAgentTurnError(
            "site-ai direct authoring environment is required"
        )
    environment = {str(name): str(value) for name, value in values.items()}
    if any(
        not name
        or not value
        or "\x00" in name
        or "\x00" in value
        or "=" in name
        for name, value in environment.items()
    ):
        raise errors.CodexAgentTurnError(
            "site-ai direct authoring environment is invalid"
        )
    return environment


def _direct_paths(
    values: Sequence[str | Path] | None,
    *,
    label: str,
) -> tuple[Path, ...]:
    paths: list[Path] = []
    for raw_path in values or ():
        path = Path(raw_path).expanduser()
        if not path.is_absolute() or path.is_symlink():
            raise errors.CodexAgentTurnError(
                f"site-ai direct {label} paths must be absolute non-symlink paths"
            )
        resolved = path.resolve(strict=False)
        if resolved not in paths:
            paths.append(resolved)
    if not paths:
        raise errors.CodexAgentTurnError(f"site-ai direct {label} paths are required")
    return tuple(paths)


def _turn_metrics(
    *,
    model_audit: Mapping[str, object],
    prompt: str,
    output_schema: Mapping[str, object],
    final: str,
    attempt: Mapping[str, object] | None,
    budget: Mapping[str, object],
    elapsed_seconds: float,
) -> dict[str, object]:
    attempt_payload = dict(attempt or {})
    usage = attempt_payload.get("usage")
    return {
        "profile": "aichiver-codex-direct-turn-v1",
        **dict(model_audit),
        "model_invoked": bool(final.strip())
        or attempt_payload.get("model_invoked") is True,
        "prompt_chars": len(prompt),
        "prompt_bytes": len(prompt.encode("utf-8")),
        "output_schema_bytes": len(
            json.dumps(
                output_schema,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ),
        "final_message_chars": len(final),
        "final_message_bytes": len(final.encode("utf-8")),
        "elapsed_seconds": elapsed_seconds,
        "turn_count": 1,
        "tool_call_count": int(attempt_payload.get("tool_call_count") or 0),
        "tool_name_counts": dict(attempt_payload.get("tool_name_counts") or {}),
        "tool_error_name_counts": dict(
            attempt_payload.get("tool_error_name_counts") or {}
        ),
        "event_type_counts": dict(attempt_payload.get("event_type_counts") or {}),
        "usage": dict(usage) if isinstance(usage, Mapping) else {},
        "usage_accounting_complete": budget.get("usage_accounting_complete")
        is True,
        "stream_budget": dict(budget),
        "budget_exhausted": budget.get("exhausted") is True,
        "provider_stall": budget.get("progress_timed_out") is True,
        "inconclusive": budget.get("evaluation_classification") == "inconclusive",
        "stop_reason": budget.get("stop_reason"),
        "attempts": [attempt_payload] if attempt_payload else [],
    }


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
    read_paths: Sequence[str | Path] | None = None,
    write_paths: Sequence[str | Path] | None = None,
    authoring_env: Mapping[str, str] | None = None,
    network_enabled: bool = True,
    network_domains: tuple[str, ...] = (),
    unix_sockets: tuple[str | Path, ...] = (),
    timeout: float | None = None,
    deadline_monotonic: float | None = None,
    allow_incomplete_resume: bool = False,
    authoring_handoff: AuthoringProcessHandoff | None = None,
    authoring_cgroup_root: str | Path | None = None,
    validation_revision: bool = False,
) -> AgentTurnResult:
    """Run Codex in the candidate with direct SQL/files/network capabilities."""

    if phase not in {"authoring", "discovery"}:
        raise errors.CodexAgentTurnError(
            "site-ai Codex phase must be 'authoring' or 'discovery'"
        )
    discovery = phase == "discovery"
    expected_sandbox = "read-only" if discovery else "workspace-write"
    if sandbox != expected_sandbox:
        raise errors.CodexAgentTurnError(
            f"site-ai Codex {phase} requires sandbox={expected_sandbox}"
        )
    if not discovery and network_enabled is not True:
        raise errors.CodexAgentTurnError(
            "site-ai Codex authoring requires direct network access"
        )
    if profile is not None and profile.strip():
        raise errors.CodexAgentTurnError("site-ai Codex profiles are forbidden")
    if (authoring_handoff is None) != (authoring_cgroup_root is None):
        raise errors.CodexAgentTurnError(
            "authoring handoff and cgroup root must be supplied together"
        )
    if not discovery and allow_incomplete_resume is not True:
        raise errors.CodexAgentTurnError(
            "site-ai Codex transport requires same-session recovery support"
        )
    if type(validation_revision) is not bool:
        raise errors.CodexAgentTurnError("validation_revision must be bool")
    _reject_phase_field(output_schema)
    direct_environment = {} if discovery else _direct_environment(authoring_env)
    direct_read_paths = (
        () if discovery else _direct_paths(read_paths, label="read")
    )
    direct_write_paths = (
        () if discovery else _direct_paths(write_paths, label="write")
    )
    workspace = Path(cwd).expanduser().resolve(strict=True)
    if not workspace.is_dir() or workspace.is_symlink():
        raise errors.CodexAgentTurnError("candidate workspace is unavailable")
    if not discovery and (
        direct_write_paths[0] != workspace or network_domains != ("*",)
    ):
        raise errors.CodexAgentTurnError(
            "site-ai direct authoring write/network scope is invalid"
        )

    raw_home = (
        os.fspath(codex_home)
        if codex_home is not None
        else os.environ.get(home.SITE_AI_CODEX_HOME_ENV, "").strip()
    )
    if not raw_home:
        raise errors.CodexAgentTurnError("site-ai isolated Codex home is required")
    isolated_home = Path(raw_home).expanduser()
    if not isolated_home.is_absolute():
        raise errors.CodexAgentTurnError("isolated Codex home must be absolute")
    isolated_home = isolated_home.resolve(strict=False)
    if home._paths_overlap(workspace, isolated_home):
        raise errors.CodexAgentTurnError(
            "isolated Codex home must be outside the candidate workspace"
        )
    home_audit = home.prepare_site_ai_codex_home(isolated_home)
    native_helper = native_runtime._resolve_native_codex_helper()
    native_executable = str(native_helper)
    if anonymous_cli_runtime:
        native_helper, _native_root = native_runtime._prepare_anonymous_codex_native_runtime(
            isolated_home,
            native_helper,
        )
        native_executable = str(native_helper)

    model_policy = policy._validated_model_policy(model, reasoning_effort)
    effective_model = str(model_policy["model"])
    effective_effort = str(model_policy["reasoning_effort"])
    effective_timeout = policy._resolve_turn_timeout(timeout)
    if deadline_monotonic is not None:
        if isinstance(deadline_monotonic, bool):
            raise errors.CodexAgentTurnError("deadline_monotonic is invalid")
        try:
            remaining = float(deadline_monotonic) - time.monotonic()
        except (TypeError, ValueError) as exc:
            raise errors.CodexAgentTurnError("deadline_monotonic is invalid") from exc
        if not math.isfinite(remaining):
            raise errors.CodexAgentTurnError("deadline_monotonic is invalid")
        effective_timeout = (
            max(0.0, remaining)
            if effective_timeout is None
            else min(effective_timeout, max(0.0, remaining))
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
        network_enabled=network_enabled,
        additional_read_paths=direct_read_paths,
        additional_write_paths=direct_write_paths[1:],
        allowed_network_domains=network_domains,
        allowed_unix_sockets=unix_sockets,
    )
    capability_profile = (
        "discovery" if discovery else "repair" if validation_revision else "authoring"
    )
    model_audit = {
        "model": effective_model,
        "reasoning_effort": effective_effort,
        "model_policy": model_policy,
        "anonymous_cli_runtime": anonymous_cli_runtime,
        "capability_profile": capability_profile,
        "candidate_workspace_write": not discovery,
        "direct_application_sql": not discovery,
        "direct_packfile_read": not discovery,
        "direct_network": network_enabled,
        "custom_mcp_servers": 0,
        "direct_environment_names": sorted(direct_environment),
        "additional_write_paths": max(0, len(direct_write_paths) - 1),
        **permission_audit,
        **home_audit,
    }
    run_env = provider.build_site_ai_codex_subprocess_env(
        codex_home=isolated_home,
        home=isolated_home.parent,
        authoring_env=direct_environment or None,
    )
    visible_shell_names = {
        *direct_environment,
        *provider._SITE_AI_CODEX_TRANSPORT_ENV_NAMES,
    }
    hidden_env_names = provider.codex_shell_environment_exclusions(
        run_env,
        visible=visible_shell_names,
    )
    stream_configuration = stream_budget._validated_stream_budget()
    watchdog = stream_budget._CodexStreamBudgetWatchdog(
        stream_configuration,
        codex_home=isolated_home,
    )

    with tempfile.TemporaryDirectory(prefix="wa-siteai-direct-") as raw_temp:
        temp = Path(raw_temp)
        schema_path = temp / "control-schema.json"
        output_path = temp / "terminal.json"
        schema_path.write_text(
            json.dumps(output_schema, ensure_ascii=False),
            encoding="utf-8",
        )
        argv = [
            native_executable,
            "exec",
            "--strict-config",
            "--cd",
            str(workspace),
            "--output-schema",
            str(schema_path),
            "--output-last-message",
            str(output_path),
            "--json",
            "--enable",
            "unified_exec",
            "--disable",
            "shell_snapshot",
            "--skip-git-repo-check",
        ]
        argv += permissions._site_ai_codex_tool_guard_flags(
            validation_revision=validation_revision
        )
        for feature in permissions.SITE_AI_CODEX_ENABLED_FEATURES:
            argv += ["--enable", feature]
        for feature in permissions.SITE_AI_CODEX_DISABLED_FEATURES:
            argv += ["--disable", feature]
        argv += permissions._site_ai_codex_app_policy_flags()
        argv += permissions._site_ai_codex_skill_isolation_flags()
        policy.append_codex_config_flags(argv, overrides)
        argv += [
            "-c",
            'approval_policy="never"',
            "-c",
            'web_search="' + ("disabled" if discovery else "live") + '"',
            *permission_flags,
            "-c",
            "shell_environment_policy.exclude="
            + json.dumps(hidden_env_names, separators=(",", ":")),
            "-m",
            effective_model,
            "-c",
            f'model_reasoning_effort="{effective_effort}"',
            "-c",
            "mcp_servers={}",
        ]
        argv += ["resume", resume_session, "-"] if resume_session else ["-"]

        started = time.perf_counter()
        attempt: dict[str, object] | None = None
        final = ""
        try:
            if effective_timeout is not None and effective_timeout <= 0:
                raise subprocess.TimeoutExpired(argv, effective_timeout)
            watchdog.begin_attempt(resume_session)
            watchdog.mark_observer_attached()
            run_kwargs: dict[str, object] = {
                "input": prompt,
                "timeout": effective_timeout,
                "env": run_env,
                "cwd": str(workspace),
                "stdout_line_observer": watchdog.observe,
            }
            if authoring_handoff is not None:
                run_kwargs["authoring_handoff"] = authoring_handoff
                run_kwargs["authoring_cgroup_root"] = authoring_cgroup_root
            proc = run_process_tree(argv, **run_kwargs)
            watchdog.refresh()
            watchdog.checkpoint()
            attempt = telemetry._attempt_metrics(
                "resume" if resume_session else "fresh",
                proc,
                started,
            )
            final = (
                output_path.read_text(encoding="utf-8")
                if output_path.exists()
                else ""
            )
        except (subprocess.TimeoutExpired, errors._CodexStreamProgressTimeout) as exc:
            budget = watchdog.snapshot()
            metrics = _turn_metrics(
                model_audit=model_audit,
                prompt=prompt,
                output_schema=output_schema,
                final="",
                attempt=None,
                budget=budget,
                elapsed_seconds=time.perf_counter() - started,
            )
            metrics.update({"timed_out": True, "inconclusive": True})
            raise errors.CodexAgentTurnError(
                "site-ai Codex direct turn timed out",
                metrics=metrics,
                timed_out=True,
                inconclusive=True,
            ) from exc
        except errors._CodexStreamBudgetExceeded as exc:
            budget = watchdog.snapshot()
            metrics = _turn_metrics(
                model_audit=model_audit,
                prompt=prompt,
                output_schema=output_schema,
                final="",
                attempt=None,
                budget=budget,
                elapsed_seconds=time.perf_counter() - started,
            )
            raise errors.CodexAgentTurnError(
                "site-ai Codex direct turn exhausted its stream budget",
                metrics=metrics,
                budget_exhausted=True,
                inconclusive=True,
            ) from exc

        budget = watchdog.snapshot()
        metrics = _turn_metrics(
            model_audit=model_audit,
            prompt=prompt,
            output_schema=output_schema,
            final=final,
            attempt=attempt,
            budget=budget,
            elapsed_seconds=time.perf_counter() - started,
        )
        session_id = telemetry.session_id_from_events(proc.stdout)
        if resume_session and session_id and session_id != resume_session:
            metrics["session_identity_mismatch"] = True
            raise errors.CodexAgentTurnError(
                "site-ai Codex continuation changed session identity",
                metrics=metrics,
            )
        if proc.returncode != 0:
            raise errors.CodexAgentTurnError(
                f"site-ai Codex direct turn failed (rc={proc.returncode})",
                metrics=metrics,
            )
        if not final.strip():
            raise errors.CodexAgentTurnError(
                "site-ai Codex direct turn produced no terminal JSON",
                metrics=metrics,
            )
        try:
            envelope = (
                parse_discovery_envelope_json(final)
                if discovery
                else parse_control_envelope_json(final)
            )
        except Exception as exc:
            raise errors.CodexAgentTurnError(
                "site-ai Codex direct turn produced invalid terminal JSON",
                metrics=metrics,
            ) from exc
        if not (session_id or resume_session):
            raise errors.CodexAgentTurnError(
                "site-ai Codex direct turn produced no session identity",
                metrics=metrics,
            )
        return AgentTurnResult(
            envelope=envelope,
            session_id=session_id or resume_session,
            metrics=metrics,
        )


__all__ = ["codex_agent_turn"]
