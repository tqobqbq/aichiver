from __future__ import annotations

from aichiver.site_ai.authoring.generation.guide import (
    canonical_generation_guide_topic,
    read_generation_guide,
)
from aichiver.site_ai.authoring.tools.catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    site_ai_tool_definitions,
)

SITE_AI_TOOL_NAMES = frozenset(str(item["name"]) for item in site_ai_tool_definitions())
BUILD_PHASE_TOOL_NAMES = (
    SITE_AI_TOOL_NAMES
    | frozenset(BUILD_DIRECT_TOOL_NAMES)
    | frozenset({BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME})
)
BUILD_PHASE_GUIDE_TOPICS = frozenset(
    {
        "index",
        "package",
        "lifecycle",
        "data",
        "content",
        "codec",
        "recurrence",
        "evidence",
        "knowledge",
        "validate",
        "finish",
    }
)


def _normalize_phase(phase: object) -> str:
    return "" if phase is None else str(phase).strip().lower()


def tool_available_in_phase(name: str, phase: object) -> bool:
    return _normalize_phase(phase) == "build" and name in BUILD_PHASE_TOOL_NAMES


def guide_topic_available_in_phase(topic: str, phase: object) -> bool:
    topic = canonical_generation_guide_topic(topic)
    return _normalize_phase(phase) == "build" and topic in BUILD_PHASE_GUIDE_TOPICS


def generation_guide_phase_error(
    topic: str,
    phase: object,
) -> dict[str, object] | None:
    """Return only a real phase denial; unknown topics remain discoverable errors."""

    result = read_generation_guide(topic)
    if result.get("status") == "error":
        return result
    if guide_topic_available_in_phase(topic, phase):
        return None
    return phase_blocked_error(
        phase,
        "read_generation_guide",
        topic=canonical_generation_guide_topic(topic),
    )


def phase_blocked_error(
    phase: object,
    tool: str,
    *,
    topic: str | None = None,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "status": "error",
        "error": "phase_blocked",
        "phase": _normalize_phase(phase),
        "tool": tool,
    }
    if topic is not None:
        payload["topic"] = topic
    return payload


__all__ = [
    "BUILD_PHASE_GUIDE_TOPICS",
    "BUILD_PHASE_TOOL_NAMES",
    "SITE_AI_TOOL_NAMES",
    "generation_guide_phase_error",
    "guide_topic_available_in_phase",
    "phase_blocked_error",
    "tool_available_in_phase",
]
