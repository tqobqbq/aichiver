"""Prompt routing and bounded target context for generation."""

from __future__ import annotations

from collections.abc import Mapping

from aichiver.db.models import ApexDomain
from aichiver.site_ai.authoring.generation.prompts import (
    AUTONOMOUS_BUILD_PROMPT,
    CLAUDE_AUTONOMOUS_BUILD_PROMPT,
    CLAUDE_VALIDATION_REVISION_PROMPT,
    TARGET_CONTEXT_KEYS,
    VALIDATION_REVISION_PROMPT,
    build_autonomous_prompt,
)
from aichiver.site_ai.authoring.tools.contracts import (
    site_ai_generation_time_only_enabled,
)

from .constraints import PackageOperation
from .errors import AgentGenerationError


def autonomous_prompt_and_context(
    *,
    apex: ApexDomain,
    base_prompt: str,
    context: Mapping[str, object] | None,
    target_package_id: int,
    tool_call_limit: int,
    uncached_token_limit: int,
    wall_time_limit_seconds: float | None,
    operation: PackageOperation,
) -> tuple[str, dict[str, object]]:
    target_context = {
        key: value
        for key, value in dict(context or {}).items()
        if isinstance(key, str) and key in TARGET_CONTEXT_KEYS
    }
    target_context.update(
        {
            "target_package_id": target_package_id,
            "operation": operation,
        }
    )
    try:
        time_only = site_ai_generation_time_only_enabled()
    except ValueError as exc:
        raise AgentGenerationError(
            "unsupported site-AI generation budget profile"
        ) from exc
    if not time_only:
        target_context.update(
            {
                "tool_call_limit": tool_call_limit,
                "uncached_token_limit": uncached_token_limit,
            }
        )
    target_context.pop("wall_time_limit_seconds", None)
    if wall_time_limit_seconds is not None:
        target_context["wall_time_limit_seconds"] = wall_time_limit_seconds
    subject = str(target_context.pop("subject_term", "") or "").strip()
    prompt = build_autonomous_prompt(
        apex_hostname=str(apex.apex_hostname),
        apex_domain_id=int(apex.id),
        subject_term=subject or None,
        context=target_context,
        base_prompt=base_prompt,
    )
    return prompt, target_context


def effective_authoring_prompt(
    *,
    provider: str,
    build_prompt: str,
    context: Mapping[str, object] | None,
) -> str:
    """Select a compact dynamic-validation repair prompt only for defaults."""

    if build_prompt is not AUTONOMOUS_BUILD_PROMPT:
        return build_prompt
    validation_revision = bool(
        isinstance(context, Mapping) and "validation_summary" in context
    )
    if provider == "claude":
        return (
            CLAUDE_VALIDATION_REVISION_PROMPT
            if validation_revision
            else CLAUDE_AUTONOMOUS_BUILD_PROMPT
        )
    return (
        VALIDATION_REVISION_PROMPT if validation_revision else AUTONOMOUS_BUILD_PROMPT
    )


__all__ = [
    "autonomous_prompt_and_context",
    "effective_authoring_prompt",
]
