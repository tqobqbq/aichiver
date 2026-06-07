from __future__ import annotations

import json
import os
import signal
import subprocess
from collections.abc import Mapping
from contextlib import suppress
from typing import Any


DISABLED_AGENT_DATABASE_URL = "postgresql+psycopg://site_ai_agent_disabled:disabled@127.0.0.1:1/webarchiver"
AGENT_DATABASE_URL_ENV = "WEBARCHIVER_SITE_AI_AGENT_DATABASE_URL"
CODEX_CONFIG_OVERRIDES_ENV = "WEBARCHIVER_CODEX_CONFIG_OVERRIDES_JSON"


class CliRuntimeConfigError(ValueError):
    pass


SANDBOX_PROVIDER_ENV = "WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER"
_SUPPORTED_SANDBOX_PROVIDERS = frozenset({"none"})
_KNOWN_SANDBOX_PROVIDERS = frozenset({"none", "container", "bubblewrap"})


def resolve_sandbox_provider(raw: str | None = None) -> str:
    """Validate ``WEBARCHIVER_LLM_CLI_SANDBOX_PROVIDER`` (fail-closed).

    v1 supports only ``none`` (§13.7: codex's own sandbox is the write boundary;
    the outer container/bubblewrap sandbox is deferred). A known-but-unimplemented
    provider raises rather than silently running unsandboxed; an unknown value also
    raises.
    """
    value = (raw if raw is not None else os.environ.get(SANDBOX_PROVIDER_ENV, "")).strip().lower() or "none"
    if value in _SUPPORTED_SANDBOX_PROVIDERS:
        return value
    if value in _KNOWN_SANDBOX_PROVIDERS:
        raise CliRuntimeConfigError(f"{SANDBOX_PROVIDER_ENV}={value!r} is not enabled in v1 (design §13.7); use 'none'")
    raise CliRuntimeConfigError(f"unknown {SANDBOX_PROVIDER_ENV}: {value!r}")


def wrap_with_sandbox(argv: list[str], *, provider: str | None = None) -> list[str]:
    """Outer-sandbox seam. Validates the provider; v1 ('none') returns argv unchanged."""
    resolve_sandbox_provider(provider)
    return argv


def codex_config_overrides(raw: str | None = None) -> list[str]:
    text = (raw if raw is not None else os.environ.get(CODEX_CONFIG_OVERRIDES_ENV, "")).strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CliRuntimeConfigError(f"{CODEX_CONFIG_OVERRIDES_ENV} must be valid JSON") from exc
    if isinstance(payload, Mapping):
        return [f"{key}={_codex_config_value(value)}" for key, value in sorted(payload.items())]
    if isinstance(payload, list):
        values: list[str] = []
        for item in payload:
            if not isinstance(item, str) or "=" not in item or not item.strip():
                raise CliRuntimeConfigError(f"{CODEX_CONFIG_OVERRIDES_ENV} list items must be key=value strings")
            values.append(item.strip())
        return values
    raise CliRuntimeConfigError(f"{CODEX_CONFIG_OVERRIDES_ENV} must be a JSON object or string list")


def append_codex_config_flags(argv: list[str], overrides: list[str] | None = None) -> list[str]:
    for item in overrides if overrides is not None else codex_config_overrides():
        argv += ["-c", item]
    return argv


def run_process_tree(
    argv: list[str],
    *,
    input: str,
    timeout: float,
    env: Mapping[str, str],
    cwd: str | None = None,
) -> subprocess.CompletedProcess[str]:
    argv = wrap_with_sandbox(argv)  # honor + fail-closed validate the outer-sandbox config
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=dict(env),
        cwd=cwd,
        start_new_session=True,
    )
    try:
        stdout, stderr = proc.communicate(input=input, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _kill_process_group(proc.pid, signal.SIGTERM)
        try:
            stdout, stderr = proc.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc.pid, signal.SIGKILL)
            stdout, stderr = proc.communicate()
        raise subprocess.TimeoutExpired(argv, timeout, output=stdout, stderr=stderr) from exc
    finally:
        _kill_process_group(proc.pid, signal.SIGTERM)
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


# -- Claude Code CLI transport (peer of codex; see site_ai/agent_claude.py) ---------
_CLAUDE_PERMISSION_FOR_SANDBOX = {"read-only": "plan", "workspace-write": "acceptEdits"}


def claude_permission_mode(sandbox: str) -> str:
    """Map the codex sandbox vocabulary onto a Claude Code ``--permission-mode``.

    Claude Code has no OS write-sandbox flag; ``plan`` keeps a read-only/explore
    posture and ``acceptEdits`` lets it edit within its cwd + ``--add-dir`` roots.
    Draft confinement is enforced backend-agnostically by the post-turn symlink/size
    asserts and realpath guards (see design §13.7).
    """
    return _CLAUDE_PERMISSION_FOR_SANDBOX.get(sandbox, "plan")


def build_claude_argv(
    *,
    schema_path: str,
    permission_mode: str,
    add_dirs: list[str] | None = None,
    model: str | None = None,
    resume_session: str | None = None,
) -> list[str]:
    """``claude -p`` argv with structured output; prompt is fed on stdin."""
    argv = [
        "claude", "-p",
        "--output-format", "json",
        "--json-schema", schema_path,
        "--permission-mode", permission_mode,
    ]
    for directory in add_dirs or []:
        argv += ["--add-dir", directory]
    if model:
        argv += ["--model", model]
    if resume_session:
        argv += ["--resume", resume_session]
    return argv


def parse_claude_result(stdout: str) -> tuple[str | None, str | None]:
    """Extract ``(result_json, session_id)`` from ``claude --output-format json`` stdout.

    The result message wraps the schema-constrained output in ``result`` (a JSON
    object or a JSON string) plus a ``session_id``. Returns ``(None, ...)`` on an
    error envelope or unusable result so the caller can fail closed / retry fresh.
    """
    envelope: dict[str, Any] | None = None
    text = (stdout or "").strip()
    for candidate in (text, *text.splitlines()):
        candidate = candidate.strip()
        if not candidate.startswith("{"):
            continue
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict) and ("result" in parsed or "session_id" in parsed):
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


def site_ai_agent_env(
    *,
    base_env: Mapping[str, str] | None = None,
    agent_database_url: str | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base_env is None else base_env)
    low_privilege_url = (agent_database_url if agent_database_url is not None else env.get(AGENT_DATABASE_URL_ENV, "")).strip()
    env["WEBARCHIVER_DATABASE_URL"] = low_privilege_url or DISABLED_AGENT_DATABASE_URL
    env.pop("WEBARCHIVER_TRIAL_DATABASE_URL", None)
    env["WEBARCHIVER_SITE_AI_AGENT_DB_ENV"] = "enabled" if low_privilege_url else "disabled"
    return env


def _kill_process_group(pid: int, sig: int) -> None:
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, sig)


def _codex_config_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)
