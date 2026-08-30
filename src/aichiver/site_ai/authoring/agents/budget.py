"""Generation budget profile shared by provider and session orchestration."""

from __future__ import annotations

import os
from collections.abc import Mapping


SITE_AI_GENERATION_BUDGET_PROFILE_ENV = (
    "AICHIVER_SITE_AI_GENERATION_BUDGET_PROFILE"
)
SITE_AI_GENERATION_BUDGET_PROFILE_BOUNDED = "bounded"
SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY = "time_only"
_BUDGET_PROFILES = frozenset(
    {
        SITE_AI_GENERATION_BUDGET_PROFILE_BOUNDED,
        SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY,
    }
)

DEFAULT_AUTHORING_TOOL_CALL_LIMIT = 160
MAX_AUTHORING_TOOL_CALLS = 256


def site_ai_generation_budget_profile(
    environment: Mapping[str, str] | None = None,
) -> str:
    source = os.environ if environment is None else environment
    profile = str(source.get(SITE_AI_GENERATION_BUDGET_PROFILE_ENV, "")).strip()
    profile = profile or SITE_AI_GENERATION_BUDGET_PROFILE_BOUNDED
    if profile not in _BUDGET_PROFILES:
        raise ValueError("unsupported site-AI generation budget profile")
    return profile


def site_ai_generation_time_only_enabled(
    environment: Mapping[str, str] | None = None,
) -> bool:
    return (
        site_ai_generation_budget_profile(environment)
        == SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY
    )


__all__ = [
    "DEFAULT_AUTHORING_TOOL_CALL_LIMIT",
    "MAX_AUTHORING_TOOL_CALLS",
    "SITE_AI_GENERATION_BUDGET_PROFILE_BOUNDED",
    "SITE_AI_GENERATION_BUDGET_PROFILE_ENV",
    "SITE_AI_GENERATION_BUDGET_PROFILE_TIME_ONLY",
    "site_ai_generation_budget_profile",
    "site_ai_generation_time_only_enabled",
]
