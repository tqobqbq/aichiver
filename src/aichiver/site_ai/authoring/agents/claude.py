"""Claude Code CLI transport for supervised site-AI turns.

``cwd`` and Claude's permission modes are process/tool configuration, not an OS
filesystem boundary.  Until an outer Landlock/bubblewrap-style boundary passes a
write-inside/deny-outside canary, autonomous ``workspace-write`` turns are rejected
before the CLI starts.  ``read-only``/``plan`` remains available for calls that do
not attach the mutable autonomous-build MCP surface.

Like :mod:`agent_codex`, the subprocess runs in its own process group (cleaned up
after each hard permission boundary) and uses the low-privilege agent DB env. Argv
construction and stdout parsing are unit-tested without spawning a real CLI.

The binary defaults to ``claude`` but honors ``AICHIVER_CLAUDE_BIN`` so an
operator can point at the ``claude1`` wrapper used by the local ``claudeok``
alias without shell-alias inheritance. Turn timeouts match the Codex transport:
``None`` means unbounded; ``AICHIVER_LLM_CLI_TIMEOUT_SECONDS`` is the only
default override.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from aichiver.site_ai.authoring.agents.lease import parse_control_envelope_json
from aichiver.site_ai.authoring.agents.supervisor import AgentTurnResult
from aichiver.site_ai.authoring.process.environment import site_ai_cli_env
from aichiver.site_ai.authoring.process.runtime import CliRuntimeConfigError
from aichiver.site_ai.authoring.process.tree import run_process_tree
from aichiver.site_ai.package.asset_lock import AuthoringProcessHandoff


class ClaudeAgentTurnError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: Mapping[str, object] | None = None,
        timed_out: bool = False,
    ) -> None:
        self.metrics = dict(metrics or {})
        self.timed_out = bool(timed_out)
        super().__init__(message)


CLAUDE_WORKSPACE_WRITE_PROFILE = "aichiver-claude-workspace-write-v1"

_CLAUDE_RESULT_SUBTYPES = frozenset(
    {
        "success",
        "error_during_execution",
        "error_max_budget_usd",
        "error_max_structured_output_retries",
        "error_max_turns",
    }
)
_CLAUDE_USAGE_KEYS = (
    "input_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
    "output_tokens",
)
_MAX_TELEMETRY_INTEGER = (1 << 63) - 1


def claude_permission_mode(sandbox: str) -> str:
    """Resolve the only currently safe Claude permission mode."""

    if sandbox == "read-only":
        return "plan"
    if sandbox == "workspace-write":
        raise CliRuntimeConfigError(
            "Claude workspace-write requires a verified OS-level cwd write boundary"
        )
    raise CliRuntimeConfigError(
        "Claude sandbox must be exactly 'read-only' or 'workspace-write'"
    )


def resolve_claude_binary(raw: str | None = None) -> str:
    """Resolve the configured Claude Code CLI binary."""

    value = (
        raw if raw is not None else os.environ.get("AICHIVER_CLAUDE_BIN", "")
    ).strip()
    return value or "claude"


def build_claude_argv(
    *,
    permission_mode: str,
    json_schema: str,
    add_dirs: list[str] | None = None,
    model: str | None = None,
    effort: str | None = None,
    resume_session: str | None = None,
    mcp_config_path: str | None = None,
    allowed_tools: list[str] | None = None,
    binary: str | None = None,
) -> list[str]:
    """Build ``claude -p`` argv; the prompt is supplied on stdin."""

    schema = str(json_schema).strip()
    if not schema:
        raise CliRuntimeConfigError(
            "claude --json-schema requires a non-empty schema document"
        )
    if schema.startswith("/") or schema.startswith("@"):
        raise CliRuntimeConfigError(
            "claude --json-schema must be inline JSON, not a filesystem path"
        )
    argv = [
        resolve_claude_binary(binary),
        "-p",
        "--output-format",
        "json",
        "--json-schema",
        schema,
        "--permission-mode",
        permission_mode,
    ]
    for directory in add_dirs or []:
        argv += ["--add-dir", directory]
    if model:
        argv += ["--model", model]
    if effort:
        argv += ["--effort", effort]
    if mcp_config_path:
        argv += ["--mcp-config", mcp_config_path, "--strict-mcp-config"]
    for tool in allowed_tools or []:
        argv += ["--allowedTools", tool]
    if resume_session:
        argv += ["--resume", resume_session]
    return argv


def parse_claude_result(stdout: str) -> tuple[str | None, str | None]:
    """Extract the result JSON and session id from Claude's result envelope."""

    text = (stdout or "").strip()
    envelope: dict[str, Any] | None = None
    for candidate in (text, *reversed(text.splitlines())):
        candidate = candidate.strip()
        if not candidate.startswith("{"):
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and (
            parsed.get("type") == "result" or "result" in parsed
        ):
            envelope = parsed
            break
    if envelope is None:
        return None, None
    session_id = envelope.get("session_id")
    session_id = session_id if isinstance(session_id, str) and session_id else None
    if envelope.get("is_error"):
        return None, session_id
    result = envelope.get("result")
    if isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False), session_id
    if isinstance(result, str) and result.strip():
        return result, session_id
    return None, session_id


def claude_workspace_write_status() -> dict[str, object]:
    """Report the production write capability without implying soft confinement."""

    return {
        "profile": CLAUDE_WORKSPACE_WRITE_PROFILE,
        "status": "not_ready",
        "workspace_write_enabled": False,
        "os_write_boundary_verified": False,
        "canary_verified": False,
        "fail_closed": True,
        "reason": "verified_os_write_isolation_unavailable",
    }


def _resolve_turn_timeout(value: float | None) -> float | None:
    """Mirror Codex: explicit value, then env, else unbounded (None)."""
    source: object = value
    source_name = "timeout"
    if source is None:
        raw = os.environ.get("AICHIVER_LLM_CLI_TIMEOUT_SECONDS", "").strip()
        if raw:
            source = raw
            source_name = "AICHIVER_LLM_CLI_TIMEOUT_SECONDS"
        else:
            return None
    if isinstance(source, bool):
        raise ClaudeAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        )
    try:
        timeout = float(source)
    except (TypeError, ValueError) as exc:
        raise ClaudeAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        ) from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise ClaudeAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        )
    return timeout


def claude_agent_turn(
    *,
    phase: str,
    sandbox: str,
    cwd: str | Path,
    resume_session: str | None,
    prompt: str,
    output_schema: dict[str, Any],
    model: str | None = None,
    add_dirs: list[str] | None = None,
    mcp_env: dict[str, str] | None = None,
    timeout: float | None = None,
    authoring_handoff: AuthoringProcessHandoff | None = None,
    authoring_cgroup_root: str | Path | None = None,
) -> AgentTurnResult:
    if phase != "build":
        raise ClaudeAgentTurnError("site-ai Claude phase must be exactly 'build'")
    if (authoring_handoff is None) != (authoring_cgroup_root is None):
        raise ClaudeAgentTurnError(
            "authoring handoff and host-only cgroup root must be supplied together"
        )
    _reject_phase_field(output_schema)
    if sandbox == "workspace-write":
        status = claude_workspace_write_status()
        raise ClaudeAgentTurnError(
            "site-ai Claude workspace-write is disabled because no verified "
            "OS-level cwd write boundary is implemented",
            metrics={
                "provider": "claude",
                "model_invoked": False,
                **status,
            },
        )
    if sandbox != "read-only":
        raise ClaudeAgentTurnError(
            "site-ai Claude sandbox must be exactly 'read-only' or 'workspace-write'",
            metrics={"provider": "claude", "model_invoked": False},
        )
    if mcp_env:
        raise ClaudeAgentTurnError(
            "read-only Claude turns cannot attach the mutable autonomous-build MCP surface",
            metrics={"provider": "claude", "model_invoked": False},
        )
    effective_model = (
        model if model is not None else os.environ.get("AICHIVER_CLAUDE_MODEL", "")
    ).strip() or None
    effective_effort = os.environ.get("AICHIVER_CLAUDE_EFFORT", "").strip() or None
    effective_timeout = _resolve_turn_timeout(timeout)
    effective_binary = resolve_claude_binary()
    permission_mode = claude_permission_mode(sandbox)
    schema_json = json.dumps(output_schema, ensure_ascii=False, separators=(",", ":"))
    run_env = site_ai_cli_env()
    started = time.monotonic()
    argv = build_claude_argv(
        json_schema=schema_json,
        permission_mode=permission_mode,
        add_dirs=add_dirs,
        model=effective_model,
        effort=effective_effort,
        resume_session=resume_session,
        binary=effective_binary,
    )
    try:
        run_kwargs: dict[str, object] = {
            "input": prompt,
            "timeout": effective_timeout,
            "env": run_env,
            "cwd": str(cwd),
        }
        if authoring_handoff is not None:
            run_kwargs["authoring_handoff"] = authoring_handoff
            run_kwargs["authoring_cgroup_root"] = authoring_cgroup_root
        proc = run_process_tree(argv, **run_kwargs)
    except subprocess.TimeoutExpired as exc:
        metrics = _claude_turn_metrics(
            stdout=exc.output,
            started=started,
            prompt=prompt,
            model_invoked=False,
            timed_out=True,
            timeout_seconds=effective_timeout,
        )
        raise ClaudeAgentTurnError(
            "claude agent turn timed out",
            metrics=metrics,
            timed_out=True,
        ) from exc
    except OSError as exc:
        raise ClaudeAgentTurnError(
            f"claude agent process could not start ({type(exc).__name__})",
            metrics=_claude_turn_metrics(
                started=started,
                prompt=prompt,
                model_invoked=False,
            ),
        ) from exc
    result_json, session_id = parse_claude_result(proc.stdout)
    metrics = _claude_turn_metrics(
        stdout=proc.stdout,
        started=started,
        prompt=prompt,
        model_invoked=proc.returncode == 0 and result_json is not None,
        returncode=proc.returncode,
    )
    if proc.returncode != 0:
        raise ClaudeAgentTurnError(
            f"claude agent turn failed (rc={proc.returncode})",
            metrics=metrics,
        )
    if resume_session and session_id and session_id != resume_session:
        metrics["session_identity_mismatch"] = True
        raise ClaudeAgentTurnError(
            "claude agent continuation changed session identity",
            metrics=metrics,
        )
    if result_json is None:
        raise ClaudeAgentTurnError(
            "claude agent turn produced no control envelope",
            metrics=metrics,
        )
    try:
        envelope = parse_control_envelope_json(result_json)
    except Exception as exc:
        raise ClaudeAgentTurnError(
            "claude agent turn produced an invalid control envelope",
            metrics=metrics,
        ) from exc
    return AgentTurnResult(
        envelope=envelope,
        session_id=session_id or resume_session,
        metrics=metrics,
    )


def _claude_turn_metrics(
    *,
    started: float,
    prompt: str,
    model_invoked: bool,
    stdout: object = "",
    returncode: int | None = None,
    timed_out: bool = False,
    timeout_seconds: float | None = None,
) -> dict[str, object]:
    metrics: dict[str, object] = {
        "provider": "claude",
        "model_invoked": model_invoked,
        "prompt_chars": len(prompt),
        "elapsed_seconds": max(0.0, time.monotonic() - started),
        "timed_out": timed_out,
    }
    if returncode is not None:
        metrics["returncode"] = int(returncode)
    if timeout_seconds is not None:
        metrics["timeout_seconds"] = timeout_seconds
    envelope = _claude_result_envelope(stdout)
    if envelope is None:
        return metrics
    subtype = envelope.get("subtype")
    if isinstance(subtype, str):
        metrics["subtype"] = (
            subtype if subtype in _CLAUDE_RESULT_SUBTYPES else "unknown"
        )
    if isinstance(envelope.get("is_error"), bool):
        metrics["is_error"] = envelope["is_error"]
    for name in ("duration_ms", "duration_api_ms", "num_turns"):
        value = _non_negative_telemetry_int(envelope.get(name))
        if value is not None:
            metrics[name] = value
    raw_usage = envelope.get("usage")
    if isinstance(raw_usage, Mapping):
        usage = {
            name: value
            for name in _CLAUDE_USAGE_KEYS
            if (value := _non_negative_telemetry_int(raw_usage.get(name))) is not None
        }
        if usage:
            metrics["usage"] = usage
            if any(usage.values()):
                metrics["model_invoked"] = True
    if int(metrics.get("num_turns") or 0) > 0:
        metrics["model_invoked"] = True
    return metrics


def _claude_result_envelope(stdout: object) -> Mapping[str, object] | None:
    if isinstance(stdout, bytes):
        text = stdout.decode("utf-8", errors="replace")
    elif isinstance(stdout, str):
        text = stdout
    else:
        return None
    stripped = text.strip()
    for candidate in (stripped, *reversed(stripped.splitlines())):
        if not candidate.lstrip().startswith("{"):
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and (
            parsed.get("type") == "result" or "result" in parsed
        ):
            return parsed
    return None


def _non_negative_telemetry_int(value: object) -> int | None:
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and 0 <= value <= _MAX_TELEMETRY_INTEGER
    ):
        return value
    return None


def _reject_phase_field(output_schema: dict[str, Any]) -> None:
    properties = output_schema.get("properties")
    required = output_schema.get("required")
    phase_property = isinstance(properties, dict) and "phase" in properties
    phase_required = isinstance(required, list) and "phase" in required
    if phase_property or phase_required:
        raise ClaudeAgentTurnError(
            "site-ai Claude output schema must not expose a phase field"
        )
