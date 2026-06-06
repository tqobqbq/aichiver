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
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=dict(env),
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
