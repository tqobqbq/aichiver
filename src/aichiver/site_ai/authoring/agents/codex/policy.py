"""Model, effort, timeout, resume, and recovery policy for Codex turns."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping

import aichiver.site_ai.authoring.agents.codex.errors as errors
from aichiver.site_ai.authoring.process.runtime import CliRuntimeConfigError

CODEX_CONFIG_OVERRIDES_ENV = "AICHIVER_CODEX_CONFIG_OVERRIDES_JSON"

SITE_AI_CODEX_DEFAULT_MODEL = "gpt-5.6-luna"
SITE_AI_CODEX_MODEL = SITE_AI_CODEX_DEFAULT_MODEL
SITE_AI_CODEX_ALLOWED_MODELS = (
    SITE_AI_CODEX_DEFAULT_MODEL,
    "gpt-5.6-terra",
    "gpt-5.6-sol",
)
SITE_AI_CODEX_MODEL_ENV = "AICHIVER_SITE_AI_CODEX_MODEL"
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
SITE_AI_CODEX_REASONING_EFFORT_ENV = "AICHIVER_SITE_AI_CODEX_REASONING_EFFORT"
SITE_AI_CODEX_TIMEOUT_SECONDS: float | None = None
SITE_AI_CODEX_UNIFIED_EXEC = True
SITE_AI_CODEX_SHELL_SNAPSHOT = False
# A provider can finish a useful tool turn without writing the structured
# envelope. Autonomous builds continue while each turn makes successful tool
# progress; operators may still set an explicit watchdog through the env var.
SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT: int | None = None
SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV = (
    "AICHIVER_SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT"
)
SITE_AI_CODEX_PROTOCOL_RECOVERY_LIMIT = 1
SITE_AI_CODEX_INVALID_ENVELOPE_RECOVERY_LIMIT = 1
# A required MCP process can fail before Codex creates a thread or invokes the
# model.  Retry that transport-only startup once inside the same host-owned
# broker capability; never retry after any provider/session/tool evidence.
SITE_AI_CODEX_MCP_STARTUP_RETRY_LIMIT = 1


def codex_config_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def codex_config_overrides(raw: str | None = None) -> list[str]:
    text = (
        raw if raw is not None else os.environ.get(CODEX_CONFIG_OVERRIDES_ENV, "")
    ).strip()
    if not text:
        return []
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise CliRuntimeConfigError(
            f"{CODEX_CONFIG_OVERRIDES_ENV} must be valid JSON"
        ) from exc
    if isinstance(payload, Mapping):
        return [
            f"{key}={codex_config_value(value)}"
            for key, value in sorted(payload.items())
        ]
    if isinstance(payload, list):
        values: list[str] = []
        for item in payload:
            if not isinstance(item, str) or "=" not in item or not item.strip():
                raise CliRuntimeConfigError(
                    f"{CODEX_CONFIG_OVERRIDES_ENV} list items must be key=value strings"
                )
            values.append(item.strip())
        return values
    raise CliRuntimeConfigError(
        f"{CODEX_CONFIG_OVERRIDES_ENV} must be a JSON object or string list"
    )


def append_codex_config_flags(
    argv: list[str], overrides: list[str] | None = None
) -> list[str]:
    for item in overrides if overrides is not None else codex_config_overrides():
        argv += ["-c", item]
    return argv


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
        SITE_AI_CODEX_REASONING_EFFORTS_BY_MODEL[selected] if valid else ()
    )
    effort_valid = selected_effort in allowed_efforts
    allowed_fallbacks = (
        list(
            SITE_AI_CODEX_ALLOWED_MODELS[
                SITE_AI_CODEX_ALLOWED_MODELS.index(selected) + 1 :
            ]
        )
        if valid
        else []
    )
    allowed_effort_fallbacks = (
        list(allowed_efforts[allowed_efforts.index(selected_effort) + 1 :])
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


def _validated_model_policy(
    model: str | None,
    reasoning_effort: str | None = None,
) -> dict[str, object]:
    policy = site_ai_codex_model_policy(model, reasoning_effort)
    selected = str(policy["model"])
    if not policy["selection_valid"]:
        allowed = ", ".join(SITE_AI_CODEX_ALLOWED_MODELS)
        raise errors.CodexAgentTurnError(
            f"unsupported site-ai Codex model {selected!r}; allowed models: {allowed}"
        )
    selected_effort = str(policy["reasoning_effort"])
    if not policy["reasoning_effort_selection_valid"]:
        allowed_efforts = ", ".join(
            str(item) for item in policy["allowed_reasoning_efforts"]
        )
        raise errors.CodexAgentTurnError(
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
            raise errors.CodexAgentTurnError(
                f"{SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT_ENV} must be an integer"
            ) from exc
    else:
        if isinstance(value, bool) or not isinstance(value, int):
            raise errors.CodexAgentTurnError(
                "incomplete_resume_limit must be an integer"
            )
        limit = value
    if limit < 0:
        raise errors.CodexAgentTurnError("incomplete_resume_limit must be non-negative")
    return limit


def _resolve_turn_timeout(value: float | None) -> float | None:
    source: object = value
    source_name = "timeout"
    if source is None:
        raw = os.environ.get("AICHIVER_LLM_CLI_TIMEOUT_SECONDS", "").strip()
        if raw:
            source = raw
            source_name = "AICHIVER_LLM_CLI_TIMEOUT_SECONDS"
        else:
            source = SITE_AI_CODEX_TIMEOUT_SECONDS
    if source is None:
        return None
    if isinstance(source, bool):
        raise errors.CodexAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        )
    try:
        timeout = float(source)
    except (TypeError, ValueError) as exc:
        raise errors.CodexAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        ) from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise errors.CodexAgentTurnError(
            f"{source_name} must be a finite number greater than zero"
        )
    return timeout


def validate_site_ai_codex_config_overrides(overrides: list[str]) -> None:
    """Reject run overrides; model and effort use dedicated arguments."""

    conflicts = sorted(
        {item.split("=", 1)[0].strip() or "<empty>" for item in overrides}
    )
    if conflicts:
        raise errors.CodexAgentTurnError(
            "site-ai protected settings are fixed; remove config override(s): "
            + ", ".join(conflicts)
        )
