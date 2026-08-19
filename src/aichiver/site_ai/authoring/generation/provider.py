"""CLI provider selection and generation timeout policy."""

from __future__ import annotations

import math
import os
from functools import partial

from aichiver.site_ai.authoring.agents.claude import claude_agent_turn
from aichiver.site_ai.authoring.agents.codex.policy import site_ai_codex_model_policy
from aichiver.site_ai.authoring.agents.codex.turn import codex_agent_turn
from aichiver.site_ai.authoring.agents.supervisor import AgentTurn

from .errors import AgentGenerationError


AUTONOMOUS_SESSION_TIMEOUT_ENV = (
    "AICHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS"
)


def resolve_cli_provider_name(provider: str | None = None) -> str:
    chosen = (
        provider
        if provider is not None
        else os.environ.get("AICHIVER_LLM_CLI_PROVIDER", "")
    )
    return str(chosen).strip().lower() or "codex"


def resolve_agent_turn(provider: str | None = None) -> AgentTurn:
    chosen = resolve_cli_provider_name(provider)
    if chosen == "codex":
        return codex_agent_turn
    if chosen == "claude":
        return claude_agent_turn
    raise AgentGenerationError(f"unsupported AICHIVER_LLM_CLI_PROVIDER: {chosen!r}")


def resolve_agent_turn_for_run(
    provider: str,
    model_identity: tuple[str, str] | None = None,
) -> AgentTurn:
    turn = resolve_agent_turn(provider)
    if provider != "codex":
        return turn
    model, effort = (
        codex_model_identity() if model_identity is None else model_identity
    )
    return partial(turn, model=model, reasoning_effort=effort)


def codex_model_identity() -> tuple[str, str]:
    policy = site_ai_codex_model_policy()
    model = str(policy["model"])
    effort = str(policy["reasoning_effort"])
    if not policy["selection_valid"]:
        raise AgentGenerationError(f"unsupported site-ai Codex model: {model!r}")
    if not policy["reasoning_effort_selection_valid"]:
        raise AgentGenerationError(
            f"unsupported site-ai Codex reasoning effort: {effort!r}"
        )
    return model, effort


def autonomous_session_timeout_seconds() -> float | None:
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


__all__ = [
    "AUTONOMOUS_SESSION_TIMEOUT_ENV",
    "autonomous_session_timeout_seconds",
    "codex_model_identity",
    "resolve_agent_turn",
    "resolve_agent_turn_for_run",
    "resolve_cli_provider_name",
]
