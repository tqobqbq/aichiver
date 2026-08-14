"""Codex-backed transport for the autonomous site-AI supervisor.

Spawns the on-machine agent with ``codex exec`` or ``codex exec resume <session>``
and constrains the final message with the schema supplied by the supervisor. The
autonomous build keeps the same MCP context across a resumed turn; the adapter
only spawns and parses the CLI process.

The process is launched through ``run_process_tree`` so child processes are in a
separate process group and can be cleaned up after each hard permission boundary.
Argv construction is unit-tested.  A named Codex permission profile supplies the
filesystem and direct-network boundary for both fresh and resumed processes.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from collections import Counter
from collections.abc import Mapping
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID

from webarchiver.ai.cli_runtime import (
    CliRuntimeConfigError,
    _codex_item_type_is_tool,
    _session_id_from_events,
    append_codex_config_flags,
    codex_session_token_usage,
    codex_config_overrides,
    codex_mcp_config_flags,
    codex_shell_environment_exclusions,
    parse_codex_jsonl_telemetry,
    run_process_tree,
    site_ai_codex_allowlisted_env,
)
from webarchiver.runtime_safety import (
    SQLALCHEMY_CEXT_RUNTIME_DISABLED,
    SQLALCHEMY_CEXT_RUNTIME_ENV,
    sqlalchemy_cext_disabled_env,
)
from webarchiver.site_ai.agent_lease import parse_control_envelope_json
from webarchiver.site_ai.agent_supervisor import AgentTurnResult
from webarchiver.site_ai.authoring_tool_contract import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    DEFAULT_AUTHORING_TOOL_CALL_LIMIT,
    SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY,
    site_ai_generation_budget_profile,
)
from webarchiver.site_ai.package_asset_lock import AuthoringProcessHandoff
from webarchiver.site_ai.codex_tool_guard import (
    SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS,
    SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES,
    SITE_AI_CODEX_TOOL_GUARD_PROFILE,
    SITE_AI_CODEX_TOOL_GUARD_FRESH,
    SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
    SITE_AI_CODEX_VALIDATION_LOCAL_TOOLS,
    SITE_AI_CODEX_VALIDATION_MCP_TOOLS,
)
from webarchiver.site_ai.model_visibility import (
    ModelVisibleLeakageError,
    audit_codex_jsonl_model_visible_output,
    audit_codex_rollout,
    audit_model_visible_value,
    merge_model_visibility_audits,
    model_boundary_forbidden_values,
)
from webarchiver.site_ai.mcp_runtime import (
    BROKER_SOCKET_ENV,
    BROKER_TOKEN_ENV,
    site_ai_mcp_pythonpath,
    validated_site_ai_mcp_runtime_root,
)
from webarchiver.site_ai.tool_catalog import BUILD_DIRECT_TOOL_NAMES


class CodexAgentTurnError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        metrics: dict[str, object] | None = None,
        timed_out: bool = False,
        budget_exhausted: bool = False,
        inconclusive: bool = False,
    ) -> None:
        self.metrics = dict(metrics or {})
        self.timed_out = bool(timed_out)
        self.budget_exhausted = bool(budget_exhausted)
        self.inconclusive = bool(inconclusive)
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
SITE_AI_CODEX_DEFAULT_REASONING_EFFORT = "xhigh"
SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS = (
    "low",
    "medium",
    "high",
    SITE_AI_CODEX_DEFAULT_REASONING_EFFORT,
    "max",
    "ultra",
)
# Provider capability is a model/effort pair, not two independent allowlists.
# Luna currently rejects ``ultra``; Terra and Sol expose the complete effort
# vocabulary.  Keep the union above for CLI parsing and report schemas, while
# every launch is validated against this model-specific matrix.
SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL = {
    SITE_AI_CODEX_DEFAULT_MODEL: SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS[:-1],
    "gpt-5.6-terra": SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS,
    "gpt-5.6-sol": SITE_AI_CODEX_ALLOWED_REASONING_EFFORTS,
}
SITE_AI_CODEX_REASONING_EFFORT_ENV = "WEBARCHIVER_SITE_AI_CODEX_REASONING_EFFORT"
SITE_AI_CODEX_TIMEOUT_SECONDS: float | None = None
SITE_AI_CODEX_STREAM_BUDGET_PROFILE = "webarchiver-codex-stream-budget-v2"
SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS = DEFAULT_AUTHORING_TOOL_CALL_LIMIT
SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS = 160
SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS = 4096
SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS = 12_000_000
SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS = 1_000_000
SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV = (
    "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS"
)
SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS_ENV = (
    "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS"
)
SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS_ENV = (
    "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS"
)
SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS_ENV = (
    "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS"
)
SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS = 300.0
SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV = (
    "WEBARCHIVER_SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS"
)
SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS = 600.0
SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV = (
    "WEBARCHIVER_SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS"
)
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
# A required MCP process can fail before Codex creates a thread or invokes the
# model.  Retry that transport-only startup once inside the same host-owned
# broker capability; never retry after any provider/session/tool evidence.
SITE_AI_CODEX_MCP_STARTUP_RETRY_LIMIT = 1
SITE_AI_CODEX_PERMISSION_PROFILE = "webarchiver_site_ai_isolated"
SITE_AI_CODEX_PERMISSION_RUNTIME = "minimal_runtime_readonly_workspace"
SITE_AI_CODEX_MCP_SERVER = "webarchiver"
SITE_AI_CODEX_HOME_ENV = "WEBARCHIVER_SITE_AI_CODEX_HOME"
SITE_AI_CODEX_HOME_MARKER = ".webarchiver-site-ai-codex-home.json"
SITE_AI_CODEX_HOME_PROFILE = "webarchiver-site-ai-codex-home-v1"
SITE_AI_CODEX_HOME_MARKER_VERSION = 1
SITE_AI_CODEX_STREAM_BUDGET_STATE = ".webarchiver-site-ai-stream-budget.json"
SITE_AI_CODEX_ANONYMOUS_RUNTIME_DIR = "codex-agent-runtime"
SITE_AI_CODEX_ANONYMOUS_NATIVE_RUNTIME_DIR = "codex-agent-native-runtime"
SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX = "session-"
SITE_AI_CODEX_CODE_MODE_HOST = "codex-code-mode-host"
# ``web_search`` is a root Codex setting, not a model-provider transport
# setting. Non-strict user configurations historically ignored a nested copy;
# keep that one known legacy no-op out of the strict isolated configuration.
# Codex 0.147's documented ``ModelProviderInfo`` schema is deliberately
# narrowed here to inert transport metadata.  Keep this a positive allowlist:
# a future provider field must be reviewed before it can cross from the user's
# Codex home into a run-isolated home.  Authentication remains file-backed
# (copied ``auth.json``) or environment-referenced; direct bearer values and
# executable credential helpers never cross this boundary.
SITE_AI_CODEX_PROVIDER_SCALAR_STRING_KEYS = frozenset(
    {"name", "base_url", "env_key", "wire_api"}
)
SITE_AI_CODEX_PROVIDER_STRING_MAP_KEYS = frozenset(
    {"query_params", "http_headers", "env_http_headers"}
)
SITE_AI_CODEX_PROVIDER_INTEGER_KEYS = frozenset(
    {
        "request_max_retries",
        "stream_max_retries",
        "stream_idle_timeout_ms",
        "websocket_connect_timeout_ms",
    }
)
SITE_AI_CODEX_PROVIDER_BOOLEAN_KEYS = frozenset(
    {
        "requires_openai_auth",
        "supports_websockets",
        "supports_standalone_web_search",
    }
)
SITE_AI_CODEX_PROVIDER_ALLOWED_KEYS = frozenset(
    {
        *SITE_AI_CODEX_PROVIDER_SCALAR_STRING_KEYS,
        *SITE_AI_CODEX_PROVIDER_STRING_MAP_KEYS,
        *SITE_AI_CODEX_PROVIDER_INTEGER_KEYS,
        *SITE_AI_CODEX_PROVIDER_BOOLEAN_KEYS,
    }
)
SITE_AI_CODEX_PROVIDER_FORBIDDEN_KEYS = frozenset(
    {
        "auth",
        "env_key_instructions",
        "experimental_bearer_token",
    }
)
SITE_AI_CODEX_PROVIDER_IGNORED_LEGACY_KEYS = frozenset({"web_search"})
_CODEX_PROVIDER_SENSITIVE_NAME_MARKERS = frozenset(
    {
        "auth",
        "authorization",
        "bearer",
        "cookie",
        "credential",
        "key",
        "password",
        "secret",
        "token",
    }
)
# These are the only user-level root settings copied into the anonymous home.
# Every copied key must be accepted by ``codex exec --strict-config``.  In
# particular, Codex CLI 0.147 ignores the legacy/local
# ``disable_response_storage`` key in ordinary config but rejects it under
# strict config, so promoting that inert value into the isolated home would
# turn a tolerated source setting into a pre-model startup failure.
SITE_AI_CODEX_INHERITED_ROOT_CONFIG_KEYS = frozenset({"service_tier"})
SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY = "openai_base_url"
SITE_AI_CODEX_BUILTIN_OPENAI_API_KEY_ENV = "OPENAI_API_KEY"
SITE_AI_CODEX_INHERITED_FEATURE_CONFIG_KEYS = frozenset(
    {"enable_request_compression"}
)
# The fresh authoring phase enables Codex's built-in web search ("live") so the
# model may research the public target site and existing reference crawlers
# before it writes package code.  The bounded-repair (validation) phase keeps it
# disabled: that phase only applies small, host-audited code fixes and never
# needs the network for search.  Both values are host-fixed per phase and cannot
# be overridden by a candidate or config override.
SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE = "live"
SITE_AI_CODEX_VALIDATION_WEB_SEARCH_MODE = "disabled"
SITE_AI_CODEX_APPS_DEFAULT_TOOLS_APPROVAL_MODE = "writes"
SITE_AI_CODEX_APPS_DESTRUCTIVE_ENABLED = False
SITE_AI_CODEX_APPS_OPEN_WORLD_ENABLED = False
_CODEX_CREDENTIAL_KEY_MARKERS = (
    "api_key",
    "authorization",
    "bearer",
    "credential",
    "headers",
    "http_headers",
    "password",
    "query_params",
    "secret",
    "token",
)
SITE_AI_CODEX_DISABLED_FEATURES = (
    "apps",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "computer_use",
    "enable_mcp_apps",
    "goals",
    "image_generation",
    "in_app_browser",
    "memories",
    "multi_agent",
    "multi_agent_v2",
    "network_proxy",
    "plugin_sharing",
    "plugins",
    "remote_plugin",
    "skill_mcp_dependency_install",
    "skill_search",
    "workspace_dependencies",
)
SITE_AI_CODEX_ENABLED_FEATURES: tuple[str, ...] = ()
_PROVIDER_CONTINUE_ACTION = "continue"


def site_ai_codex_model_policy(
    model: str | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, object]:
    """Describe the fixed model/effort pair and non-automatic fallback policy."""
    if model is not None:
        selected = model.strip()
        source = "argument"
    else:
        selected = os.environ.get(SITE_AI_CODEX_MODEL_ENV, "").strip()
        source = "environment" if selected else "default"
    if not selected:
        selected = SITE_AI_CODEX_DEFAULT_MODEL
    valid = selected in SITE_AI_CODEX_ALLOWED_MODELS
    if reasoning_effort is not None:
        selected_effort = reasoning_effort.strip()
        effort_source = "argument"
    else:
        selected_effort = os.environ.get(
            SITE_AI_CODEX_REASONING_EFFORT_ENV,
            "",
        ).strip()
        effort_source = "environment" if selected_effort else "default"
    if not selected_effort:
        selected_effort = SITE_AI_CODEX_DEFAULT_REASONING_EFFORT
    allowed_efforts = (
        SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL[selected]
        if valid
        else ()
    )
    effort_valid = selected_effort in allowed_efforts
    allowed_fallbacks = (
        list(SITE_AI_CODEX_ALLOWED_MODELS[SITE_AI_CODEX_ALLOWED_MODELS.index(selected) + 1 :])
        if valid
        else []
    )
    allowed_effort_fallbacks = (
        list(
            allowed_efforts[
                allowed_efforts.index(selected_effort) + 1 :
            ]
        )
        if effort_valid
        else []
    )
    return {
        "model": selected,
        "selection_source": source,
        "selection_valid": valid,
        "default_model": SITE_AI_CODEX_DEFAULT_MODEL,
        "allowed_models": list(SITE_AI_CODEX_ALLOWED_MODELS),
        "reasoning_effort": selected_effort,
        "reasoning_effort_selection_source": effort_source,
        "reasoning_effort_selection_valid": effort_valid,
        "default_reasoning_effort": SITE_AI_CODEX_DEFAULT_REASONING_EFFORT,
        "allowed_reasoning_efforts": list(allowed_efforts),
        "reasoning_effort_policy": {
            "mode": SITE_AI_CODEX_FALLBACK_MODE,
            "fixed_for_run": True,
            "automatic_retry": False,
            "allowed_alternatives": allowed_effort_fallbacks,
        },
        "fallback_policy": {
            "mode": SITE_AI_CODEX_FALLBACK_MODE,
            "automatic_retry": False,
            "allowed_alternatives": allowed_fallbacks,
        },
    }


def resolve_site_ai_codex_model(model: str | None = None) -> tuple[str, str]:
    policy = _validated_model_policy(model, None)
    return str(policy["model"]), str(policy["selection_source"])


def _validated_model_policy(
    model: str | None,
    reasoning_effort: str | None = None,
) -> dict[str, object]:
    policy = site_ai_codex_model_policy(model, reasoning_effort)
    selected = str(policy["model"])
    if not policy["selection_valid"]:
        allowed = ", ".join(SITE_AI_CODEX_ALLOWED_MODELS)
        raise CodexAgentTurnError(
            f"unsupported site-ai Codex model {selected!r}; allowed models: {allowed}"
        )
    selected_effort = str(policy["reasoning_effort"])
    if not policy["reasoning_effort_selection_valid"]:
        allowed_efforts = ", ".join(
            str(item) for item in policy["allowed_reasoning_efforts"]
        )
        raise CodexAgentTurnError(
            "unsupported site-ai Codex reasoning effort "
            f"{selected_effort!r} for model {selected!r}; "
            f"allowed efforts: {allowed_efforts or 'none'}"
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


_STREAM_BUDGET_LIMIT_SPECS = (
    (
        "completed_tool_calls",
        SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS_ENV,
        SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS,
        AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    ),
    (
        "exec_attempts",
        SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS_ENV,
        SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS,
        SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS,
    ),
    (
        "cumulative_total_tokens",
        SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS_ENV,
        SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS,
        None,
    ),
    (
        "uncached_input_plus_output_tokens",
        SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS_ENV,
        SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS,
        None,
    ),
)


def site_ai_codex_stream_budget_status() -> dict[str, object]:
    """Return the bounded, non-secret streaming watchdog configuration."""

    try:
        generation_budget_profile = site_ai_generation_budget_profile()
    except ValueError:
        return {
            "profile": SITE_AI_CODEX_STREAM_BUDGET_PROFILE,
            "status": "not_ready",
            "configured": False,
            "generation_budget_profile": "invalid",
            "enforcement_mode": "unavailable",
            "limits": {},
            "substantive_progress_timeout_seconds": None,
            "idle_after_progress_timeout_seconds": None,
            "selection_sources": {},
            "substantive_progress_timeout_selection_source": "disabled",
            "idle_after_progress_timeout_selection_source": "disabled",
            "invalid_fields": ["generation_budget_profile"],
        }
    time_only = (
        generation_budget_profile
        == SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY
    )
    limits: dict[str, int] = {}
    sources: dict[str, str] = {}
    invalid_fields: list[str] = []
    for name, env_name, default, maximum in _STREAM_BUDGET_LIMIT_SPECS:
        # A time-only experiment deliberately ignores inherited stream-limit
        # knobs.  The defaults remain in the snapshot solely as telemetry
        # reference values and are never admission or termination gates.
        raw = "" if time_only else os.environ.get(env_name, "").strip()
        source = "telemetry_default" if time_only else (
            "environment" if raw else "default"
        )
        try:
            value = int(raw) if raw else default
        except ValueError:
            invalid_fields.append(name)
            continue
        if value <= 0 or (maximum is not None and value > maximum):
            invalid_fields.append(name)
            continue
        limits[name] = value
        sources[name] = source
    progress_raw = "" if time_only else os.environ.get(
        SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS_ENV,
        "",
    ).strip()
    progress_source = "disabled" if time_only else (
        "environment" if progress_raw else "default"
    )
    try:
        progress_timeout = float(
            progress_raw or SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS
        )
    except ValueError:
        progress_timeout = 0.0
    if not math.isfinite(progress_timeout) or progress_timeout <= 0:
        invalid_fields.append("substantive_progress_timeout_seconds")
        progress_timeout = 0.0
    idle_raw = "" if time_only else os.environ.get(
        SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS_ENV,
        "",
    ).strip()
    if time_only:
        idle_effective_raw = ""
        idle_source = "disabled"
    elif idle_raw:
        idle_effective_raw = idle_raw
        idle_source = "environment"
    elif progress_raw:
        idle_effective_raw = progress_raw
        idle_source = "generic_progress_environment"
    else:
        idle_effective_raw = ""
        idle_source = "default"
    try:
        idle_timeout = float(
            idle_effective_raw
            or SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS
        )
    except ValueError:
        idle_timeout = 0.0
    if not math.isfinite(idle_timeout) or idle_timeout <= 0:
        invalid_fields.append("idle_after_progress_timeout_seconds")
        idle_timeout = 0.0
    valid = not invalid_fields and len(limits) == len(_STREAM_BUDGET_LIMIT_SPECS)
    return {
        "profile": SITE_AI_CODEX_STREAM_BUDGET_PROFILE,
        "status": "configured" if valid else "not_ready",
        "configured": valid,
        "generation_budget_profile": generation_budget_profile,
        "enforcement_mode": "telemetry_only" if time_only else "bounded",
        "limits": limits,
        "substantive_progress_timeout_seconds": (
            None if time_only else progress_timeout
        ),
        "idle_after_progress_timeout_seconds": None if time_only else idle_timeout,
        "selection_sources": sources,
        "substantive_progress_timeout_selection_source": progress_source,
        "idle_after_progress_timeout_selection_source": idle_source,
        "invalid_fields": sorted(invalid_fields),
    }


def _validated_stream_budget() -> dict[str, object]:
    status = site_ai_codex_stream_budget_status()
    if status["configured"] is not True:
        reasons = list(status.get("invalid_fields") or ())
        raise CodexAgentTurnError(
            "site-ai Codex stream budget is not ready: "
            + ", ".join(str(item) for item in reasons)
        )
    return status


class _CodexStreamBudgetExceeded(RuntimeError):
    def __init__(self, limit: str) -> None:
        self.limit = limit
        super().__init__(f"site-ai Codex stream budget exhausted: {limit}")


class _CodexStreamProgressTimeout(RuntimeError):
    def __init__(self, stage: str, timeout_seconds: float) -> None:
        self.stage = stage
        self.timeout_seconds = timeout_seconds
        super().__init__(
            "site-ai Codex stream made no substantive progress within its bound"
        )


class _CodexStreamBudgetWatchdog:
    """Consume only bounded counters from live Codex JSONL lines.

    Token counters are cumulative for a Codex session. A turn can contain a
    strict-config retry and same-session resumes, so usage is keyed internally
    by opaque session identity and summed once per distinct session. No session
    ID, prompt, argument, or tool result is retained in the report-facing
    snapshot.
    """

    _MAX_STATE_BYTES = 1_048_576
    # Rollout records can legitimately contain a sizeable prompt or tool
    # result.  Keep parsing bounded, but never silently skip a record that
    # could conceal a unified-exec attempt.
    _MAX_ROLLOUT_LINE_BYTES = 4 * 1024 * 1024
    _USAGE_COUNTER_KEYS = (
        "input_tokens",
        "cached_input_tokens",
        "output_tokens",
    )
    _OBSERVED_COUNTER_KEYS = (
        "completed_tool_calls",
        "exec_attempts",
        "cumulative_total_tokens",
        "uncached_input_plus_output_tokens",
    )
    _USAGE_ACCOUNTING_ERRORS = frozenset({"invalid", "non_monotonic"})

    def __init__(
        self,
        configuration: dict[str, object],
        *,
        codex_home: Path,
    ) -> None:
        raw_limits = configuration.get("limits")
        if not isinstance(raw_limits, dict):
            raise CodexAgentTurnError("site-ai Codex stream budget limits are unavailable")
        self._configuration = dict(configuration)
        self._limits = {
            str(key): int(value)
            for key, value in raw_limits.items()
            if isinstance(value, int) and not isinstance(value, bool)
        }
        enforcement_mode = configuration.get("enforcement_mode")
        if enforcement_mode not in {"bounded", "telemetry_only"}:
            raise CodexAgentTurnError(
                "site-ai Codex stream enforcement mode is unavailable"
            )
        self._enforcement_enabled = enforcement_mode == "bounded"
        raw_progress_timeout = configuration.get(
            "substantive_progress_timeout_seconds"
        )
        if not self._enforcement_enabled:
            self._progress_timeout_seconds = None
        elif (
            isinstance(raw_progress_timeout, bool)
            or not isinstance(raw_progress_timeout, (int, float))
            or not math.isfinite(float(raw_progress_timeout))
            or float(raw_progress_timeout) <= 0
        ):
            raise CodexAgentTurnError(
                "site-ai Codex substantive-progress timeout is unavailable"
            )
        else:
            self._progress_timeout_seconds = float(raw_progress_timeout)
        raw_idle_timeout = configuration.get(
            "idle_after_progress_timeout_seconds"
        )
        if not self._enforcement_enabled:
            self._idle_after_progress_timeout_seconds = None
        elif (
            isinstance(raw_idle_timeout, bool)
            or not isinstance(raw_idle_timeout, (int, float))
            or not math.isfinite(float(raw_idle_timeout))
            or float(raw_idle_timeout) <= 0
        ):
            raise CodexAgentTurnError(
                "site-ai Codex idle-after-progress timeout is unavailable"
            )
        else:
            self._idle_after_progress_timeout_seconds = float(raw_idle_timeout)
        progress_timeout_source = configuration.get(
            "substantive_progress_timeout_selection_source"
        )
        idle_timeout_source = configuration.get(
            "idle_after_progress_timeout_selection_source"
        )
        allowed_progress_sources = (
            {"disabled"}
            if not self._enforcement_enabled
            else {"default", "environment"}
        )
        if progress_timeout_source not in allowed_progress_sources:
            raise CodexAgentTurnError(
                "site-ai Codex substantive-progress timeout source is unavailable"
            )
        allowed_idle_sources = (
            {"disabled"}
            if not self._enforcement_enabled
            else {
                "default",
                "environment",
                "generic_progress_environment",
            }
        )
        if idle_timeout_source not in allowed_idle_sources:
            raise CodexAgentTurnError(
                "site-ai Codex idle-after-progress timeout source is unavailable"
            )
        self._progress_timeout_source = str(progress_timeout_source)
        self._idle_after_progress_timeout_source = str(idle_timeout_source)
        self._progress_started_at: float | None = None
        self._last_substantive_progress_at: float | None = None
        self._substantive_progress_seen = False
        self._progress_timeout_stage: str | None = None
        self._progress_generation = 0
        self._progress_lock = Lock()
        self._rollout_activity_items = 0
        self._attempt_count = 0
        self._observer_attempt_count = 0
        self._current_session_key = "attempt:0"
        self._current_raw_session: str | None = None
        self._usage_by_session: dict[str, dict[str, int]] = {}
        self._usage_accounting_complete = True
        self._usage_accounting_error: str | None = None
        # A watchdog is scoped to one outer ``codex_agent_turn`` invocation.
        # Time-only runs may resume a session whose rollout already contains
        # cumulative usage from an earlier validation revision.  Seal that
        # history exactly once, before this invocation launches its first
        # provider attempt; strict-config and incomplete-resume retries then
        # continue to report against the same baseline.
        self._invocation_baseline: dict[str, int] | None = None
        self._completed_tool_items: set[tuple[str, str]] = set()
        self._completed_tool_calls = 0
        self._exec_attempt_ids: set[str] = set()
        self._rollout_observer_attached = False
        self._rollout_scan_complete = True
        self._rollout_scan_error: str | None = None
        self._exhausted_limit: str | None = None
        self._codex_home = codex_home.expanduser().resolve(strict=False)
        self._state_path = self._codex_home / SITE_AI_CODEX_STREAM_BUDGET_STATE
        # Cross-turn state exists to enforce a cumulative stream budget.  A
        # time-only logical turn needs only this in-memory observer; disabling
        # persistence also prevents a telemetry file-size cap from becoming a
        # hidden termination condition for an independent validation call.
        self._state_enabled = bool(
            self._enforcement_enabled
            and self._codex_home.is_dir()
            and not self._codex_home.is_symlink()
        )
        self._rollout_paths: dict[str, Path] = {}
        self._rollout_identities: dict[str, tuple[int, int]] = {}
        self._rollout_offsets: dict[str, int] = {}
        self._rollout_drain_lock = Lock()
        if self._state_enabled:
            self._load_state()

    def begin_attempt(self, resume_session: str | None) -> None:
        first_attempt = self._attempt_count == 0
        self._attempt_count += 1
        self._current_raw_session = None
        self._current_session_key = f"attempt:{self._attempt_count}"
        started_at = time.monotonic()
        with self._progress_lock:
            self._progress_started_at = started_at
            self._last_substantive_progress_at = None
            self._substantive_progress_seen = False
            self._progress_timeout_stage = None
            self._progress_generation += 1
        if resume_session:
            self.prepare_session(resume_session)
        if first_attempt:
            self._seal_invocation_baseline(resumed=bool(resume_session))
        self._enforce()

    def _seal_invocation_baseline(self, *, resumed: bool) -> None:
        if self._invocation_baseline is not None:
            return
        baseline = (
            self._observed()
            if resumed and not self._enforcement_enabled
            else {name: 0 for name in self._OBSERVED_COUNTER_KEYS}
        )
        if any(
            type(baseline.get(name)) is not int or int(baseline[name]) < 0
            for name in self._OBSERVED_COUNTER_KEYS
        ):
            self._mark_usage_accounting_unavailable("invalid")
            baseline = {name: 0 for name in self._OBSERVED_COUNTER_KEYS}
        self._invocation_baseline = dict(baseline)

    def mark_observer_attached(self) -> None:
        self._observer_attempt_count += 1

    def observe(self, line: str) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(event, dict):
            return
        if self._is_substantive_progress(event):
            self._record_substantive_progress()
        event_type = str(event.get("type") or "")
        if event_type == "thread.started":
            raw_session = event.get("thread_id") or event.get("session_id")
            if isinstance(raw_session, str) and raw_session:
                self._select_session(raw_session)
        if self._current_raw_session is not None:
            # Real ``codex exec --json`` stdout omits event_msg/token_count.
            # Tail only this run's isolated rollout whenever stdout makes
            # progress; offsets make this O(new bytes) across continuations.
            self._drain_rollout(self._current_raw_session)
        if event_type == "event_msg":
            payload = event.get("payload")
            if isinstance(payload, dict) and payload.get("type") == "token_count":
                info = payload.get("info")
                raw_usage = (
                    info.get("total_token_usage")
                    if isinstance(info, dict)
                    else None
                )
                usage = self._normalized_usage(raw_usage)
                if usage is None:
                    self._mark_usage_accounting_unavailable("invalid")
                else:
                    self._record_usage(self._current_session_key, usage)
                self._enforce()
        if event_type != "item.completed":
            return
        item = event.get("item")
        if not isinstance(item, dict):
            return
        item_type = str(item.get("type") or "unknown")
        if not _codex_item_type_is_tool(item_type):
            return
        item_id = str(item.get("id") or "")
        if item_id:
            identity = (self._current_session_key, item_id)
            if identity in self._completed_tool_items:
                return
            self._completed_tool_items.add(identity)
        self._completed_tool_calls += 1
        self._enforce()

    def poll(self) -> None:
        """Fail a provider turn that produces no useful model progress."""

        if not self._enforcement_enabled:
            if self._current_raw_session is not None:
                self._drain_rollout(
                    self._current_raw_session,
                    enforce=False,
                )
            return
        with self._progress_lock:
            if (
                self._progress_started_at is None
                or self._progress_timeout_stage is not None
            ):
                return
        if self._current_raw_session is not None:
            # Codex stdout can stay quiet while its verified session rollout
            # continues to append reasoning or message items. Tail only new
            # JSONL records so active model work cannot be misclassified as a
            # provider stall; wall and token ceilings remain authoritative.
            self._drain_rollout(self._current_raw_session)
        with self._progress_lock:
            started = self._progress_started_at
            if started is None or self._progress_timeout_stage is not None:
                return
            baseline = self._last_substantive_progress_at or started
            timeout_seconds = (
                self._idle_after_progress_timeout_seconds
                if self._substantive_progress_seen
                else self._progress_timeout_seconds
            )
            generation = self._progress_generation
        checked_at = time.monotonic()
        if checked_at - baseline < timeout_seconds:
            return
        if self._current_raw_session is not None:
            # Rollout-only reasoning can land after the first drain without a
            # matching stdout record. Drain once more at the decision boundary;
            # never hold the progress lock while reading the rollout.
            self._drain_rollout(self._current_raw_session)
        # ``observe`` runs on the stdout reader while ``poll`` runs on the
        # owner thread. Re-read every stage input under the shared lock so both
        # stdout activity and the decision-boundary rollout drain win the race.
        with self._progress_lock:
            started = self._progress_started_at
            if started is None or self._progress_timeout_stage is not None:
                return
            refreshed_baseline = self._last_substantive_progress_at or started
            refreshed_generation = self._progress_generation
            refreshed_progress_seen = self._substantive_progress_seen
            refreshed_timeout_seconds = (
                self._idle_after_progress_timeout_seconds
                if refreshed_progress_seen
                else self._progress_timeout_seconds
            )
            if (
                refreshed_generation != generation
                or checked_at - refreshed_baseline
                < refreshed_timeout_seconds
            ):
                return
            progress_timeout_stage = (
                "idle_after_progress"
                if refreshed_progress_seen
                else "first_progress"
            )
            self._progress_timeout_stage = progress_timeout_stage
        raise _CodexStreamProgressTimeout(
            progress_timeout_stage,
            refreshed_timeout_seconds,
        )

    @staticmethod
    def _is_substantive_progress(event: dict[str, object]) -> bool:
        event_type = str(event.get("type") or "")
        if event_type in {"error", "thread.started", "turn.failed", "turn.started"}:
            return False
        item = event.get("item")
        if event_type.startswith("item.") and isinstance(item, dict):
            return str(item.get("type") or "unknown") != "error"
        usage = event.get("usage")
        if isinstance(usage, dict) and any(
            isinstance(value, int) and not isinstance(value, bool) and value > 0
            for value in usage.values()
        ):
            return True
        if event_type == "event_msg":
            payload = event.get("payload")
            return isinstance(payload, dict) and payload.get("type") == "token_count"
        return event_type == "turn.completed"

    def _record_substantive_progress(self) -> None:
        observed_at = time.monotonic()
        with self._progress_lock:
            if self._progress_timeout_stage is not None:
                return
            self._substantive_progress_seen = True
            previous = self._last_substantive_progress_at
            self._last_substantive_progress_at = (
                observed_at if previous is None else max(previous, observed_at)
            )
            self._progress_generation += 1

    @staticmethod
    def _is_rollout_substantive_progress(event: dict[str, object]) -> bool:
        if event.get("type") != "response_item":
            return False
        payload = event.get("payload")
        if type(payload) is not dict:
            return False
        payload_type = payload.get("type")
        if payload_type == "message":
            return payload.get("role") == "assistant"
        return payload_type in {
            "custom_tool_call",
            "custom_tool_call_output",
            "reasoning",
        }

    def prepare_session(self, raw_session: str) -> None:
        self._select_session(raw_session)
        self._drain_rollout(raw_session)
        self._enforce()

    def refresh(self, *, final: bool = True) -> None:
        if self._current_raw_session is not None:
            self._drain_rollout(self._current_raw_session, final=final)
        self._enforce()

    def reconcile_terminated_attempt(self, raw_session: str | None) -> None:
        """Drain final rollout usage after the provider process has stopped.

        A progress/transport watchdog can fire between Codex stdout records.
        The isolated rollout may already contain a newer cumulative token_count
        than the last stdout-triggered drain.  Consume the complete committed
        tail before reporting the failed attempt.  Enforcement is deferred
        until the tail is drained so the ledger retains the latest cumulative
        value even when that value also crosses a configured limit.
        """

        if raw_session:
            self._select_session(raw_session)
        if self._current_raw_session is not None:
            self._drain_rollout(
                self._current_raw_session,
                enforce=False,
                final=True,
            )
        try:
            self._enforce()
        except _CodexStreamBudgetExceeded:
            # The caller is already classifying a terminated attempt.  Preserve
            # both the exhaustion flag and the complete counters in its metrics.
            pass

    @staticmethod
    def _session_key(raw_session: str) -> str:
        return hashlib.sha256(raw_session.encode("utf-8")).hexdigest()

    def _select_session(self, raw_session: str) -> None:
        previous_key = self._current_session_key
        session_key = self._session_key(raw_session)
        if previous_key.startswith("attempt:") and previous_key in self._usage_by_session:
            previous_usage = self._usage_by_session.pop(previous_key)
            self._record_usage(session_key, previous_usage)
        self._current_raw_session = raw_session
        self._current_session_key = session_key

    def _load_state(self) -> None:
        path = self._state_path
        if not path.exists():
            return
        if path.is_symlink() or not path.is_file():
            raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
        try:
            if path.stat().st_size > self._MAX_STATE_BYTES:
                raise CodexAgentTurnError(
                    "site-ai Codex stream budget state is oversized"
                )
            payload = json.loads(path.read_text(encoding="utf-8"))
        except CodexAgentTurnError:
            raise
        except (OSError, UnicodeError, ValueError) as exc:
            raise CodexAgentTurnError(
                "site-ai Codex stream budget state is unreadable"
            ) from exc
        if not isinstance(payload, dict) or payload.get("profile") != SITE_AI_CODEX_STREAM_BUDGET_PROFILE:
            raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
        completed = payload.get("completed_tool_calls")
        if (
            not isinstance(completed, int)
            or isinstance(completed, bool)
            or completed < 0
        ):
            raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
        self._completed_tool_calls = completed
        raw_usage = payload.get("usage_by_session")
        raw_offsets = payload.get("rollout_offsets")
        raw_identities = payload.get("rollout_identities")
        raw_exec_attempt_ids = payload.get("exec_attempt_ids")
        rollout_scan_complete = payload.get("rollout_scan_complete")
        rollout_scan_error = payload.get("rollout_scan_error")
        usage_accounting_complete = payload.get("usage_accounting_complete")
        usage_accounting_error = payload.get("usage_accounting_error")
        if (
            not isinstance(raw_usage, dict)
            or not isinstance(raw_offsets, dict)
            or not isinstance(raw_identities, dict)
            or type(raw_exec_attempt_ids) is not list
            or len(raw_exec_attempt_ids)
            > SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS
            or type(rollout_scan_complete) is not bool
            or type(usage_accounting_complete) is not bool
            or (
                rollout_scan_error is not None
                and (
                    type(rollout_scan_error) is not str
                    or rollout_scan_error
                    not in ("malformed", "missing", "oversized", "truncated")
                )
            )
            or (
                usage_accounting_error is not None
                and (
                    type(usage_accounting_error) is not str
                    or usage_accounting_error
                    not in self._USAGE_ACCOUNTING_ERRORS
                )
            )
            or (
                usage_accounting_complete
                and usage_accounting_error is not None
            )
            or (
                not usage_accounting_complete
                and usage_accounting_error is None
            )
        ):
            raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
        if any(type(value) is not str for value in raw_exec_attempt_ids):
            raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
        exec_attempt_ids = set(raw_exec_attempt_ids)
        if len(exec_attempt_ids) != len(raw_exec_attempt_ids) or any(
            not self._valid_session_key(value) for value in exec_attempt_ids
        ):
            raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
        self._exec_attempt_ids = {str(value) for value in exec_attempt_ids}
        self._rollout_scan_complete = rollout_scan_complete
        self._rollout_scan_error = (
            str(rollout_scan_error) if rollout_scan_error is not None else None
        )
        self._usage_accounting_complete = usage_accounting_complete
        self._usage_accounting_error = (
            str(usage_accounting_error)
            if usage_accounting_error is not None
            else None
        )
        for key, value in raw_usage.items():
            usage = self._normalized_usage(value)
            if not self._valid_session_key(key) or usage is None:
                raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
            self._usage_by_session[str(key)] = usage
        for key, value in raw_offsets.items():
            if (
                not self._valid_session_key(key)
                or not isinstance(value, int)
                or isinstance(value, bool)
                or value < 0
            ):
                raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
            self._rollout_offsets[str(key)] = value
        for key, value in raw_identities.items():
            if (
                not self._valid_session_key(key)
                or type(value) is not list
                or len(value) != 2
                or any(
                    type(component) is not int or component < 0
                    for component in value
                )
            ):
                raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
            self._rollout_identities[str(key)] = (value[0], value[1])
        if not set(self._rollout_offsets).issubset(self._rollout_identities):
            raise CodexAgentTurnError("site-ai Codex stream budget state is invalid")
        self._rollout_observer_attached = bool(self._rollout_identities)

    @staticmethod
    def _valid_session_key(value: object) -> bool:
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None

    def checkpoint(self) -> None:
        if not self._state_enabled:
            return
        payload = {
            "profile": SITE_AI_CODEX_STREAM_BUDGET_PROFILE,
            "completed_tool_calls": self._completed_tool_calls,
            "exec_attempt_ids": sorted(self._exec_attempt_ids),
            "rollout_scan_complete": self._rollout_scan_complete,
            "rollout_scan_error": self._rollout_scan_error,
            "usage_accounting_complete": self._usage_accounting_complete,
            "usage_accounting_error": self._usage_accounting_error,
            "rollout_identities": {
                key: list(value)
                for key, value in self._rollout_identities.items()
                if self._valid_session_key(key)
            },
            "usage_by_session": {
                key: value
                for key, value in self._usage_by_session.items()
                if self._valid_session_key(key)
            },
            "rollout_offsets": self._rollout_offsets,
        }
        _atomic_private_write(
            self._state_path,
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
        )

    @staticmethod
    def _canonical_rollout_session(raw_session: object) -> bool:
        try:
            normalized = str(UUID(str(raw_session).strip().casefold()))
        except (ValueError, AttributeError):
            return False
        return (
            isinstance(raw_session, str)
            and raw_session.strip().casefold() == normalized
        )

    def _rollout_path(self, raw_session: str) -> Path | None:
        session_key = self._session_key(raw_session)
        cached = self._rollout_paths.get(session_key)
        if cached is not None:
            return cached
        if not self._canonical_rollout_session(raw_session):
            return None
        normalized = raw_session.strip().casefold()
        sessions_entry = self._codex_home / "sessions"
        if sessions_entry.is_symlink() or not sessions_entry.is_dir():
            return None
        try:
            sessions_root = sessions_entry.resolve(strict=True)
            sessions_root.relative_to(self._codex_home)
        except (OSError, ValueError):
            return None
        candidates: list[tuple[Path, tuple[int, int]]] = []
        for candidate in sessions_root.rglob(f"*-{normalized}.jsonl"):
            if candidate.is_symlink():
                continue
            try:
                resolved = candidate.resolve(strict=True)
                resolved.relative_to(sessions_root)
                info = resolved.stat(follow_symlinks=False)
            except (OSError, ValueError):
                continue
            if stat.S_ISREG(info.st_mode):
                candidates.append(
                    (resolved, (int(info.st_dev), int(info.st_ino)))
                )
                if len(candidates) > 1:
                    raise CodexAgentTurnError(
                        "site-ai Codex session rollout identity is ambiguous"
                    )
        if len(candidates) != 1:
            return None
        path, identity = candidates[0]
        self._rollout_paths[session_key] = path
        self._rollout_identities.setdefault(session_key, identity)
        return path

    def _drain_rollout(
        self,
        raw_session: str,
        *,
        enforce: bool = True,
        final: bool = False,
    ) -> None:
        with self._rollout_drain_lock:
            self._drain_rollout_locked(
                raw_session,
                enforce=enforce,
                final=final,
            )

    def _drain_rollout_locked(
        self,
        raw_session: str,
        *,
        enforce: bool,
        final: bool,
    ) -> None:
        path = self._rollout_path(raw_session)
        if path is None:
            if final and self._canonical_rollout_session(raw_session):
                self._mark_rollout_scan_unavailable(
                    "missing",
                    enforce=enforce,
                )
            return
        self._rollout_observer_attached = True
        session_key = self._session_key(raw_session)
        offset = int(self._rollout_offsets.get(session_key, 0))
        descriptor: int | None = None
        try:
            flags = (
                os.O_RDONLY
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0)
            )
            descriptor = os.open(os.fspath(path), flags)
            opened = os.fstat(descriptor)
            expected_identity = self._rollout_identities.get(session_key)
            opened_identity = (int(opened.st_dev), int(opened.st_ino))
            if (
                not stat.S_ISREG(opened.st_mode)
                or expected_identity is None
                or opened_identity != expected_identity
            ):
                self._mark_rollout_scan_unavailable(
                    "truncated",
                    enforce=enforce,
                )
                return
            size = int(opened.st_size)
            if size < offset:
                self._mark_rollout_scan_unavailable(
                    "truncated",
                    enforce=enforce,
                )
                return
            if size == offset:
                return
            with os.fdopen(descriptor, "rb", closefd=True) as stream:
                descriptor = None
                stream.seek(offset)
                while True:
                    line_start = stream.tell()
                    raw_line = stream.readline(self._MAX_ROLLOUT_LINE_BYTES + 1)
                    if not raw_line:
                        break
                    if not raw_line.endswith(b"\n"):
                        if len(raw_line) <= self._MAX_ROLLOUT_LINE_BYTES:
                            # The writer has not committed this JSONL record yet.
                            stream.seek(line_start)
                            if final:
                                self._mark_rollout_scan_unavailable(
                                    "truncated",
                                    enforce=enforce,
                                )
                            break
                        # Drain the physical record so later calls do not parse
                        # its tail as a fresh JSON object, but mark accounting
                        # unavailable: an oversized line could conceal exec.
                        while raw_line and not raw_line.endswith(b"\n"):
                            raw_line = stream.readline(
                                self._MAX_ROLLOUT_LINE_BYTES + 1
                            )
                        self._rollout_offsets[session_key] = stream.tell()
                        self._mark_rollout_scan_unavailable(
                            "oversized",
                            enforce=enforce,
                        )
                        break
                    self._rollout_offsets[session_key] = stream.tell()
                    try:
                        event = json.loads(raw_line)
                    except (UnicodeError, json.JSONDecodeError):
                        self._mark_rollout_scan_unavailable(
                            "malformed",
                            enforce=enforce,
                        )
                        break
                    if not isinstance(event, dict):
                        self._mark_rollout_scan_unavailable(
                            "malformed",
                            enforce=enforce,
                        )
                        break
                    if self._is_rollout_substantive_progress(event):
                        self._rollout_activity_items += 1
                        self._record_substantive_progress()
                    payload = event.get("payload")
                    if (
                        event.get("type") == "response_item"
                        and isinstance(payload, dict)
                        and payload.get("type") == "custom_tool_call"
                        and payload.get("name") == "exec"
                    ):
                        self._record_exec_attempt(
                            session_key,
                            payload,
                            enforce=enforce,
                        )
                        if enforce:
                            self._enforce()
                    if (
                        isinstance(payload, dict)
                        and payload.get("type") == "token_count"
                    ):
                        info = payload.get("info")
                        usage = self._normalized_usage(
                            info.get("total_token_usage")
                            if isinstance(info, dict)
                            else None
                        )
                        if usage is None:
                            self._mark_usage_accounting_unavailable("invalid")
                        else:
                            self._record_usage(session_key, usage)
                        if enforce:
                            self._enforce()
        except _CodexStreamBudgetExceeded:
            raise
        except OSError:
            # The rollout may be created or atomically moved while a fresh
            # thread starts. A later stdout event retries from the last offset.
            self._rollout_paths.pop(session_key, None)
            if final:
                self._mark_rollout_scan_unavailable(
                    "missing",
                    enforce=enforce,
                )
        finally:
            if descriptor is not None:
                with suppress(OSError):
                    os.close(descriptor)

    def _record_exec_attempt(
        self,
        session_key: str,
        payload: dict[str, object],
        *,
        enforce: bool,
    ) -> None:
        raw_call_id = payload.get("call_id") or payload.get("id")
        if not isinstance(raw_call_id, str) or not raw_call_id:
            self._mark_rollout_scan_unavailable("malformed", enforce=enforce)
            return
        identity = hashlib.sha256(
            f"{session_key}\0{raw_call_id}".encode("utf-8")
        ).hexdigest()
        if identity in self._exec_attempt_ids:
            return
        if (
            len(self._exec_attempt_ids)
            >= SITE_AI_CODEX_STREAM_MAX_TRACKED_EXEC_ATTEMPTS
        ):
            self._mark_rollout_scan_unavailable("oversized", enforce=enforce)
            return
        self._exec_attempt_ids.add(identity)

    def _mark_rollout_scan_unavailable(
        self,
        reason: str,
        *,
        enforce: bool,
    ) -> None:
        self._rollout_scan_complete = False
        self._rollout_scan_error = reason
        if enforce and self._enforcement_enabled:
            self._exhausted_limit = "exec_attempt_observation"
            raise _CodexStreamBudgetExceeded("exec_attempt_observation")

    def _mark_usage_accounting_unavailable(self, reason: str) -> None:
        if reason not in self._USAGE_ACCOUNTING_ERRORS:
            reason = "invalid"
        self._usage_accounting_complete = False
        if self._usage_accounting_error is None:
            self._usage_accounting_error = reason

    @classmethod
    def _usage_observed_counters(
        cls,
        usage: dict[str, int],
    ) -> tuple[int, int]:
        total = int(usage["input_tokens"] + usage["output_tokens"])
        uncached_plus_output = int(
            usage["input_tokens"]
            - usage["cached_input_tokens"]
            + usage["output_tokens"]
        )
        return total, uncached_plus_output

    def _record_usage(self, session_key: str, usage: dict[str, int]) -> None:
        previous = self._usage_by_session.get(session_key)
        if previous is not None:
            previous_observed = self._usage_observed_counters(previous)
            current_observed = self._usage_observed_counters(usage)
            if any(
                usage[name] < previous[name]
                for name in self._USAGE_COUNTER_KEYS
            ) or any(
                current < prior
                for current, prior in zip(
                    current_observed,
                    previous_observed,
                    strict=True,
                )
            ):
                self._mark_usage_accounting_unavailable("non_monotonic")
                return
        self._usage_by_session[session_key] = usage

    @classmethod
    def _normalized_usage(cls, value: object) -> dict[str, int] | None:
        if not isinstance(value, dict):
            return None
        if any(
            type(value.get(key)) is not int or int(value[key]) < 0
            for key in cls._USAGE_COUNTER_KEYS
        ):
            return None
        usage = {
            key: int(value[key])
            for key in cls._USAGE_COUNTER_KEYS
        }
        if usage["cached_input_tokens"] > usage["input_tokens"]:
            return None
        reasoning = value.get("reasoning_output_tokens")
        if reasoning is not None:
            if type(reasoning) is not int or reasoning < 0:
                return None
            usage["reasoning_output_tokens"] = reasoning
        claimed_total = value.get("total_tokens")
        if claimed_total is not None and (
            type(claimed_total) is not int
            or claimed_total < 0
            or claimed_total
            != usage["input_tokens"] + usage["output_tokens"]
        ):
            return None
        return usage

    @staticmethod
    def _usage_total(usage: dict[str, int] | None) -> int:
        if usage is None:
            return 0
        return int(usage.get("input_tokens", 0) + usage.get("output_tokens", 0))

    def _observed(self) -> dict[str, int]:
        total_tokens = sum(
            self._usage_total(usage) for usage in self._usage_by_session.values()
        )
        uncached_plus_output = sum(
            max(
                0,
                int(usage.get("input_tokens", 0))
                - int(usage.get("cached_input_tokens", 0)),
            )
            + int(usage.get("output_tokens", 0))
            for usage in self._usage_by_session.values()
        )
        return {
            "completed_tool_calls": self._completed_tool_calls,
            "exec_attempts": len(self._exec_attempt_ids),
            "cumulative_total_tokens": total_tokens,
            "uncached_input_plus_output_tokens": uncached_plus_output,
        }

    def _reported_observed(self) -> dict[str, int]:
        cumulative = self._observed()
        if self._enforcement_enabled:
            return cumulative
        baseline = self._invocation_baseline or {
            name: 0 for name in self._OBSERVED_COUNTER_KEYS
        }
        reported: dict[str, int] = {}
        for name in self._OBSERVED_COUNTER_KEYS:
            current = cumulative.get(name)
            previous = baseline.get(name)
            if (
                type(current) is not int
                or current < 0
                or type(previous) is not int
                or previous < 0
                or current < previous
            ):
                self._mark_usage_accounting_unavailable("non_monotonic")
                reported[name] = 0
                continue
            reported[name] = current - previous
        return reported

    def _enforce(self) -> None:
        if not self._enforcement_enabled:
            return
        if not self._rollout_scan_complete:
            self._exhausted_limit = "exec_attempt_observation"
            raise _CodexStreamBudgetExceeded("exec_attempt_observation")
        if not self._usage_accounting_complete:
            self._exhausted_limit = "token_usage_observation"
            raise _CodexStreamBudgetExceeded("token_usage_observation")
        observed = self._observed()
        for name in (
            "completed_tool_calls",
            "exec_attempts",
            "cumulative_total_tokens",
            "uncached_input_plus_output_tokens",
        ):
            if observed[name] >= self._limits[name]:
                self._exhausted_limit = name
                raise _CodexStreamBudgetExceeded(name)

    def snapshot(self) -> dict[str, object]:
        observed = self._reported_observed()
        exec_attempts = observed["exec_attempts"]
        with self._progress_lock:
            substantive_progress_seen = self._substantive_progress_seen
            progress_timeout_stage = self._progress_timeout_stage
        return {
            "profile": SITE_AI_CODEX_STREAM_BUDGET_PROFILE,
            "configured": True,
            "enforcement_mode": (
                "bounded" if self._enforcement_enabled else "telemetry_only"
            ),
            "observer_attached": (
                self._attempt_count > 0
                and self._observer_attempt_count == self._attempt_count
            ),
            "limits": dict(self._limits),
            "substantive_progress_timeout_seconds": self._progress_timeout_seconds,
            "idle_after_progress_timeout_seconds": (
                self._idle_after_progress_timeout_seconds
            ),
            "substantive_progress_timeout_selection_source": (
                self._progress_timeout_source
            ),
            "idle_after_progress_timeout_selection_source": (
                self._idle_after_progress_timeout_source
            ),
            "substantive_progress_seen": substantive_progress_seen,
            "rollout_activity_items": self._rollout_activity_items,
            "progress_timed_out": progress_timeout_stage is not None,
            "progress_timeout_stage": progress_timeout_stage,
            "usage_accounting_complete": self._usage_accounting_complete,
            "usage_accounting_error": self._usage_accounting_error,
            "observed": observed,
            "exec_attempt_budget": {
                "profile": "webarchiver-codex-exec-attempt-budget-v1",
                "observer_attached": self._rollout_observer_attached,
                "scan_complete": self._rollout_scan_complete,
                "scan_error": self._rollout_scan_error,
                "limit": (
                    self._limits["exec_attempts"]
                    if self._enforcement_enabled
                    else None
                ),
                "observed": exec_attempts,
                "exhausted": self._exhausted_limit == "exec_attempts",
                **(
                    {
                        "telemetry_truncated": (
                            not self._rollout_scan_complete
                        )
                    }
                    if not self._enforcement_enabled
                    else {}
                ),
            },
            "exhausted": self._exhausted_limit is not None,
            "exhausted_limit": self._exhausted_limit,
            "stop_reason": (
                "provider_stall"
                if progress_timeout_stage is not None
                else (
                    "usage_unavailable"
                    if self._enforcement_enabled
                    else "telemetry_incomplete"
                )
                if (
                    not self._rollout_scan_complete
                    or not self._usage_accounting_complete
                )
                else "budget_exhausted"
                if self._exhausted_limit is not None
                else "within_budget"
            ),
            "evaluation_classification": (
                "inconclusive"
                if self._enforcement_enabled
                and (
                    self._exhausted_limit is not None
                    or progress_timeout_stage is not None
                )
                else "not_applicable"
            ),
        }


def _executable_elf_stat(path: Path) -> os.stat_result | None:
    """Return a safe executable identity without following the final path."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(os.fspath(path), flags)
    except OSError:
        return None
    try:
        info = os.fstat(descriptor)
        mode = stat.S_IMODE(info.st_mode)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or mode & 0o022
            or not mode & stat.S_IXUSR
            or os.read(descriptor, 4) != b"\x7fELF"
        ):
            return None
        return info
    except OSError:
        return None
    finally:
        os.close(descriptor)


def _is_executable_elf(path: Path) -> bool:
    """Return whether *path* is a private owner-executable ELF."""

    return _executable_elf_stat(path) is not None


def _executable_elf_sha256(path: Path) -> str | None:
    """Hash one already-safe executable without following its final path."""

    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(os.fspath(path), flags)
    except OSError:
        return None
    digest = hashlib.sha256()
    try:
        before = os.fstat(descriptor)
        mode = stat.S_IMODE(before.st_mode)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.geteuid()
            or mode & 0o022
            or not mode & stat.S_IXUSR
        ):
            return None
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        after = os.fstat(descriptor)
        if (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        ) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ):
            return None
        return digest.hexdigest()
    except OSError:
        return None
    finally:
        os.close(descriptor)


def _resolve_native_codex_helper(
    codex_binary: str | os.PathLike[str] | None = None,
) -> Path:
    """Resolve the native Codex ELF used to launch the isolated CLI.

    The npm launcher re-execs this helper when it enters the Linux sandbox.  We
    execute an anonymous hard link outside the model-command sandbox; the
    named profile exposes only that link and its code-mode sibling, never the
    source installation. Resolution is deliberately fail-closed so a missing
    or surprising installation cannot silently widen filesystem access.
    """
    raw_binary = os.fspath(codex_binary) if codex_binary is not None else shutil.which("codex")
    if not raw_binary:
        raise CodexAgentTurnError("site-ai Codex native sandbox helper is unavailable")
    lexical = Path(raw_binary).expanduser()
    if not lexical.is_absolute():
        raise CodexAgentTurnError("site-ai Codex native sandbox helper path must be absolute")
    try:
        resolved_binary = lexical.resolve(strict=True)
    except OSError as exc:
        raise CodexAgentTurnError(
            "site-ai Codex native sandbox helper is unavailable"
        ) from exc
    if _is_executable_elf(resolved_binary):
        return resolved_binary

    system = platform.system().casefold()
    machine = platform.machine().casefold()
    targets = {
        ("linux", "x86_64"): (
            "@openai/codex-linux-x64",
            "x86_64-unknown-linux-musl",
        ),
        ("linux", "amd64"): (
            "@openai/codex-linux-x64",
            "x86_64-unknown-linux-musl",
        ),
        ("linux", "aarch64"): (
            "@openai/codex-linux-arm64",
            "aarch64-unknown-linux-musl",
        ),
        ("linux", "arm64"): (
            "@openai/codex-linux-arm64",
            "aarch64-unknown-linux-musl",
        ),
    }
    target = targets.get((system, machine))
    if target is None:
        raise CodexAgentTurnError(
            "site-ai Codex native sandbox helper is unsupported on this platform"
        )
    platform_package, target_triple = target

    package_roots: list[Path] = []
    if resolved_binary.name == "codex.js" and resolved_binary.parent.name == "bin":
        package_roots.append(resolved_binary.parent.parent)
    managed_root = os.environ.get("CODEX_MANAGED_PACKAGE_ROOT", "").strip()
    if managed_root:
        managed_candidate = Path(managed_root).expanduser()
        if managed_candidate.is_absolute():
            try:
                resolved_managed = managed_candidate.resolve(strict=True)
            except OSError:
                resolved_managed = None
            if resolved_managed is not None and resolved_managed.is_dir():
                package_roots.append(resolved_managed)

    package_parts = tuple(platform_package.split("/"))
    seen: set[Path] = set()
    for root in package_roots:
        for candidate in (
            root
            / "node_modules"
            / Path(*package_parts)
            / "vendor"
            / target_triple
            / "bin"
            / "codex",
            root / "vendor" / target_triple / "bin" / "codex",
        ):
            try:
                resolved = candidate.resolve(strict=True)
            except OSError:
                continue
            if resolved in seen:
                continue
            seen.add(resolved)
            if resolved.is_absolute() and _is_executable_elf(resolved):
                return resolved
    raise CodexAgentTurnError("site-ai Codex native sandbox helper is unavailable")


def _resolve_site_ai_codex_rtk_path() -> Path | None:
    """Return the canonical RTK guide path when the single file is available."""
    raw_home = os.environ.get("CODEX_HOME", "").strip()
    codex_home = Path(raw_home).expanduser() if raw_home else Path.home() / ".codex"
    if not codex_home.is_absolute():
        return None
    candidate = codex_home / "RTK.md"
    if candidate.is_symlink():
        return None
    try:
        resolved = candidate.resolve(strict=True)
        info = resolved.stat()
    except OSError:
        return None
    return resolved if stat.S_ISREG(info.st_mode) else None


def _prepare_anonymous_codex_native_runtime(
    codex_home: Path,
    source_helper: Path,
) -> tuple[Path, Path]:
    """Map the complete minimal native CLI runtime into one anonymous session."""

    session_root = codex_home.parent
    _anonymous_cli_path_literals(session_root / "workspace", codex_home)
    native_parent = site_ai_codex_anonymous_native_runtime_root()
    if native_parent.is_symlink():
        raise CodexAgentTurnError("anonymous Codex native runtime root is invalid")
    native_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    native_parent.chmod(0o700)
    _validate_owned_codex_home_directory(
        native_parent,
        label="anonymous native root",
    )
    native_root = native_parent / session_root.name
    target_helper, _target_code_mode_host = _materialize_codex_native_runtime(
        native_root,
        source_helper,
    )
    return target_helper, native_root


def _native_codex_runtime_sources(source_helper: Path) -> tuple[Path, Path, Path]:
    """Resolve the three immutable files used by Codex's native exec runtime.

    Unified exec starts ``codex-code-mode-host`` as a sibling of the running
    ``codex`` ELF.  The CLI also resolves its packaged zsh from the adjacent
    ``codex-resources`` tree.  Keeping this inventory explicit prevents a
    future package-layout change from silently widening the anonymous copy to
    the whole vendor directory.
    """

    lexical_helper = Path(source_helper).expanduser()
    if not lexical_helper.is_absolute() or lexical_helper.is_symlink():
        raise CodexAgentTurnError("anonymous Codex native runtime source is invalid")
    try:
        resolved_helper = lexical_helper.resolve(strict=True)
    except OSError:
        raise CodexAgentTurnError(
            "anonymous Codex native runtime source is invalid"
        ) from None
    if resolved_helper != lexical_helper or not _is_executable_elf(resolved_helper):
        raise CodexAgentTurnError("anonymous Codex native runtime source is invalid")

    source_code_mode_host = resolved_helper.with_name(
        SITE_AI_CODEX_CODE_MODE_HOST
    )
    source_zsh = (
        resolved_helper.parent.parent
        / "codex-resources"
        / "zsh"
        / "bin"
        / "zsh"
    )
    for source in (source_code_mode_host, source_zsh):
        if source.is_symlink():
            raise CodexAgentTurnError(
                "anonymous Codex native runtime source is invalid"
            )
        try:
            resolved = source.resolve(strict=True)
        except OSError:
            raise CodexAgentTurnError(
                "anonymous Codex native runtime source is invalid"
            ) from None
        if resolved != source or not _is_executable_elf(resolved):
            raise CodexAgentTurnError(
                "anonymous Codex native runtime source is invalid"
            )
    return resolved_helper, source_code_mode_host, source_zsh


def _materialize_codex_native_runtime(
    native_root: Path,
    source_helper: Path,
) -> tuple[Path, Path]:
    """Hard-link, or safely copy, only the native files Codex actually uses."""

    lexical_root = Path(native_root).expanduser()
    if not lexical_root.is_absolute() or lexical_root.is_symlink():
        raise CodexAgentTurnError("anonymous Codex native runtime is invalid")
    source_helper, source_code_mode_host, source_zsh = (
        _native_codex_runtime_sources(source_helper)
    )

    target_helper = lexical_root / "bin" / "codex"
    target_code_mode_host = lexical_root / "bin" / SITE_AI_CODEX_CODE_MODE_HOST
    target_zsh = lexical_root / "codex-resources" / "zsh" / "bin" / "zsh"
    sources_and_targets = (
        (source_helper, target_helper),
        (source_code_mode_host, target_code_mode_host),
        (source_zsh, target_zsh),
    )
    if not os.path.lexists(lexical_root):
        created_directories: list[Path] = []
        try:
            for parent in dict.fromkeys(
                (target_helper.parent, target_zsh.parent)
            ):
                missing: list[Path] = []
                current = parent
                while not current.exists():
                    missing.append(current)
                    current = current.parent
                parent.mkdir(mode=0o700, parents=True, exist_ok=False)
                created_directories.extend(reversed(missing))
            for source, target in sources_and_targets:
                try:
                    os.link(source, target)
                except OSError:
                    shutil.copy2(source, target, follow_symlinks=False)
        except OSError:
            for _source, target in reversed(sources_and_targets):
                with suppress(OSError):
                    target.unlink(missing_ok=True)
            for directory in reversed(created_directories):
                with suppress(OSError):
                    directory.rmdir()
            raise CodexAgentTurnError(
                "anonymous Codex native runtime materialization failed"
            ) from None
    elif lexical_root.is_symlink() or not lexical_root.is_dir():
        raise CodexAgentTurnError("anonymous Codex native runtime is invalid")
    for source, target in sources_and_targets:
        source_info = _executable_elf_stat(source)
        target_info = _executable_elf_stat(target)
        if source_info is None or target_info is None:
            raise CodexAgentTurnError("anonymous Codex native runtime copy is invalid")
        if target_info.st_size != source_info.st_size:
            raise CodexAgentTurnError(
                "anonymous Codex native runtime copy is invalid"
            )
        if (target_info.st_dev, target_info.st_ino) != (
            source_info.st_dev,
            source_info.st_ino,
        ):
            source_digest = _executable_elf_sha256(source)
            target_digest = _executable_elf_sha256(target)
            if (
                source_digest is None
                or target_digest is None
                or target_digest != source_digest
            ):
                raise CodexAgentTurnError(
                    "anonymous Codex native runtime copy is invalid"
                )
    for directory in (
        lexical_root,
        target_helper.parent,
        lexical_root / "codex-resources",
        lexical_root / "codex-resources" / "zsh",
        target_zsh.parent,
    ):
        _validate_owned_codex_home_directory(
            directory,
            label="anonymous native runtime",
        )
    return target_helper, target_code_mode_host


def _toml_literal(value: object) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CodexAgentTurnError("unsupported non-finite Codex provider setting")
        return repr(value)
    if isinstance(value, list):
        return "[" + ",".join(_toml_literal(item) for item in value) + "]"
    if isinstance(value, dict):
        entries: list[str] = []
        if not all(isinstance(raw_key, str) for raw_key in value):
            raise CodexAgentTurnError("Codex provider setting keys must be strings")
        for raw_key in sorted(value):
            entries.append(
                f"{json.dumps(raw_key, ensure_ascii=False)}={_toml_literal(value[raw_key])}"
            )
        return "{" + ",".join(entries) + "}"
    raise CodexAgentTurnError(
        f"unsupported Codex provider setting type: {type(value).__name__}"
    )


def _source_codex_home(path: str | os.PathLike[str] | None = None) -> Path:
    raw = (
        os.fspath(path)
        if path is not None
        else os.environ.get("CODEX_HOME", "").strip()
        or os.fspath(Path.home() / ".codex")
    )
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise CodexAgentTurnError("source Codex home path must be absolute")
    return candidate.resolve(strict=False)


def _provider_name_tokens(value: str) -> frozenset[str]:
    return frozenset(
        token
        for token in re.split(r"[^a-z0-9]+", value.strip().casefold())
        if token
    )


def _provider_setting_name_is_sensitive(value: str) -> bool:
    tokens = _provider_name_tokens(value)
    if tokens & _CODEX_PROVIDER_SENSITIVE_NAME_MARKERS:
        return True
    collapsed = "".join(tokens)
    return any(
        marker in collapsed
        for marker in (
            "apikey",
            "authorization",
            "authtoken",
            "bearer",
            "clientsecret",
            "cookie",
            "credential",
            "password",
            "secretkey",
            "subscriptionkey",
            "token",
        )
    )


def _validate_provider_plain_string(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value != value.strip()
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        raise CodexAgentTurnError(f"selected Codex provider {label} is invalid")
    return value


def _validate_provider_base_url(value: object) -> str:
    literal = _validate_provider_plain_string(value, label="base_url")
    try:
        parsed = urlsplit(literal)
    except ValueError as exc:
        raise CodexAgentTurnError(
            "selected Codex provider base_url is invalid"
        ) from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise CodexAgentTurnError("selected Codex provider base_url is invalid")
    return literal


def _validate_provider_string_map(
    value: object,
    *,
    label: str,
    reject_sensitive_names: bool,
) -> dict[str, str]:
    if not isinstance(value, dict) or not value:
        raise CodexAgentTurnError(f"selected Codex provider {label} is invalid")
    sanitized: dict[str, str] = {}
    for raw_name, raw_value in value.items():
        name = _validate_provider_plain_string(raw_name, label=label)
        item = _validate_provider_plain_string(raw_value, label=label)
        if reject_sensitive_names and _provider_setting_name_is_sensitive(name):
            raise CodexAgentTurnError(
                f"selected Codex provider {label} contains a credential-like name"
            )
        sanitized[name] = item
    return sanitized


def _sanitize_selected_codex_provider(
    provider: object,
    *,
    selected: str,
) -> dict[str, object]:
    """Return only reviewed, non-executable Codex provider transport fields."""

    if not isinstance(provider, dict):
        raise CodexAgentTurnError(
            "selected Codex model provider definition must be a table"
        )
    if selected == "amazon-bedrock":
        # Profile/region alone still leave the AWS SDK credential chain free to
        # consult ambient files or instance metadata.  The isolated runtime
        # does not yet materialize a host-owned AWS credential source or force
        # IMDS off, so this provider must fail closed rather than silently
        # falling back outside the anonymous HOME.
        raise CodexAgentTurnError(
            "selected Codex amazon-bedrock provider is unavailable in the isolated runtime"
        )
    keys = set(provider)
    if not all(isinstance(key, str) for key in keys):
        raise CodexAgentTurnError("selected Codex provider keys must be strings")
    ignored = keys & SITE_AI_CODEX_PROVIDER_IGNORED_LEGACY_KEYS
    keys -= ignored
    if "auth" in keys:
        raise CodexAgentTurnError(
            "selected Codex provider command-backed auth is forbidden"
        )
    if "experimental_bearer_token" in keys:
        raise CodexAgentTurnError(
            "selected Codex provider direct bearer token is forbidden"
        )
    forbidden = keys & SITE_AI_CODEX_PROVIDER_FORBIDDEN_KEYS
    if forbidden:
        # Keep the error independent from local provider field names. Some
        # future name could itself disclose deployment or credential details.
        raise CodexAgentTurnError(
            "selected Codex provider contains a forbidden setting"
        )
    if keys - SITE_AI_CODEX_PROVIDER_ALLOWED_KEYS:
        raise CodexAgentTurnError(
            "selected Codex provider contains an unsupported setting"
        )

    sanitized: dict[str, object] = {}
    for key in SITE_AI_CODEX_PROVIDER_SCALAR_STRING_KEYS:
        if key not in provider:
            continue
        value = provider[key]
        if key == "base_url":
            sanitized[key] = _validate_provider_base_url(value)
        else:
            literal = _validate_provider_plain_string(value, label=key)
            if key == "wire_api" and literal != "responses":
                raise CodexAgentTurnError(
                    "selected Codex provider wire_api is invalid"
                )
            sanitized[key] = literal
    for key in SITE_AI_CODEX_PROVIDER_STRING_MAP_KEYS:
        if key not in provider:
            continue
        sanitized[key] = _validate_provider_string_map(
            provider[key],
            label=key,
            # Direct credentials belong in env_key/env_http_headers or the
            # private auth copy, never in a static config map.
            reject_sensitive_names=key != "env_http_headers",
        )
    for key in SITE_AI_CODEX_PROVIDER_INTEGER_KEYS:
        if key not in provider:
            continue
        value = provider[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise CodexAgentTurnError(
                f"selected Codex provider {key} is invalid"
            )
        sanitized[key] = value
    for key in SITE_AI_CODEX_PROVIDER_BOOLEAN_KEYS:
        if key not in provider:
            continue
        value = provider[key]
        if not isinstance(value, bool):
            raise CodexAgentTurnError(
                f"selected Codex provider {key} is invalid"
            )
        sanitized[key] = value

    auth_modes = sum(
        (
            bool(sanitized.get("env_key")),
            sanitized.get("requires_openai_auth") is True,
        )
    )
    if auth_modes > 1:
        raise CodexAgentTurnError(
            "selected Codex provider authentication settings conflict"
        )

    return sanitized


def _read_source_provider_config(source_home: Path) -> dict[str, object]:
    """Read the selected provider and non-executable transport preferences."""
    config_path = source_home / "config.toml"
    if not config_path.exists():
        return {}
    if config_path.is_symlink():
        raise CodexAgentTurnError("source Codex config must be a regular file")
    try:
        info = config_path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise CodexAgentTurnError("source Codex config must be a regular file")
        with config_path.open("rb") as handle:
            source = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CodexAgentTurnError("source Codex provider config is unreadable") from exc
    sanitized: dict[str, object] = {}
    selected = source.get("model_provider")
    selected_provider_table = False
    if selected is not None:
        if not isinstance(selected, str) or not selected.strip():
            raise CodexAgentTurnError(
                "source Codex model_provider must be a non-empty string"
            )
        selected = selected.strip()
        sanitized["model_provider"] = selected
        providers = source.get("model_providers")
        if providers is not None:
            if not isinstance(providers, dict):
                raise CodexAgentTurnError("source Codex model_providers must be a table")
            provider = providers.get(selected)
            if provider is not None:
                selected_provider_table = True
                sanitized["model_providers"] = {
                    selected: _sanitize_selected_codex_provider(
                        provider,
                        selected=selected,
                    )
                }
        if selected == "amazon-bedrock" and "model_providers" not in sanitized:
            raise CodexAgentTurnError(
                "selected Codex amazon-bedrock provider is unavailable in the isolated runtime"
            )
    if SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY in source:
        # ``openai_base_url`` is the documented transport override for the
        # built-in ``openai`` provider.  It is unrelated to a selected custom
        # provider (including an explicitly declared provider table named
        # ``openai``), so only project it for the actual built-in selection.
        builtin_openai_selected = (
            (selected is None or selected == "openai")
            and not selected_provider_table
        )
        if builtin_openai_selected:
            sanitized[SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY] = (
                _validate_provider_base_url(
                    source[SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY]
                )
            )
    for key in SITE_AI_CODEX_INHERITED_ROOT_CONFIG_KEYS:
        if key not in source:
            continue
        value = source[key]
        if not isinstance(value, str) or not value.strip():
            raise CodexAgentTurnError(
                "source Codex service_tier must be a non-empty string"
            )
        sanitized[key] = value.strip()
    source_features = source.get("features")
    if source_features is not None:
        if not isinstance(source_features, dict):
            raise CodexAgentTurnError("source Codex features must be a table")
        inherited_features: dict[str, bool] = {}
        for key in SITE_AI_CODEX_INHERITED_FEATURE_CONFIG_KEYS:
            if key not in source_features:
                continue
            value = source_features[key]
            if not isinstance(value, bool):
                raise CodexAgentTurnError(
                    f"source Codex features.{key} must be a boolean"
                )
            inherited_features[key] = value
        if inherited_features:
            sanitized["features"] = inherited_features
    return sanitized


def _encode_isolated_provider_config(payload: dict[str, object]) -> str:
    lines: list[str] = []
    for key in sorted(payload):
        lines.append(f"{key} = {_toml_literal(payload[key])}")
    encoded = "\n".join(lines) + ("\n" if lines else "")
    try:
        decoded = tomllib.loads(encoded)
    except tomllib.TOMLDecodeError as exc:
        raise CodexAgentTurnError("failed to encode isolated Codex provider config") from exc
    if decoded != payload:
        raise CodexAgentTurnError("isolated Codex provider config did not round-trip")
    return encoded


def _validate_isolated_provider_config(config_path: Path) -> dict[str, object]:
    if config_path.is_symlink():
        raise CodexAgentTurnError("isolated Codex config must be a regular file")
    try:
        info = config_path.stat()
        if not stat.S_ISREG(info.st_mode):
            raise CodexAgentTurnError("isolated Codex config must be a regular file")
        with config_path.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CodexAgentTurnError("isolated Codex provider config is unreadable") from exc
    allowed = {
        "features",
        "model_provider",
        "model_providers",
        SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY,
        *SITE_AI_CODEX_INHERITED_ROOT_CONFIG_KEYS,
    }
    if set(payload) - allowed:
        raise CodexAgentTurnError("isolated Codex config contains unsafe settings")
    service_tier = payload.get("service_tier")
    if service_tier is not None and (
        not isinstance(service_tier, str) or not service_tier
    ):
        raise CodexAgentTurnError("isolated Codex service_tier is invalid")
    features = payload.get("features")
    if features is not None:
        if not isinstance(features, dict) or set(features) - set(
            SITE_AI_CODEX_INHERITED_FEATURE_CONFIG_KEYS
        ):
            raise CodexAgentTurnError("isolated Codex feature config is invalid")
        if any(not isinstance(value, bool) for value in features.values()):
            raise CodexAgentTurnError("isolated Codex feature config is invalid")
    selected = payload.get("model_provider")
    providers = payload.get("model_providers")
    openai_base_url = payload.get(SITE_AI_CODEX_BUILTIN_OPENAI_BASE_URL_KEY)
    if openai_base_url is not None:
        if _validate_provider_base_url(openai_base_url) != openai_base_url:
            raise CodexAgentTurnError("isolated Codex openai_base_url is invalid")
        if selected not in {None, "openai"} or providers is not None:
            raise CodexAgentTurnError(
                "isolated Codex openai_base_url has no built-in openai selection"
            )
    if selected is None:
        if providers is not None:
            raise CodexAgentTurnError("isolated Codex provider table has no selection")
        return payload
    if not isinstance(selected, str) or not selected:
        raise CodexAgentTurnError("isolated Codex model_provider is invalid")
    if selected == "amazon-bedrock":
        raise CodexAgentTurnError(
            "selected Codex amazon-bedrock provider is unavailable in the isolated runtime"
        )
    if providers is not None:
        if not isinstance(providers, dict) or set(providers) != {selected}:
            raise CodexAgentTurnError(
                "isolated Codex config must contain only the selected provider"
            )
        if not isinstance(providers[selected], dict):
            raise CodexAgentTurnError("isolated Codex provider definition is invalid")
        normalized = _sanitize_selected_codex_provider(
            providers[selected],
            selected=selected,
        )
        if normalized != providers[selected]:
            raise CodexAgentTurnError("isolated Codex provider definition is invalid")
    return payload


def _selected_codex_provider_env_names(codex_home: Path) -> tuple[str, ...]:
    """Return only environment references declared by the selected provider."""

    payload = _validate_isolated_provider_config(codex_home / "config.toml")
    selected = payload.get("model_provider")
    providers = payload.get("model_providers")
    provider = (
        providers.get(selected)
        if isinstance(selected, str) and isinstance(providers, dict)
        else None
    )
    references: set[str] = set()
    if isinstance(provider, dict):
        env_key = provider.get("env_key")
        if env_key is not None:
            if not isinstance(env_key, str):
                raise CodexAgentTurnError("selected Codex provider env_key is invalid")
            references.add(env_key)
        env_http_headers = provider.get("env_http_headers")
        if env_http_headers is not None:
            if not isinstance(env_http_headers, Mapping):
                raise CodexAgentTurnError(
                    "selected Codex provider env_http_headers is invalid"
                )
            if any(not isinstance(value, str) for value in env_http_headers.values()):
                raise CodexAgentTurnError(
                    "selected Codex provider env_http_headers is invalid"
                )
            references.update(env_http_headers.values())
    elif selected in {None, "openai"}:
        # File-backed ChatGPT/API authentication remains preferred when the
        # isolated home contains the copied regular auth file.  Otherwise the
        # built-in provider's documented environment credential is the one
        # selected authentication reference; custom providers never inherit it.
        auth_path = codex_home / "auth.json"
        if not auth_path.exists():
            references.add(SITE_AI_CODEX_BUILTIN_OPENAI_API_KEY_ENV)
    if any(
        not name
        or name != name.strip()
        or "\x00" in name
        or "=" in name
        for name in references
    ):
        raise CodexAgentTurnError(
            "selected Codex provider environment reference is invalid"
        )
    return tuple(sorted(references))


def build_site_ai_codex_subprocess_env(
    *,
    codex_home: str | os.PathLike[str],
    home: str | os.PathLike[str],
    base_env: Mapping[str, str] | None = None,
    mcp_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the one production/preflight Codex child environment."""

    resolved_codex_home = Path(codex_home).expanduser().resolve(strict=False)
    resolved_home = Path(home).expanduser().resolve(strict=False)
    explicit_mcp: dict[str, str] = {}
    if mcp_env is not None:
        expected = {
            BROKER_SOCKET_ENV,
            BROKER_TOKEN_ENV,
            SQLALCHEMY_CEXT_RUNTIME_ENV,
            "PYTHONPATH",
        }
        if set(mcp_env) != expected:
            raise CodexAgentTurnError(
                "site-AI Codex MCP subprocess environment is invalid"
            )
        explicit_mcp = {str(name): str(value) for name, value in mcp_env.items()}
        if (
            any(not value or "\x00" in value for value in explicit_mcp.values())
            or explicit_mcp[SQLALCHEMY_CEXT_RUNTIME_ENV]
            != SQLALCHEMY_CEXT_RUNTIME_DISABLED
        ):
            raise CodexAgentTurnError(
                "site-AI Codex MCP subprocess environment is invalid"
            )
    try:
        return site_ai_codex_allowlisted_env(
            home=str(resolved_home),
            codex_home=str(resolved_codex_home),
            base_env=base_env,
            extra_env_names=_selected_codex_provider_env_names(
                resolved_codex_home
            ),
            explicit_env=explicit_mcp,
        )
    except CliRuntimeConfigError as exc:
        raise CodexAgentTurnError(
            "site-AI Codex subprocess environment is invalid"
        ) from exc


def _isolated_codex_credential_values(
    codex_home: Path,
    *,
    environment: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Read credential leaves for host-only model-boundary matching.

    Values returned here must never enter prompts, argv, exceptions, or metrics.
    The caller uses them only as exact forbidden literals and the public audit
    reports value-free category counts.
    """

    def collect(
        value: object,
        *,
        sensitive_parent: bool = False,
        skip_environment_references: bool = False,
    ) -> set[str]:
        found: set[str] = set()
        if isinstance(value, dict):
            for raw_key, child in value.items():
                normalized_key = re.sub(
                    r"[^a-z0-9]+",
                    "_",
                    str(raw_key).strip().casefold(),
                ).strip("_")
                if skip_environment_references and normalized_key in {
                    "env_http_headers",
                    "env_key",
                }:
                    # These leaves name host environment variables; they are
                    # not credentials themselves. Resolve only the selected
                    # provider's references below without returning the names.
                    continue
                sensitive = sensitive_parent or any(
                    marker in normalized_key
                    for marker in _CODEX_CREDENTIAL_KEY_MARKERS
                )
                found.update(
                    collect(
                        child,
                        sensitive_parent=sensitive,
                        skip_environment_references=skip_environment_references,
                    )
                )
            return found
        if isinstance(value, list):
            for child in value:
                found.update(
                    collect(
                        child,
                        sensitive_parent=sensitive_parent,
                        skip_environment_references=skip_environment_references,
                    )
                )
            return found
        if isinstance(value, str):
            literal = value.strip()
            if sensitive_parent and literal:
                found.add(literal)
                return found
            try:
                parsed = urlsplit(literal)
            except ValueError:
                return found
            if parsed.scheme and parsed.netloc and "@" in parsed.netloc:
                # Match the complete credential-bearing URL without exposing
                # any of its components through metrics or diagnostics.
                found.add(literal)
        return found

    values: set[str] = set()
    config_path = codex_home / "config.toml"
    if os.path.lexists(config_path):
        config_payload = _validate_isolated_provider_config(config_path)
        values.update(
            collect(
                config_payload,
                skip_environment_references=True,
            )
        )
        if environment is not None:
            selected = config_payload.get("model_provider")
            providers = config_payload.get("model_providers")
            selected_provider = (
                providers.get(selected)
                if isinstance(selected, str) and isinstance(providers, dict)
                else None
            )
            if isinstance(selected_provider, dict):
                references: set[str] = set()
                env_key = selected_provider.get("env_key")
                if isinstance(env_key, str) and env_key:
                    references.add(env_key)
                env_http_headers = selected_provider.get("env_http_headers")
                if isinstance(env_http_headers, Mapping):
                    references.update(
                        name
                        for name in env_http_headers.values()
                        if isinstance(name, str) and name
                    )
                for name in references:
                    environment_value = environment.get(name)
                    if isinstance(environment_value, str):
                        literal = environment_value.strip()
                        if literal:
                            values.add(literal)

    auth_path = codex_home / "auth.json"
    if os.path.lexists(auth_path):
        if auth_path.is_symlink():
            raise CodexAgentTurnError(
                "isolated Codex credential inventory is unavailable"
            )
        try:
            info = auth_path.stat()
            if not stat.S_ISREG(info.st_mode):
                raise CodexAgentTurnError(
                    "isolated Codex credential inventory is unavailable"
                )
            auth_payload = json.loads(auth_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise CodexAgentTurnError(
                "isolated Codex credential inventory is unavailable"
            ) from exc
        values.update(collect(auth_payload))
    return tuple(sorted(values))


def _atomic_private_write(path: Path, payload: bytes) -> None:
    tmp_path = path.with_name(f".{path.name}.pending")
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = -1
    created = False
    try:
        descriptor = os.open(os.fspath(tmp_path), flags, 0o600)
        created = True
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            descriptor = -1
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        path.chmod(0o600)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        if created:
            tmp_path.unlink(missing_ok=True)
        raise


def _redact_codex_provider_credentials(value: object) -> object:
    """Preserve provider schema while replacing preflight credential leaves."""

    def redact_url_userinfo(literal: str) -> str:
        try:
            parsed = urlsplit(literal)
        except ValueError:
            return literal
        if not parsed.scheme or not parsed.netloc or "@" not in parsed.netloc:
            return literal
        authority = parsed.netloc.rsplit("@", 1)[1]
        if not authority:
            return "site-ai-preflight-redacted"
        return urlunsplit(
            (parsed.scheme, authority, parsed.path, parsed.query, parsed.fragment)
        )

    def redact(item: object, *, sensitive_parent: bool = False) -> object:
        if isinstance(item, dict):
            sanitized: dict[str, object] = {}
            for raw_key, child in item.items():
                key = str(raw_key)
                normalized_key = re.sub(
                    r"[^a-z0-9]+",
                    "_",
                    key.strip().casefold(),
                ).strip("_")
                if normalized_key.endswith("base_url") and isinstance(child, str):
                    sanitized[key] = (
                        "http://127.0.0.1:0/site-ai-preflight-redacted"
                    )
                    continue
                sensitive = sensitive_parent or any(
                    marker in normalized_key
                    for marker in _CODEX_CREDENTIAL_KEY_MARKERS
                )
                sanitized[key] = redact(child, sensitive_parent=sensitive)
            return sanitized
        if isinstance(item, list):
            return [
                redact(child, sensitive_parent=sensitive_parent)
                for child in item
            ]
        if sensitive_parent and isinstance(item, str):
            return "site-ai-preflight-redacted"
        if isinstance(item, str):
            return redact_url_userinfo(item)
        return item

    return redact(value)


def _copy_source_auth(source_home: Path, target: Path) -> bool:
    source = source_home / "auth.json"
    if not source.exists():
        return False
    if source.is_symlink():
        raise CodexAgentTurnError("source Codex auth must be a regular file")
    try:
        info = source.stat()
        if not stat.S_ISREG(info.st_mode):
            raise CodexAgentTurnError("source Codex auth must be a regular file")
        payload = source.read_bytes()
    except OSError as exc:
        raise CodexAgentTurnError("source Codex auth is unreadable") from exc
    _atomic_private_write(target, payload)
    return True


def _codex_home_process_start_time(pid: int) -> str | None:
    """Return Linux's boot-relative process start tick without exposing argv."""
    try:
        payload = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        # An unreadable live process must never be classified as stale.
        return ""
    _head, separator, tail = payload.rpartition(")")
    fields = tail.strip().split() if separator else []
    # ``tail`` starts at proc(5) field 3; starttime is field 22.
    return fields[19] if len(fields) > 19 and fields[19].isdigit() else ""


def _codex_home_boot_id() -> str:
    try:
        value = Path("/proc/sys/kernel/random/boot_id").read_text(
            encoding="ascii"
        ).strip()
    except OSError:
        return ""
    try:
        return str(UUID(value))
    except ValueError:
        return ""


def _current_codex_home_owner() -> dict[str, object]:
    pid = os.getpid()
    start_time = _codex_home_process_start_time(pid)
    boot_id = _codex_home_boot_id()
    if not start_time or not boot_id:
        raise CodexAgentTurnError("isolated Codex home owner is unavailable")
    return {
        "pid": pid,
        "process_start_time": start_time,
        "boot_id": boot_id,
    }


def _new_codex_home_marker() -> dict[str, object]:
    return {
        "profile": SITE_AI_CODEX_HOME_PROFILE,
        "version": SITE_AI_CODEX_HOME_MARKER_VERSION,
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "owner": _current_codex_home_owner(),
    }


def _read_codex_home_marker(marker: Path, *, action: str) -> dict[str, object]:
    marker_label = f"{action} marker" if action else "marker"
    if marker.is_symlink() or not marker.is_file():
        raise CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        )
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CodexAgentTurnError(
            f"isolated Codex home {marker_label} is unreadable"
        ) from exc
    if not isinstance(payload, dict) or set(payload) != {
        "profile",
        "version",
        "created_at",
        "owner",
    }:
        raise CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        )
    owner = payload.get("owner")
    if (
        payload.get("profile") != SITE_AI_CODEX_HOME_PROFILE
        or payload.get("version") != SITE_AI_CODEX_HOME_MARKER_VERSION
        or not isinstance(payload.get("created_at"), str)
        or not isinstance(owner, dict)
        or set(owner) != {"pid", "process_start_time", "boot_id"}
        or not isinstance(owner.get("pid"), int)
        or isinstance(owner.get("pid"), bool)
        or int(owner["pid"]) <= 0
        or not isinstance(owner.get("process_start_time"), str)
        or not str(owner["process_start_time"]).isdigit()
        or not isinstance(owner.get("boot_id"), str)
    ):
        raise CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        )
    try:
        created_at = datetime.fromisoformat(
            str(payload["created_at"]).replace("Z", "+00:00")
        )
        boot_id = str(UUID(str(owner["boot_id"])))
    except ValueError as exc:
        raise CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        ) from exc
    if (
        not str(payload["created_at"]).endswith("Z")
        or created_at.tzinfo is None
        or created_at.utcoffset() != UTC.utcoffset(created_at)
        or boot_id != owner["boot_id"]
    ):
        raise CodexAgentTurnError(
            f"isolated Codex home {marker_label} is invalid"
        )
    return payload


def _codex_home_owner_is_active(owner: dict[str, object]) -> bool:
    current_boot_id = _codex_home_boot_id()
    if not current_boot_id:
        return True
    if owner["boot_id"] != current_boot_id:
        return False
    start_time = _codex_home_process_start_time(int(owner["pid"]))
    if start_time == "":
        return True
    return start_time is not None and start_time == owner["process_start_time"]


def _validate_codex_home_secret_copies(target: Path) -> tuple[Path, ...]:
    paths = tuple(
        target / name
        for name in (
            "config.toml",
            "auth.json",
            ".config.toml.pending",
            ".auth.json.pending",
        )
    )
    for path in paths:
        if not os.path.lexists(path):
            continue
        try:
            info = path.stat(follow_symlinks=False)
        except OSError:
            raise CodexAgentTurnError(
                "isolated Codex home secret copy is invalid"
            ) from None
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise CodexAgentTurnError(
                "isolated Codex home secret copy is invalid"
            )
    return paths


def _remove_codex_home_secret_copies(target: Path) -> None:
    paths = _validate_codex_home_secret_copies(target)
    for path in paths:
        path.unlink(missing_ok=True)


def _cleanup_anonymous_codex_native_runtime(codex_home: Path) -> None:
    """Remove only the native tree bound to one validated anonymous session."""

    runtime_root = site_ai_codex_anonymous_runtime_root()
    try:
        resolved_runtime_root = runtime_root.resolve(strict=True)
        resolved_home = codex_home.resolve(strict=True)
    except OSError:
        return
    session_root = resolved_home.parent
    if (
        resolved_home.name != "codex-home"
        or session_root.parent != resolved_runtime_root
        or re.fullmatch(
            re.escape(SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX) + r"[0-9a-f]{32}",
            session_root.name,
        )
        is None
    ):
        return
    native_parent = site_ai_codex_anonymous_native_runtime_root()
    if not os.path.lexists(native_parent):
        return
    if native_parent.is_symlink() or not native_parent.is_dir():
        raise CodexAgentTurnError("anonymous Codex native runtime cleanup is invalid")
    _validate_owned_codex_home_directory(
        native_parent,
        label="anonymous native cleanup root",
    )
    native_root = native_parent / session_root.name
    if not os.path.lexists(native_root):
        return
    if native_root.is_symlink() or not native_root.is_dir():
        raise CodexAgentTurnError("anonymous Codex native runtime cleanup is invalid")
    expected_files = {
        Path("bin/codex"),
        Path(f"bin/{SITE_AI_CODEX_CODE_MODE_HOST}"),
        Path("codex-resources/zsh/bin/zsh"),
    }
    expected_directories = {
        Path("bin"),
        Path("codex-resources"),
        Path("codex-resources/zsh"),
        Path("codex-resources/zsh/bin"),
    }
    observed_files: set[Path] = set()
    observed_directories: set[Path] = set()
    try:
        for item in native_root.rglob("*"):
            relative = item.relative_to(native_root)
            if item.is_symlink():
                raise CodexAgentTurnError(
                    "anonymous Codex native runtime cleanup is invalid"
                )
            if item.is_dir():
                observed_directories.add(relative)
            elif item.is_file():
                observed_files.add(relative)
            else:
                raise CodexAgentTurnError(
                    "anonymous Codex native runtime cleanup is invalid"
                )
    except OSError:
        raise CodexAgentTurnError(
            "anonymous Codex native runtime cleanup is invalid"
        ) from None
    if (
        observed_files != expected_files
        or observed_directories != expected_directories
    ):
        raise CodexAgentTurnError("anonymous Codex native runtime cleanup is invalid")
    for relative in expected_files:
        target = native_root / relative
        if target.is_symlink() or not _is_executable_elf(target):
            raise CodexAgentTurnError(
                "anonymous Codex native runtime cleanup is invalid"
            )
    for relative in expected_directories:
        _validate_owned_codex_home_directory(
            native_root / relative,
            label="anonymous native cleanup directory",
        )
    _validate_owned_codex_home_directory(
        native_root,
        label="anonymous native cleanup session",
    )
    try:
        for relative in expected_files:
            (native_root / relative).unlink()
        for relative in sorted(
            expected_directories,
            key=lambda path: len(path.parts),
            reverse=True,
        ):
            (native_root / relative).rmdir()
        native_root.rmdir()
    except OSError:
        raise CodexAgentTurnError(
            "anonymous Codex native runtime cleanup failed"
        ) from None


def _validate_owned_codex_home_directory(path: Path, *, label: str) -> None:
    try:
        info = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise CodexAgentTurnError(f"Codex home scrub {label} is invalid") from exc
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) & 0o022
    ):
        raise CodexAgentTurnError(f"Codex home scrub {label} is invalid")


def scrub_stale_site_ai_codex_homes(
    run_root: str | os.PathLike[str],
) -> dict[str, int]:
    """Remove credentials from inactive immediate ``*/codex-home`` children.

    The marker and all rollout/session evidence are deliberately retained for
    host-side audit. Any ambiguous path, marker, owner, or secret-copy type
    fails closed instead of being followed or removed.
    """
    lexical_root = Path(run_root).expanduser()
    if not lexical_root.is_absolute() or lexical_root.is_symlink():
        raise CodexAgentTurnError("Codex home scrub root is invalid")
    root = lexical_root.resolve(strict=False)
    if not root.exists():
        return {"homes_checked": 0, "active_homes": 0, "stale_homes": 0}
    if not root.is_dir():
        raise CodexAgentTurnError("Codex home scrub root is invalid")
    _validate_owned_codex_home_directory(root, label="root")
    audit = {"homes_checked": 0, "active_homes": 0, "stale_homes": 0}
    for run_dir in root.iterdir():
        if run_dir.is_symlink():
            raise CodexAgentTurnError("Codex home scrub run directory is invalid")
        if not run_dir.is_dir():
            continue
        _validate_owned_codex_home_directory(run_dir, label="run directory")
        target = run_dir / "codex-home"
        if not os.path.lexists(target):
            continue
        audit["homes_checked"] += 1
        if target.is_symlink() or not target.is_dir():
            raise CodexAgentTurnError("Codex home scrub target is invalid")
        _validate_owned_codex_home_directory(target, label="target")
        resolved_target = target.resolve(strict=True)
        if (
            resolved_target.name != "codex-home"
            or resolved_target.parent.parent != root
        ):
            raise CodexAgentTurnError("Codex home scrub target escaped its root")
        marker = resolved_target / SITE_AI_CODEX_HOME_MARKER
        if not os.path.lexists(marker):
            secret_paths = _validate_codex_home_secret_copies(resolved_target)
            if any(os.path.lexists(path) for path in secret_paths):
                raise CodexAgentTurnError("Codex home scrub marker is missing")
            continue
        marker_payload = _read_codex_home_marker(marker, action="scrub")
        owner = marker_payload["owner"]
        assert isinstance(owner, dict)
        if _codex_home_owner_is_active(owner):
            audit["active_homes"] += 1
            continue
        _remove_codex_home_secret_copies(resolved_target)
        _cleanup_anonymous_codex_native_runtime(resolved_target)
        audit["stale_homes"] += 1
    return audit


def site_ai_codex_anonymous_runtime_root() -> Path:
    """Return the host-owned root for identity-free CLI workspace paths."""

    return (
        Path(tempfile.gettempdir()).resolve(strict=True)
        / SITE_AI_CODEX_ANONYMOUS_RUNTIME_DIR
    )


def site_ai_codex_anonymous_native_runtime_root() -> Path:
    """Return the separate host-owned root for anonymous native executables."""

    return (
        Path(tempfile.gettempdir()).resolve(strict=True)
        / SITE_AI_CODEX_ANONYMOUS_NATIVE_RUNTIME_DIR
    )


def _assert_clean_codex_instruction_ancestry(workspace: Path) -> None:
    """Reject hidden project instructions inherited above the clean-room cwd."""

    try:
        current = workspace.resolve(strict=True)
    except OSError as exc:
        raise CodexAgentTurnError(
            "anonymous Codex workspace instruction ancestry is unavailable"
        ) from exc
    while True:
        for name in ("AGENTS.md", "AGENTS.override.md"):
            candidate = current / name
            if os.path.lexists(candidate):
                raise CodexAgentTurnError(
                    "anonymous Codex workspace instruction ancestry is not clean"
                )
        parent = current.parent
        if parent == current:
            break
        current = parent


def prepare_site_ai_codex_runtime() -> dict[str, Path]:
    """Create one fresh anonymous workspace and Codex home.

    The random segment is unrelated to any apex, repository, evaluation, or
    generation run. Stale homes under this dedicated root are credential-
    scrubbed first; their rollout evidence is never used as model input.
    """

    runtime_root = site_ai_codex_anonymous_runtime_root()
    if runtime_root.is_symlink():
        raise CodexAgentTurnError("anonymous Codex runtime root is invalid")
    runtime_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    runtime_root.chmod(0o700)
    _validate_owned_codex_home_directory(runtime_root, label="anonymous root")
    scrub_stale_site_ai_codex_homes(runtime_root)

    session_root: Path | None = None
    for _attempt in range(8):
        candidate = runtime_root / (
            SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX + secrets.token_hex(16)
        )
        try:
            candidate.mkdir(mode=0o700)
        except FileExistsError:
            continue
        session_root = candidate
        break
    if session_root is None:
        raise CodexAgentTurnError("anonymous Codex runtime allocation failed")

    workspace = session_root / "workspace"
    workspace.mkdir(mode=0o700)
    _assert_clean_codex_instruction_ancestry(workspace)
    codex_home = session_root / "codex-home"
    try:
        prepare_site_ai_codex_home(codex_home)
    except Exception:
        with suppress(OSError):
            codex_home.rmdir()
        with suppress(OSError):
            workspace.rmdir()
        with suppress(OSError):
            session_root.rmdir()
        raise
    return {
        "session_root": session_root,
        "workspace": workspace,
        "codex_home": codex_home,
    }


def _anonymous_cli_path_literals(
    workspace: Path,
    codex_home: Path,
) -> tuple[str, str]:
    """Validate the only anonymous CLI roots allowed in model bootstrap."""

    runtime_root = site_ai_codex_anonymous_runtime_root()
    try:
        resolved_root = runtime_root.resolve(strict=True)
        resolved_workspace = workspace.resolve(strict=True)
        resolved_home = codex_home.resolve(strict=True)
    except OSError as exc:
        raise CodexAgentTurnError("anonymous Codex CLI paths are unavailable") from exc
    session_root = resolved_workspace.parent
    if (
        resolved_workspace.name != "workspace"
        or resolved_home.name != "codex-home"
        or resolved_home.parent != session_root
        or session_root.parent != resolved_root
        or re.fullmatch(
            re.escape(SITE_AI_CODEX_ANONYMOUS_SESSION_PREFIX) + r"[0-9a-f]{32}",
            session_root.name,
        )
        is None
    ):
        raise CodexAgentTurnError("anonymous Codex CLI paths are invalid")
    for path, label in (
        (resolved_root, "anonymous root"),
        (session_root, "anonymous session"),
        (resolved_workspace, "anonymous workspace"),
        (resolved_home, "anonymous home"),
    ):
        _validate_owned_codex_home_directory(path, label=label)
    return str(resolved_workspace), str(resolved_home)


def _ensure_private_codex_sessions_root(target: Path) -> None:
    sessions = target / "sessions"
    if not os.path.lexists(sessions):
        sessions.mkdir(mode=0o700)
    try:
        identity = sessions.lstat()
    except OSError as exc:
        raise CodexAgentTurnError(
            "isolated Codex sessions root is unavailable"
        ) from exc
    if (
        stat.S_ISLNK(identity.st_mode)
        or not stat.S_ISDIR(identity.st_mode)
        or identity.st_uid != os.geteuid()
        or stat.S_IMODE(identity.st_mode) != 0o700
    ):
        raise CodexAgentTurnError(
            "isolated Codex sessions root must be a private owned directory"
        )


def _validate_private_codex_home_root(target: Path) -> None:
    try:
        identity = target.lstat()
    except OSError as exc:
        raise CodexAgentTurnError(
            "isolated Codex home is unavailable"
        ) from exc
    if (
        stat.S_ISLNK(identity.st_mode)
        or not stat.S_ISDIR(identity.st_mode)
        or identity.st_uid != os.geteuid()
        or stat.S_IMODE(identity.st_mode) != 0o700
    ):
        raise CodexAgentTurnError(
            "isolated Codex home must be a private owned directory"
        )


def _validate_private_codex_home_file(
    path: Path,
    *,
    label: str,
    required: bool,
) -> bool:
    if not os.path.lexists(path):
        if required:
            raise CodexAgentTurnError(f"isolated Codex {label} is unavailable")
        return False
    try:
        identity = path.stat(follow_symlinks=False)
    except OSError as exc:
        raise CodexAgentTurnError(
            f"isolated Codex {label} is unavailable"
        ) from exc
    if (
        not stat.S_ISREG(identity.st_mode)
        or identity.st_uid != os.geteuid()
        or stat.S_IMODE(identity.st_mode) != 0o600
    ):
        raise CodexAgentTurnError(
            f"isolated Codex {label} must be a private owned regular file"
        )
    return True


def prepare_site_ai_codex_home(
    codex_home: str | os.PathLike[str],
    *,
    source_codex_home: str | os.PathLike[str] | None = None,
    copy_auth: bool = True,
    redact_provider_credentials: bool = False,
) -> dict[str, object]:
    """Create or validate one run-scoped Codex home with safe config/auth."""
    if type(copy_auth) is not bool or type(redact_provider_credentials) is not bool:
        raise TypeError(
            "copy_auth and redact_provider_credentials must be bool"
        )
    target_lexical = Path(codex_home).expanduser()
    if not target_lexical.is_absolute():
        raise CodexAgentTurnError("isolated Codex home path must be absolute")
    if target_lexical.is_symlink():
        raise CodexAgentTurnError("isolated Codex home must not be a symlink")
    target = target_lexical.resolve(strict=False)
    source = _source_codex_home(source_codex_home)
    if _paths_overlap(target, source):
        raise CodexAgentTurnError("isolated Codex home must be separate from source home")
    marker = target / SITE_AI_CODEX_HOME_MARKER
    config_path = target / "config.toml"
    auth_path = target / "auth.json"
    if os.path.lexists(marker):
        _validate_private_codex_home_root(target)
        _validate_private_codex_home_file(
            marker,
            label="home marker",
            required=True,
        )
        _validate_private_codex_home_file(
            config_path,
            label="config",
            required=True,
        )
        auth_copied = _validate_private_codex_home_file(
            auth_path,
            label="auth",
            required=False,
        )
        marker_payload = _read_codex_home_marker(marker, action="")
        if marker_payload["owner"] != _current_codex_home_owner():
            raise CodexAgentTurnError(
                "isolated Codex home belongs to another process"
            )
        provider = _validate_isolated_provider_config(config_path)
        _ensure_private_codex_sessions_root(target)
        return {
            "isolated_codex_home": True,
            "provider_selected": "model_provider" in provider,
            "provider_table_copied": "model_providers" in provider,
            "auth_copied": auth_copied,
        }
    if target.exists() and any(target.iterdir()):
        raise CodexAgentTurnError("uninitialized isolated Codex home is not empty")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.chmod(0o700)
    try:
        provider = _read_source_provider_config(source)
        if redact_provider_credentials:
            redacted = _redact_codex_provider_credentials(provider)
            if not isinstance(redacted, dict):
                raise CodexAgentTurnError(
                    "preflight Codex provider sanitization failed"
                )
            provider = redacted
        # Establish ownership before the first temporary provider/auth byte is
        # written, so every possible crash residue remains safely scrub-able.
        _atomic_private_write(
            marker,
            json.dumps(
                _new_codex_home_marker(),
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8"),
        )
        _atomic_private_write(
            config_path,
            _encode_isolated_provider_config(provider).encode("utf-8"),
        )
        auth_copied = _copy_source_auth(source, auth_path) if copy_auth else False
        _ensure_private_codex_sessions_root(target)
    except Exception:
        for partial_path in (config_path, auth_path):
            # Cleanup is secondary to the provider/auth preparation error.
            # A permission race may leave residue for the next stale scrubber,
            # but must not replace the actionable root exception.
            with suppress(Exception):
                partial_path.unlink(missing_ok=True)
        if not any(os.path.lexists(path) for path in (config_path, auth_path)):
            with suppress(Exception):
                marker.unlink(missing_ok=True)
        raise
    return {
        "isolated_codex_home": True,
        "provider_selected": "model_provider" in provider,
        "provider_table_copied": "model_providers" in provider,
        "auth_copied": auth_copied,
    }


def cleanup_site_ai_codex_home(codex_home: str | os.PathLike[str]) -> None:
    """Remove only run-scoped provider/auth copies after all resumes finish."""
    target = Path(codex_home).expanduser()
    if not target.is_absolute() or target.is_symlink():
        raise CodexAgentTurnError("isolated Codex home cleanup target is invalid")
    if not target.exists():
        return
    marker = target / SITE_AI_CODEX_HOME_MARKER
    if not os.path.lexists(marker):
        secret_paths = _validate_codex_home_secret_copies(target)
        if any(os.path.lexists(path) for path in secret_paths):
            raise CodexAgentTurnError(
                "isolated Codex home cleanup marker is invalid"
            )
        # ``prepare`` removes its partial marker and copies itself. This makes
        # the outer safety cleanup idempotent without weakening marked homes.
        _cleanup_anonymous_codex_native_runtime(target)
        return
    marker_payload = _read_codex_home_marker(marker, action="cleanup")
    if marker_payload["owner"] != _current_codex_home_owner():
        raise CodexAgentTurnError(
            "isolated Codex home cleanup belongs to another process"
        )
    _remove_codex_home_secret_copies(target)
    _cleanup_anonymous_codex_native_runtime(target)


def _new_site_ai_codex_permission_profile() -> str:
    return f"{SITE_AI_CODEX_PERMISSION_PROFILE}_{secrets.token_hex(16)}"


def _site_ai_codex_permission_profile_config(
    *,
    sandbox: str,
    native_helper: Path | None = None,
    rtk_path: Path | None = None,
    discover_rtk: bool = True,
    profile_name: str | None = None,
) -> tuple[str, dict[str, object]]:
    """Build the inline named profile and a path-free audit description."""
    workspace_access = {
        "read-only": "read",
        "workspace-write": "write",
    }.get(str(sandbox))
    if workspace_access is None:
        raise CodexAgentTurnError(
            "site-ai Codex sandbox must be read-only or workspace-write"
        )
    helper = native_helper or _resolve_native_codex_helper()
    if not helper.is_absolute():
        raise CodexAgentTurnError("site-ai Codex native sandbox helper path must be absolute")
    code_mode_host = helper.with_name(SITE_AI_CODEX_CODE_MODE_HOST)
    native_zsh = (
        helper.parent.parent
        / "codex-resources"
        / "zsh"
        / "bin"
        / "zsh"
    )
    guide = _resolve_site_ai_codex_rtk_path() if discover_rtk and rtk_path is None else rtk_path
    filesystem: list[tuple[str, str]] = [
        (":minimal", "read"),
        (":workspace_roots", workspace_access),
        ("/etc", "deny"),
        ("/proc", "deny"),
        (str(helper), "read"),
        (str(code_mode_host), "read"),
        (str(native_zsh), "read"),
    ]
    if guide is not None:
        if not guide.is_absolute():
            raise CodexAgentTurnError("site-ai Codex RTK guide path must be absolute")
        filesystem.append((str(guide), "read"))
    encoded_filesystem = ",".join(
        f"{json.dumps(path)}={json.dumps(access)}"
        for path, access in filesystem
    )
    selected_profile = profile_name or _new_site_ai_codex_permission_profile()
    if not re.fullmatch(r"[a-z][a-z0-9_]{15,96}", selected_profile):
        raise CodexAgentTurnError("site-ai Codex permission profile name is invalid")
    config = (
        f"permissions.{selected_profile}="
        f"{{filesystem={{{encoded_filesystem}}},network={{enabled=false}}}}"
    )
    audit = {
        "permission_profile": SITE_AI_CODEX_PERMISSION_PROFILE,
        "permission_profile_instance_randomized": selected_profile
        != SITE_AI_CODEX_PERMISSION_PROFILE,
        "permission_runtime": SITE_AI_CODEX_PERMISSION_RUNTIME,
        "workspace_access": workspace_access,
        "direct_network_enabled": False,
        "native_codex_helper_readable": True,
        "native_code_mode_host_readable": True,
        "native_zsh_readable": True,
        "native_runtime_model_access": "exact_files_read_only",
        # Codex's Linux bubblewrap runtime mounts a private procfs for the
        # sandbox PID namespace after applying filesystem path rules.  The
        # profile deny is defense in depth, not a truthful claim that the
        # private procfs is absent.  Preflight verifies that host PIDs are
        # hidden and that the readable private process environments are
        # scrubbed by the shell environment policy.
        "proc_model_access": "private_namespace_scrubbed",
        "rtk_guide_readable": guide is not None,
        "additional_workspace_roots": 0,
        "inherited_user_mcp_config_loaded": False,
        "effective_mcp_surface_verified": True,
        "registered_mcp_servers": [SITE_AI_CODEX_MCP_SERVER],
        # Permission-layer default reflects the fresh authoring phase; the
        # bounded-repair phase is narrowed by the model_audit override below.
        "web_search_enabled": SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE != "disabled",
        "web_search_mode": SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE,
        "apps_enabled": False,
        "apps_default_tools_approval_mode": (
            SITE_AI_CODEX_APPS_DEFAULT_TOOLS_APPROVAL_MODE
        ),
        "apps_destructive_enabled": SITE_AI_CODEX_APPS_DESTRUCTIVE_ENABLED,
        "apps_open_world_enabled": SITE_AI_CODEX_APPS_OPEN_WORLD_ENABLED,
        "apps_annotated_write_actions_require_approval": False,
        "apps_noninteractive_annotated_write_fail_closed": True,
        "external_plugins_enabled_by_launch_config": False,
        "external_user_skills_enabled_by_launch_config": False,
        "bundled_skills_enabled": False,
        "skill_instructions_included": False,
        "orchestrator_skills_enabled": False,
        "external_user_instructions_enabled_by_launch_config": False,
        "external_user_hooks_enabled_by_launch_config": False,
        # This audit describes the code-owned launch configuration.  Runtime
        # prompt-input observation belongs to the no-model preflight canary;
        # do not misreport an unobserved Codex world state as verified here.
        "external_world_state_observation": "not_observed",
        "disabled_optional_features": list(SITE_AI_CODEX_DISABLED_FEATURES),
    }
    return config, audit


def _site_ai_codex_permission_flags(
    *,
    sandbox: str,
    native_helper: Path | None = None,
    rtk_path: Path | None = None,
    discover_rtk: bool = True,
) -> tuple[list[str], dict[str, object]]:
    selected_profile = _new_site_ai_codex_permission_profile()
    config, audit = _site_ai_codex_permission_profile_config(
        sandbox=sandbox,
        native_helper=native_helper,
        rtk_path=rtk_path,
        discover_rtk=discover_rtk,
        profile_name=selected_profile,
    )
    return (
        [
            "-c",
            f'default_permissions="{selected_profile}"',
            "-c",
            config,
        ],
        audit,
    )


def _site_ai_codex_web_search_mode(*, validation_revision: bool) -> str:
    """Return the host-fixed web_search mode for the active capability phase."""

    if validation_revision:
        return SITE_AI_CODEX_VALIDATION_WEB_SEARCH_MODE
    return SITE_AI_CODEX_FRESH_WEB_SEARCH_MODE


def _site_ai_codex_capability_descriptor(
    capability_profile: str,
) -> dict[str, tuple[str, ...] | str]:
    if capability_profile == "fresh_authoring":
        return {
            "guard_mode": SITE_AI_CODEX_TOOL_GUARD_FRESH,
            "local_tools": tuple(sorted(SITE_AI_CODEX_ALLOWED_LOCAL_TOOLS)),
            "mcp_tools": tuple(
                f"mcp__webarchiver__{name}" for name in BUILD_DIRECT_TOOL_NAMES
            ),
            "tool_prefixes": tuple(SITE_AI_CODEX_ALLOWED_TOOL_PREFIXES),
        }
    if capability_profile == "bounded_repair":
        return {
            "guard_mode": SITE_AI_CODEX_TOOL_GUARD_VALIDATION,
            "local_tools": tuple(sorted(SITE_AI_CODEX_VALIDATION_LOCAL_TOOLS)),
            "mcp_tools": tuple(SITE_AI_CODEX_VALIDATION_MCP_TOOLS),
            "tool_prefixes": (),
        }
    raise CodexAgentTurnError("site-ai Codex capability profile is invalid")


def _site_ai_codex_tool_guard_flags(
    *,
    validation_revision: bool = False,
) -> list[str]:
    if type(validation_revision) is not bool:
        raise TypeError("validation_revision must be bool")
    capability = _site_ai_codex_capability_descriptor(
        "bounded_repair" if validation_revision else "fresh_authoring"
    )
    guard_profile = str(capability["guard_mode"])
    command = shlex.join(
        [
            sys.executable,
            "-B",
            "-m",
            "webarchiver.site_ai.codex_tool_guard",
            guard_profile,
        ]
    )
    config = (
        "hooks.PreToolUse=[{matcher=\"*\",hooks=[{type=\"command\",command="
        + json.dumps(command)
        + ",timeout=5,statusMessage=\"Applying site-AI tool policy\"}]}]"
    )
    return [
        "--enable",
        "hooks",
        "--dangerously-bypass-hook-trust",
        "-c",
        config,
    ]


def _site_ai_codex_app_policy_flags() -> list[str]:
    """Disable Apps independently at both feature and config layers."""

    return [
        "-c",
        "apps._default.enabled=false",
        "-c",
        "apps._default.default_tools_approval_mode="
        + json.dumps(SITE_AI_CODEX_APPS_DEFAULT_TOOLS_APPROVAL_MODE),
        "-c",
        "apps._default.destructive_enabled="
        + ("true" if SITE_AI_CODEX_APPS_DESTRUCTIVE_ENABLED else "false"),
        "-c",
        "apps._default.open_world_enabled=false",
    ]


def _site_ai_codex_skill_isolation_flags() -> list[str]:
    """Keep inherited skills and local memory out of the clean room."""

    return [
        "-c",
        "skills.bundled.enabled=false",
        "-c",
        "skills.include_instructions=false",
        "-c",
        "orchestrator.skills.enabled=false",
        "-c",
        "memories.use_memories=false",
        "-c",
        "memories.generate_memories=false",
    ]


def _authoring_mcp_env(values: dict[str, str]) -> dict[str, str]:
    expected = {BROKER_SOCKET_ENV, BROKER_TOKEN_ENV}
    if set(values) != expected:
        raise CodexAgentTurnError(
            "site-AI MCP requires exactly one host broker capability"
        )
    normalized = {str(name): str(value).strip() for name, value in values.items()}
    if any(not value or "\x00" in value for value in normalized.values()):
        raise CodexAgentTurnError("site-AI MCP capability is malformed")
    return normalized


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
        raise CodexAgentTurnError("site-ai Codex phase must be exactly 'build'")
    if type(anonymous_cli_runtime) is not bool:
        raise CodexAgentTurnError("anonymous_cli_runtime must be bool")
    if type(validation_revision) is not bool:
        raise CodexAgentTurnError("validation_revision must be bool")
    if host_only_forbidden_values is not None and not isinstance(
        host_only_forbidden_values,
        Mapping,
    ):
        raise CodexAgentTurnError(
            "host-only model-boundary inventory must be a mapping"
        )
    if (authoring_handoff is None) != (authoring_cgroup_root is None):
        raise CodexAgentTurnError(
            "authoring handoff and host-only cgroup root must be supplied together"
        )
    resolved_authoring_cgroup_root: Path | None = None
    if authoring_cgroup_root is not None:
        resolved_authoring_cgroup_root = Path(authoring_cgroup_root).expanduser()
        if not resolved_authoring_cgroup_root.is_absolute():
            raise CodexAgentTurnError("authoring cgroup root must be absolute")
    _reject_phase_field(output_schema)
    if add_dirs:
        raise CodexAgentTurnError(
            "site-ai Codex additional workspace roots are forbidden"
        )
    if profile is not None and profile.strip():
        raise CodexAgentTurnError(
            "site-ai Codex config profiles are forbidden; provider config is run-isolated"
        )
    if mcp_env and not anonymous_cli_runtime:
        raise CodexAgentTurnError(
            "site-AI authoring MCP requires the anonymous CLI runtime"
        )
    raw_isolated_home = (
        os.fspath(codex_home)
        if codex_home is not None
        else os.environ.get(SITE_AI_CODEX_HOME_ENV, "").strip()
    )
    if not raw_isolated_home:
        raise CodexAgentTurnError("site-ai isolated Codex home is required")
    isolated_home = Path(raw_isolated_home).expanduser()
    if not isolated_home.is_absolute():
        raise CodexAgentTurnError("site-ai isolated Codex home path must be absolute")
    workspace = Path(cwd).expanduser().resolve(strict=True)
    runtime_root: Path | None = None
    runtime_sha256: str | None = None
    if mcp_runtime_root is not None:
        runtime_root = Path(mcp_runtime_root).expanduser()
        if not runtime_root.is_absolute() or runtime_root.is_symlink():
            raise CodexAgentTurnError(
                "site-AI MCP runtime source root must be an absolute plain directory"
            )
        runtime_sha256 = str(mcp_runtime_sha256 or "").strip()
        if re.fullmatch(r"[0-9a-f]{64}", runtime_sha256) is None:
            raise CodexAgentTurnError(
                "site-AI MCP runtime source digest is invalid"
            )
        try:
            runtime_root = validated_site_ai_mcp_runtime_root(
                runtime_root,
                runtime_source_sha256=runtime_sha256,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise CodexAgentTurnError(
                "site-AI MCP runtime source snapshot is unavailable or invalid"
            ) from exc
        if _paths_overlap(workspace, runtime_root):
            raise CodexAgentTurnError(
                "site-AI MCP runtime source snapshot must be outside the agent workspace"
            )
    elif mcp_runtime_sha256 is not None:
        raise CodexAgentTurnError(
            "site-AI MCP runtime digest requires its source snapshot"
        )
    if anonymous_cli_runtime and mcp_env and runtime_root is None:
        raise CodexAgentTurnError(
            "site-AI anonymous MCP runtime source snapshot is required"
        )
    resolved_isolated_home = isolated_home.resolve(strict=False)
    if _paths_overlap(workspace, resolved_isolated_home):
        raise CodexAgentTurnError(
            "site-ai isolated Codex home must be outside the agent workspace"
        )
    anonymous_cli_literals = (
        _anonymous_cli_path_literals(workspace, resolved_isolated_home)
        if anonymous_cli_runtime
        else ()
    )
    home_audit = prepare_site_ai_codex_home(resolved_isolated_home)
    native_helper = _resolve_native_codex_helper()
    native_executable = "codex"
    if anonymous_cli_runtime:
        native_helper, native_root = _prepare_anonymous_codex_native_runtime(
            resolved_isolated_home,
            native_helper,
        )
        native_executable = str(native_helper)
        anonymous_cli_literals = (*anonymous_cli_literals, str(native_root))
    model_policy = _validated_model_policy(model, reasoning_effort)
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
    effective_timeout = _resolve_turn_timeout(timeout)
    stream_configuration = _validated_stream_budget()
    time_only_generation = (
        stream_configuration.get("enforcement_mode") == "telemetry_only"
    )
    stream_watchdog = _CodexStreamBudgetWatchdog(
        stream_configuration,
        codex_home=resolved_isolated_home,
    )
    if deadline_monotonic is not None:
        if isinstance(deadline_monotonic, bool):
            raise CodexAgentTurnError(
                "deadline_monotonic must be a finite monotonic timestamp"
            )
        try:
            shared_deadline = float(deadline_monotonic)
        except (TypeError, ValueError) as exc:
            raise CodexAgentTurnError(
                "deadline_monotonic must be a finite monotonic timestamp"
            ) from exc
        if not math.isfinite(shared_deadline):
            raise CodexAgentTurnError(
                "deadline_monotonic must be a finite monotonic timestamp"
            )
    else:
        shared_deadline = None
    effective_incomplete_resume_limit = _resolve_incomplete_resume_limit(
        incomplete_resume_limit
    ) if allow_incomplete_resume else 0
    if time_only_generation and allow_incomplete_resume:
        effective_incomplete_resume_limit = None
    effective_protocol_recovery_limit = (
        None if time_only_generation else SITE_AI_CODEX_PROTOCOL_RECOVERY_LIMIT
    )
    effective_invalid_envelope_recovery_limit = (
        None
        if time_only_generation
        else SITE_AI_CODEX_INVALID_ENVELOPE_RECOVERY_LIMIT
    )
    effective_mcp_startup_retry_limit = (
        None if time_only_generation else SITE_AI_CODEX_MCP_STARTUP_RETRY_LIMIT
    )
    model_audit.update(
        {
            "generation_budget_profile": stream_configuration.get(
                "generation_budget_profile"
            ),
            "stream_enforcement_mode": stream_configuration.get(
                "enforcement_mode"
            ),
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
        config_overrides if config_overrides is not None else codex_config_overrides()
    )
    validate_site_ai_codex_config_overrides(overrides)
    rtk_path = (
        None if anonymous_cli_runtime else _resolve_site_ai_codex_rtk_path()
    )
    permission_flags, permission_audit = _site_ai_codex_permission_flags(
        sandbox=sandbox,
        native_helper=native_helper,
        rtk_path=rtk_path,
        discover_rtk=False,
    )
    capability_profile = (
        "bounded_repair" if validation_revision else "fresh_authoring"
    )
    capability = _site_ai_codex_capability_descriptor(capability_profile)
    web_search_mode = _site_ai_codex_web_search_mode(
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
            "native_tool_guard_profile": SITE_AI_CODEX_TOOL_GUARD_PROFILE,
            "native_tool_guard_mode": capability["guard_mode"],
            "native_tool_guard_allowed_local_tools": list(
                capability["local_tools"]
            ),
            "native_tool_guard_mcp_tools": list(capability["mcp_tools"]),
            "native_tool_guard_allowed_prefixes": list(
                capability["tool_prefixes"]
            ),
            "native_tool_guard_hook_sources_isolated": True,
            "native_tool_guard_trust_bypass_scoped": True,
        }
    )
    model_audit.update(home_audit)
    effective_mcp_env = (
        sqlalchemy_cext_disabled_env(_authoring_mcp_env(mcp_env))
        if mcp_env
        else None
    )
    if effective_mcp_env is not None:
        # Every MCP entry point, including direct diagnostics, must resolve
        # this checkout from an anonymous CLI cwd. Never trust a relative
        # inherited PYTHONPATH such as ``src:.`` for the broker process.
        effective_mcp_env["PYTHONPATH"] = site_ai_mcp_pythonpath(
            scripts_root=effective_mcp_env.get("WEBARCHIVER_SCRIPTS_ROOT"),
            runtime_source_root=runtime_root,
        )
    # Codex discovers user skills from ``~/.agents/skills`` independently of
    # CODEX_HOME. Every Site-AI turn therefore receives a run-scoped HOME as
    # well as CODEX_HOME. The shared builder starts from an explicit allowlist;
    # shell exclusions below are defense in depth rather than the secret
    # boundary.
    run_env = build_site_ai_codex_subprocess_env(
        codex_home=resolved_isolated_home,
        home=resolved_isolated_home.parent,
        mcp_env=effective_mcp_env,
    )
    isolated_credential_environment = {
        f"CODEX_ISOLATED_CREDENTIAL_{index}": value
        for index, value in enumerate(
            _isolated_codex_credential_values(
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
        {"WEBARCHIVER_SOURCE_USER_AGENTS_PATH": str(Path.home() / ".agents")},
        (
            {"WEBARCHIVER_SITE_AI_AUTHORING_CGROUP_ROOT": str(resolved_authoring_cgroup_root)}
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
        raise CodexAgentTurnError(
            str(failure),
            metrics={
                "profile": "webarchiver-codex-turn-v3",
                **model_audit,
                "model_invoked": False,
                "model_visible_leakage_audit": prompt_visibility_audit,
            },
        ) from failure
    zero_usage_baseline = {key: 0 for key in _CODEX_USAGE_COMPONENTS}
    resume_usage_baseline = (
        codex_session_token_usage(
            resume_session,
            codex_home=run_env.get("CODEX_HOME"),
        )
        if resume_session
        else zero_usage_baseline
    )
    attempts: list[dict[str, object]] = []
    session_id = resume_session
    continuation_stop_reason = (
        "pending" if allow_incomplete_resume else "not_enabled"
    )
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
            else "adapter_total"
            if effective_timeout is not None
            else "unlimited"
        )
        metrics["deadline_exhausted"] = bool(
            adapter_deadline is not None
            and time.monotonic() >= adapter_deadline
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
                _cumulative_usage_delta(cumulative, baseline)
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
        recovered_usage = codex_session_token_usage(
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
                    out_path.read_text(encoding="utf-8")
                    if out_path.exists()
                    else ""
                )
            except (OSError, UnicodeError):
                integrity_final = ""
            integrity_metrics = _codex_turn_metrics(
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
            raise CodexAgentTurnError(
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
        session_store_before = _codex_session_store_snapshot(
            run_env.get("CODEX_HOME")
        )

        def attach_session_store_evidence(
            attempt_metrics: dict[str, object],
        ) -> None:
            session_store_after = _codex_session_store_snapshot(
                run_env.get("CODEX_HOME")
            )
            scan_complete = (
                session_store_before is not None
                and session_store_after is not None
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
                run_kwargs["authoring_cgroup_root"] = (
                    resolved_authoring_cgroup_root
                )
            stream_watchdog.mark_observer_attached()
            run_kwargs["stdout_line_observer"] = stream_watchdog.observe
            proc = run_process_tree(attempt_argv, **run_kwargs)
            # Catch a final token_count appended after the last stdout item but
            # before the CLI process exits.
            stream_watchdog.refresh()
        except _CodexStreamProgressTimeout as exc:
            partial_stdout = _subprocess_text(getattr(exc, "output", ""))
            partial_stderr = _subprocess_text(getattr(exc, "stderr", ""))
            observed_session_id = _session_id_from_events(partial_stdout)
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
                **_stderr_telemetry(partial_stderr),
                **parse_codex_jsonl_telemetry(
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
            stall_metrics = _codex_turn_metrics(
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
                raise CodexAgentTurnError(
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
            raise CodexAgentTurnError(
                f"codex agent turn provider stalled {stage_text}",
                metrics=stall_metrics,
                timed_out=True,
                inconclusive=True,
            ) from exc
        except _CodexStreamBudgetExceeded as exc:
            partial_stdout = _subprocess_text(getattr(exc, "output", ""))
            partial_stderr = _subprocess_text(getattr(exc, "stderr", ""))
            observed_session_id = _session_id_from_events(partial_stdout)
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
                **_stderr_telemetry(partial_stderr),
                **parse_codex_jsonl_telemetry(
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
            budget_metrics = _codex_turn_metrics(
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
                raise CodexAgentTurnError(
                    str(failure),
                    metrics=budget_metrics,
                ) from failure
            assert_runtime_binding("after_spawn")
            raise CodexAgentTurnError(
                "codex agent turn stream budget exhausted",
                metrics=budget_metrics,
                budget_exhausted=True,
                inconclusive=True,
            ) from exc
        except subprocess.TimeoutExpired as exc:
            partial_stdout = _subprocess_text(
                exc.stdout if exc.stdout is not None else exc.output
            )
            observed_session_id = _session_id_from_events(partial_stdout)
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
            timeout_attempt = _timeout_attempt_metrics(kind, exc, started, cwd=cwd)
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
            timeout_metrics = _codex_turn_metrics(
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
                raise CodexAgentTurnError(
                    str(failure),
                    metrics=timeout_metrics,
                    timed_out=True,
                ) from failure
            assert_runtime_binding("after_spawn")
            timeout_suffix = (
                f" after {attempt_timeout:g}s"
                if attempt_timeout is not None
                else ""
            )
            raise CodexAgentTurnError(
                f"codex agent turn timed out{timeout_suffix}",
                metrics=timeout_metrics,
                timed_out=True,
            ) from exc
        except Exception:
            assert_runtime_binding("after_spawn")
            raise
        stream_watchdog.checkpoint()
        attempt_metrics = _attempt_metrics(kind, proc, started, cwd=cwd)
        attempt_metrics["timeout_seconds"] = attempt_timeout
        attempt_metrics["stream_budget"] = stream_watchdog.snapshot()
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
        attempt_metrics["model_visible_leakage_audit"] = (
            merge_model_visibility_audits(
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
        )
        attach_session_store_evidence(attempt_metrics)
        attempts.append(attempt_metrics)
        attempt_leakage = attempt_metrics["model_visible_leakage_audit"]
        if (
            attempt_leakage["passed"] is not True
            and int(
                attempt_metrics.get("filesystem_boundary_violation_count") or 0
            )
            == 0
        ):
            failure = ModelVisibleLeakageError(
                "rollout_jsonl",
                attempt_leakage,
            )
            raise CodexAgentTurnError(
                str(failure),
                metrics={
                    "profile": "webarchiver-codex-turn-v3",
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
            "--cd", str(cwd),
            "--output-schema", str(schema_path),
            "--output-last-message", str(out_path),
            "--json",
            "--enable", "unified_exec",
            "--disable", "shell_snapshot",
        ]
        argv += _site_ai_codex_tool_guard_flags(
            validation_revision=validation_revision
        )
        for enabled_feature in SITE_AI_CODEX_ENABLED_FEATURES:
            argv += ["--enable", enabled_feature]
        for disabled_feature in SITE_AI_CODEX_DISABLED_FEATURES:
            argv += ["--disable", disabled_feature]
        argv += _site_ai_codex_app_policy_flags()
        argv += _site_ai_codex_skill_isolation_flags()
        # The CLI workspace is intentionally empty and not a Git repository;
        # the draft remains available only through the MCP boundary.
        argv.append("--skip-git-repo-check")
        append_codex_config_flags(argv, overrides)
        argv += ["-c", 'approval_policy="never"']
        argv += [
            "-c",
            'web_search="'
            + _site_ai_codex_web_search_mode(
                validation_revision=validation_revision
            )
            + '"',
        ]
        argv += permission_flags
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
            f'model_reasoning_effort="{effective_reasoning_effort}"',
        ]
        # The run-scoped CODEX_HOME contains no user MCP definitions.  Keep an
        # empty-table override as defense in depth, register the one broker, and
        # verify the resulting effective surface before any model request.
        argv += ["-c", "mcp_servers={}"]
        argv += codex_mcp_config_flags(
            SITE_AI_CODEX_MCP_SERVER,
            command=sys.executable,
            args=["-B", "-m", "webarchiver.site_ai.mcp_server"],
            env_vars=tuple(effective_mcp_env or {}),
            default_tools_approval_mode="approve",
            required=True,
        )
        argv += ["-c", f"mcp_servers.{SITE_AI_CODEX_MCP_SERVER}.enabled=true"]
        _assert_effective_site_ai_mcp_surface(
            native_helper=native_helper,
            exec_argv=argv,
            run_env=run_env,
            expected_command=sys.executable,
            expected_args=["-B", "-m", "webarchiver.site_ai.mcp_server"],
            expected_env_names=sorted(effective_mcp_env or {}),
        )
        if resume_session:
            argv += ["resume", resume_session, "-"]
        else:
            argv += ["-"]
        proc = run_attempt("resume" if resume_session else "fresh", argv)
        mcp_startup_retry_count = 0
        while (
            (
                effective_mcp_startup_retry_limit is None
                or mcp_startup_retry_count < effective_mcp_startup_retry_limit
            )
            and _retryable_required_mcp_startup_failure(
                attempts[-1],
                session_id=session_id,
                final=(
                    out_path.read_text(encoding="utf-8")
                    if out_path.exists()
                    else ""
                ),
            )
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
                    and (
                        effective_protocol_recovery_limit is None
                        or protocol_recovery_count
                        < effective_protocol_recovery_limit
                    )
                )
                if (
                    simulated_tool_text
                    and effective_protocol_recovery_limit is not None
                    and protocol_recovery_count
                    >= effective_protocol_recovery_limit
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
                    and (
                        effective_invalid_envelope_recovery_limit is None
                        or invalid_envelope_recovery_count
                        < effective_invalid_envelope_recovery_limit
                    )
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
    turn_metrics = _codex_turn_metrics(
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
        _PROVIDER_CONTINUE_ACTION
        in _schema_action_values(provider_output_schema)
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
        stderr = _stderr_telemetry(proc.stderr)
        categories = ",".join(sorted(stderr["stderr_category_counts"])) or "uncategorized"
        raise CodexAgentTurnError(
            "codex agent turn failed "
            f"(rc={proc.returncode}; stderr_categories={categories})",
            metrics=turn_metrics,
        )
    if not final.strip():
        stderr = _stderr_telemetry(proc.stderr)
        categories = ",".join(sorted(stderr["stderr_category_counts"])) or "uncategorized"
        raise CodexAgentTurnError(
            "codex agent turn produced no envelope "
            f"(rc={proc.returncode}; stderr_categories={categories})",
            metrics=turn_metrics,
        )
    try:
        envelope = parse_control_envelope_json(final)
    except Exception as exc:
        raise CodexAgentTurnError(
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
        turn_metrics["model_visible_rollout_audit"] = (
            merge_model_visibility_audits(
                turn_metrics.get("model_visible_rollout_audit", {}),
                terminal_rollout_audit,
            )
        )
        turn_metrics["model_visible_leakage_audit"] = (
            merge_model_visibility_audits(
                turn_metrics.get("model_visible_leakage_audit", {}),
                terminal_rollout_audit,
            )
        )
        failure = ModelVisibleLeakageError(
            "rollout_jsonl",
            terminal_rollout_audit,
        )
        raise CodexAgentTurnError(
            str(failure),
            metrics=turn_metrics,
        ) from failure
    return AgentTurnResult(
        envelope=envelope,
        session_id=session_id,
        metrics=turn_metrics,
    )


def _paths_overlap(first: Path, second: Path) -> bool:
    try:
        first.relative_to(second)
        return True
    except ValueError:
        pass
    try:
        second.relative_to(first)
        return True
    except ValueError:
        return False


def _assert_effective_site_ai_mcp_surface(
    *,
    native_helper: Path,
    exec_argv: list[str],
    run_env: dict[str, str],
    expected_command: str,
    expected_args: list[str],
    expected_env_names: list[str],
    runner=subprocess.run,
) -> None:
    """Fail before model launch unless effective MCP config is exactly ours."""
    config_values = [
        exec_argv[index + 1]
        for index, item in enumerate(exec_argv[:-1])
        if item == "-c"
    ]
    probe_argv = [str(native_helper)]
    for value in config_values:
        probe_argv += ["-c", value]
    list_argv = [*probe_argv, "mcp", "list", "--json"]
    get_argv = [
        *probe_argv,
        "mcp",
        "get",
        SITE_AI_CODEX_MCP_SERVER,
        "--json",
    ]
    try:
        list_proc = runner(
            list_argv,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=run_env,
        )
        get_proc = runner(
            get_argv,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=run_env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise CodexAgentTurnError("site-ai effective MCP isolation probe failed") from exc
    try:
        payload = json.loads(str(list_proc.stdout or ""))
        effective = json.loads(str(get_proc.stdout or ""))
    except (TypeError, json.JSONDecodeError) as exc:
        raise CodexAgentTurnError("site-ai effective MCP isolation probe failed") from exc
    names = (
        [item.get("name") for item in payload if isinstance(item, dict)]
        if isinstance(payload, list)
        else None
    )
    expected_transport = {
        "type": "stdio",
        "command": expected_command,
        "args": expected_args,
        "env": None,
        "env_vars": expected_env_names,
        "cwd": None,
    }
    expected_entry = {
        "name": SITE_AI_CODEX_MCP_SERVER,
        "enabled": True,
        "disabled_reason": None,
        "transport": expected_transport,
        "enabled_tools": None,
        "disabled_tools": None,
        "startup_timeout_sec": None,
        "tool_timeout_sec": None,
    }
    if (
        list_proc.returncode != 0
        or get_proc.returncode != 0
        or names != [SITE_AI_CODEX_MCP_SERVER]
        or effective != expected_entry
    ):
        raise CodexAgentTurnError("site-ai effective MCP surface is not isolated")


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
        raise CodexAgentTurnError(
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
    mcp_runtime_sha256: str | None,
    sandbox: str,
    capability_profile: str,
) -> str:
    capability = _site_ai_codex_capability_descriptor(capability_profile)
    payload = {
        "strict_config": True,
        "approval_policy": "never",
        "mcp_default_tools_approval_mode": "approve",
        "unified_exec": SITE_AI_CODEX_UNIFIED_EXEC,
        "shell_snapshot": SITE_AI_CODEX_SHELL_SNAPSHOT,
        "native_tool_guard": SITE_AI_CODEX_TOOL_GUARD_PROFILE,
        "native_tool_guard_mode": capability["guard_mode"],
        "native_tool_guard_local_tools": capability["local_tools"],
        "native_tool_guard_mcp_tools": capability["mcp_tools"],
        "native_tool_guard_tool_prefixes": capability["tool_prefixes"],
        "capability_profile": capability_profile,
        "web_search_mode": _site_ai_codex_web_search_mode(
            validation_revision=capability_profile == "bounded_repair"
        ),
        "apps_enabled": False,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "profile": profile,
        "override_keys": sorted(item.split("=", 1)[0].strip() for item in overrides),
        "mcp_env_names": sorted(mcp_env or {}),
        "mcp_runtime_source_sha256": mcp_runtime_sha256,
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
    effective_reasoning_effort: str,
    effective_profile: str | None,
    overrides: list[str],
    effective_mcp_env: dict[str, str] | None,
    sandbox: str,
    effective_timeout: float | None,
    same_session_continuation_limit: int | None,
    same_session_continuation_stop_reason: str,
    protocol_recovery_count: int,
    invalid_envelope_recovery_count: int,
    attempts: list[dict[str, object]],
) -> dict[str, object]:
    aggregate = _aggregate_attempts(attempts)
    prompt_visibility = model_audit.get("model_visible_prompt_audit")
    rollout_visibility = aggregate.get("model_visible_rollout_audit")
    model_visible_leakage_audit = merge_model_visibility_audits(
        prompt_visibility if isinstance(prompt_visibility, dict) else {},
        rollout_visibility if isinstance(rollout_visibility, dict) else {},
    )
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
            reasoning_effort=effective_reasoning_effort,
            profile=effective_profile,
            overrides=overrides,
            mcp_env=effective_mcp_env,
            mcp_runtime_sha256=(
                str(model_audit["mcp_runtime_source_sha256"])
                if model_audit.get("mcp_runtime_source_sha256") is not None
                else None
            ),
            sandbox=sandbox,
            capability_profile=str(
                model_audit.get("validation_revision_capability_profile") or ""
            ),
        ),
        "strict_config_enabled": True,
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
        "model_visible_leakage_audit": model_visible_leakage_audit,
        **aggregate,
        "mcp_startup_retry_limit": model_audit.get(
            "mcp_startup_retry_limit"
        ),
        "attempts": attempts,
    }


def validate_site_ai_codex_config_overrides(overrides: list[str]) -> None:
    """Reject run overrides; model and effort use dedicated arguments."""

    conflicts = sorted(
        {item.split("=", 1)[0].strip() or "<empty>" for item in overrides}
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
    stdout = _subprocess_text(proc.stdout)
    stderr = str(proc.stderr or "")
    return {
        "kind": kind,
        "returncode": int(proc.returncode),
        "elapsed_seconds": time.perf_counter() - started,
        "stdout_present": bool(stdout),
        "stdout_bytes": len(stdout.encode("utf-8")),
        **_stderr_telemetry(stderr),
        **parse_codex_jsonl_telemetry(stdout, reference_root=cwd),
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


def _codex_session_store_snapshot(
    codex_home: object,
) -> tuple[tuple[object, ...], ...] | None:
    """Capture value-free rollout file identities without reading their content."""

    raw_home = str(codex_home or "").strip()
    if not raw_home:
        return None
    home = Path(raw_home).expanduser()
    if not home.is_absolute() or home.is_symlink():
        return None
    sessions = home / "sessions"

    def directory_record(
        relative: str,
        identity: os.stat_result,
    ) -> tuple[object, ...]:
        return (
            hashlib.sha256(os.fsencode(relative)).hexdigest(),
            identity.st_dev,
            identity.st_ino,
            identity.st_mode,
            identity.st_mtime_ns,
            identity.st_ctime_ns,
        )

    records: list[tuple[object, ...]] = []
    try:
        root_stat = sessions.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        return None
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        return None

    records.append(directory_record("sessions", root_stat))
    pending: list[tuple[Path, tuple[str, ...]]] = [(sessions, ())]
    entry_count = 0
    try:
        while pending:
            directory, prefix = pending.pop()
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda item: item.name)
            for entry in entries:
                entry_count += 1
                if entry_count > 20_000:
                    return None
                identity = entry.stat(follow_symlinks=False)
                parts = (*prefix, entry.name)
                if stat.S_ISLNK(identity.st_mode):
                    return None
                if stat.S_ISDIR(identity.st_mode):
                    records.append(
                        directory_record("sessions/" + "/".join(parts), identity)
                    )
                    pending.append((Path(entry.path), parts))
                    continue
                if not stat.S_ISREG(identity.st_mode):
                    return None
                relative_digest = hashlib.sha256(
                    os.fsencode("/".join(parts))
                ).hexdigest()
                records.append(
                    (
                        relative_digest,
                        identity.st_dev,
                        identity.st_ino,
                        identity.st_mode,
                        identity.st_size,
                        identity.st_mtime_ns,
                        identity.st_ctime_ns,
                    )
                )
    except (OSError, ValueError):
        return None
    return tuple(sorted(records))


_CODEX_USAGE_COMPONENTS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def _cumulative_usage_delta(
    latest: Mapping[str, object],
    baseline: Mapping[str, object],
) -> dict[str, int] | None:
    delta: dict[str, int] = {}
    for key in _CODEX_USAGE_COMPONENTS:
        latest_value = latest.get(key, 0)
        baseline_value = baseline.get(key, 0)
        if (
            isinstance(latest_value, bool)
            or not isinstance(latest_value, int)
            or latest_value < 0
            or isinstance(baseline_value, bool)
            or not isinstance(baseline_value, int)
            or baseline_value < 0
            or latest_value < baseline_value
        ):
            return None
        delta[key] = latest_value - baseline_value
    delta["total_tokens"] = delta["input_tokens"] + delta["output_tokens"]
    return delta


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
        "stderr_diagnostic_codes": _stderr_diagnostic_codes(lowered),
    }


def _retryable_required_mcp_startup_failure(
    attempt: Mapping[str, object],
    *,
    session_id: str | None,
    final: str,
) -> bool:
    """Recognize only a value-free, pre-model required-MCP startup failure."""

    if session_id or str(final or "").strip():
        return False
    stdout_bytes = attempt.get("stdout_bytes")
    if (
        attempt.get("stdout_present") is not False
        or isinstance(stdout_bytes, bool)
        or not isinstance(stdout_bytes, int)
        or stdout_bytes != 0
    ):
        return False
    if (
        attempt.get("codex_session_store_scan_complete") is not True
        or attempt.get("codex_session_store_changed") is not False
    ):
        return False
    if attempt.get("returncode") in (None, 0) or attempt.get("timed_out") is True:
        return False
    if any(
        int(attempt.get(name) or 0) != 0
        for name in (
            "event_count",
            "tool_call_count",
            "completed_item_count",
            "filesystem_boundary_violation_count",
        )
    ):
        return False
    usage = attempt.get("usage")
    if isinstance(usage, Mapping) and any(
        isinstance(value, int) and not isinstance(value, bool) and value != 0
        for value in usage.values()
    ):
        return False
    raw_categories = attempt.get("stderr_category_counts")
    if (
        not isinstance(raw_categories, Mapping)
        or "mcp" not in raw_categories
        or not set(raw_categories).issubset({"mcp", "session"})
    ):
        return False
    if any(value != 1 for value in raw_categories.values()):
        return False
    raw_codes = attempt.get("stderr_diagnostic_codes")
    if not isinstance(raw_codes, list):
        return False
    codes = {str(code) for code in raw_codes if isinstance(code, str)}
    return bool(
        "required_mcp_unavailable" in codes
        and codes <= {"required_mcp_unavailable", "mcp_startup_failure"}
    )


def _stderr_diagnostic_codes(lowered_stderr: str) -> list[str]:
    """Classify startup failures without retaining provider stderr values."""

    signatures = (
        ("mcp_startup_failure", ("mcp", "failed to start")),
        ("required_mcp_unavailable", ("required mcp", "failed")),
        ("mcp_transport_closed", ("mcp", "transport closed")),
        ("permission_denied", ("permission denied",)),
        ("operation_not_permitted", ("operation not permitted",)),
        ("connection_refused", ("connection refused",)),
        ("endpoint_not_found", ("no such file or directory",)),
    )
    codes = [
        code
        for code, markers in signatures
        if all(marker in lowered_stderr for marker in markers)
    ]
    if (
        "no module named" in lowered_stderr
        or "cannot import name" in lowered_stderr
    ):
        codes.append("python_import_failure")
    return codes


def _aggregate_attempts(attempts: list[dict[str, object]]) -> dict[str, object]:
    usage: Counter[str] = Counter()
    event_types: Counter[str] = Counter()
    completed_item_types: Counter[str] = Counter()
    completed_error_categories: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    tool_errors: Counter[str] = Counter()
    command_shapes: Counter[str] = Counter()
    command_error_kinds: Counter[str] = Counter()
    failure_event_kinds: Counter[str] = Counter()
    stderr_categories: Counter[str] = Counter()
    stderr_diagnostic_codes: Counter[str] = Counter()
    stderr_present_count = 0
    stderr_line_count = 0
    boundary_reasons: Counter[str] = Counter()
    session_identity_mismatch_count = 0
    codex_session_store_change_count = 0
    codex_session_store_scan_failure_count = 0
    simulated_tool_call_message_count = 0
    event_count = 0
    tool_call_count = 0
    boundary_violation_count = 0
    elapsed = 0.0
    incremental_usage_by_session: dict[int, Counter[str]] = {}
    cumulative_usage_by_session: dict[int, dict[str, int]] = {}
    visibility_audits: list[dict[str, object]] = []
    usage_accounting_complete = True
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
        codex_session_store_change_count += int(
            attempt.get("codex_session_store_changed") is True
        )
        codex_session_store_scan_failure_count += int(
            attempt.get("codex_session_store_scan_complete") is not True
        )
        simulated_tool_call_message_count += int(
            attempt.get("simulated_tool_call_message_count") or 0
        )
        raw_visibility = attempt.get("model_visible_leakage_audit")
        if isinstance(raw_visibility, dict):
            visibility_audits.append(raw_visibility)
        if attempt.get("usage_accounting_complete") is False:
            usage_accounting_complete = False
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
        raw_diagnostic_codes = attempt.get("stderr_diagnostic_codes")
        if isinstance(raw_diagnostic_codes, list):
            for code in raw_diagnostic_codes:
                if isinstance(code, str) and code:
                    stderr_diagnostic_codes[code] += 1
        for field, counter in (
            ("event_type_counts", event_types),
            ("completed_item_type_counts", completed_item_types),
            ("completed_error_category_counts", completed_error_categories),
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
        "mcp_startup_retry_limit": SITE_AI_CODEX_MCP_STARTUP_RETRY_LIMIT,
        "mcp_startup_retry_count": sum(
            item.get("kind") == "mcp_startup_retry" for item in attempts
        ),
        "resume_attempted": any(
            item.get("kind") in {"resume", "incomplete_resume"}
            for item in attempts
        ),
        "same_session_continuation_count": sum(
            item.get("kind") == "incomplete_resume" for item in attempts
        ),
        "elapsed_seconds": elapsed,
        "event_count": event_count,
        "event_type_counts": dict(sorted(event_types.items())),
        "completed_item_count": sum(completed_item_types.values()),
        "completed_item_type_counts": dict(sorted(completed_item_types.items())),
        "completed_error_category_counts": dict(
            sorted(completed_error_categories.items())
        ),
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
        "stderr_diagnostic_code_counts": dict(
            sorted(stderr_diagnostic_codes.items())
        ),
        "filesystem_boundary_violation_count": boundary_violation_count,
        "filesystem_boundary_violation_reasons": dict(
            sorted(boundary_reasons.items())
        ),
        "session_identity_mismatch_count": session_identity_mismatch_count,
        "codex_session_store_change_count": codex_session_store_change_count,
        "codex_session_store_scan_failure_count": (
            codex_session_store_scan_failure_count
        ),
        "simulated_tool_call_message_count": simulated_tool_call_message_count,
        "model_visible_rollout_audit": merge_model_visibility_audits(
            *visibility_audits
        ),
        "usage_accounting_complete": usage_accounting_complete,
        "usage": {
            **{key: int(usage[key]) for key in sorted(usage)},
            "uncached_input_tokens": max(0, input_tokens - cached_tokens),
            "total_tokens": input_tokens + int(usage["output_tokens"]),
        },
    }


def _aggregate_shows_model_invocation(aggregate: dict[str, object]) -> bool:
    if int(aggregate.get("codex_session_store_change_count") or 0) > 0:
        return True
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
