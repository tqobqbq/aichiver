from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.site_ai.generation_guide import read_generation_guide
from webarchiver.site_ai.tool_catalog import (
    AUTHOR_DIRECT_TOOL_NAMES,
    site_ai_tool_definitions,
)
from webarchiver.site_ai.tool_codec import (
    _apex_html_samples,
    _assert_codec,
    _induce_page_codec,
    _merge_page_codecs,
    _profile_codec_holes,
    _render_codec_preview,
    _scan_codec_relations,
    _validate_codec,
)
from webarchiver.site_ai.tool_live_fetch import fetch_live_url
from webarchiver.site_ai.tool_queries_apex import (
    _count_apex_evidence,
    _fetch_capture_summary,
    _query_apex_urls,
    _query_artifacts,
    _query_captures,
    _read_notes,
    _update_notes,
)
from webarchiver.site_ai.tool_queries_sql import (
    _fetch_artifact_content,
    _query_script_table,
    _query_system_table,
    _query_table,
)


SELECT_PHASE_TOOL_NAMES = frozenset({
    "read_generation_guide",
    "query_apex_urls",
    "count_apex_evidence",
    "query_captures",
    "query_artifacts",
    "query_system_table",
    "query_table",
    "query_script_table",
    "fetch_artifact_content",
    "fetch_capture_summary",
    "read_notes",
    "update_notes",
    "fetch_live_url",
})
SELECT_PHASE_GUIDE_TOPICS = frozenset({"mission", "evidence"})
AUTHOR_PHASE_GUIDE_TOPICS = frozenset()
REPAIR_PHASE_TOOL_NAMES = frozenset()
REPAIR_PHASE_GUIDE_TOPICS = frozenset()
_SITE_AI_TOOL_NAMES = frozenset(str(item["name"]) for item in site_ai_tool_definitions())
AUTHOR_PHASE_TOOL_NAMES = frozenset(AUTHOR_DIRECT_TOOL_NAMES)
SITE_AI_TOOL_PHASES = frozenset({"select", "write", "author", "repair"})


@dataclass(slots=True)
class SiteAiToolContext:
    db: Session
    apex_domain_id: int
    apex_hostname: str
    storage: Any | None = None
    archive_service: Any | None = None
    package_path: str | None = None
    script_table_names: tuple[str, ...] = ()
    review_events: list[dict[str, object]] = field(default_factory=list)
    phase: str | None = None


ToolExecutor = Callable[[str, dict[str, object]], dict[str, object]]


def write_capture_candidates(
    context: SiteAiToolContext | None,
    *,
    limit: int = 10,
) -> list[dict[str, object]]:
    """Return bounded, unique-URL captures proven decodable by induction's loader."""
    if context is None or limit < 1:
        return []
    samples = _apex_html_samples(context, min(30, max(limit * 3, limit)))
    candidates: list[dict[str, object]] = []
    seen_urls: set[str] = set()
    for sample in samples:
        capture_id = sample.get("capture_id")
        url = str(sample.get("url") or "")[:300]
        if (
            not isinstance(capture_id, int)
            or isinstance(capture_id, bool)
            or capture_id <= 0
            or not url
            or url in seen_urls
        ):
            continue
        seen_urls.add(url)
        candidates.append({"capture_id": capture_id, "url": url})
        if len(candidates) >= limit:
            break
    return candidates


def _normalize_phase(phase: object) -> str:
    return "" if phase is None else str(phase).strip().lower()


def require_site_ai_tool_phase(phase: object) -> str:
    normalized = _normalize_phase(phase)
    if normalized not in SITE_AI_TOOL_PHASES:
        raise ValueError("site-AI MCP phase must be 'select', 'write', 'author', or 'repair'")
    return normalized


def tool_available_in_phase(name: str, phase: object) -> bool:
    normalized = _normalize_phase(phase)
    if normalized == "write":
        return True
    if normalized == "author":
        return name in AUTHOR_PHASE_TOOL_NAMES
    if normalized == "select":
        return name in SELECT_PHASE_TOOL_NAMES
    return normalized == "repair" and name in REPAIR_PHASE_TOOL_NAMES


def guide_topic_available_in_phase(topic: str, phase: object) -> bool:
    normalized = _normalize_phase(phase)
    if normalized == "write":
        return True
    if normalized == "author":
        return topic in AUTHOR_PHASE_GUIDE_TOPICS
    if normalized == "select":
        return topic in SELECT_PHASE_GUIDE_TOPICS
    return normalized == "repair" and topic in REPAIR_PHASE_GUIDE_TOPICS


def phase_blocked_error(phase: object, tool: str, *, topic: str | None = None) -> dict[str, object]:
    payload: dict[str, object] = {
        "status": "error",
        "error": "phase_blocked",
        "phase": _normalize_phase(phase),
        "tool": tool,
    }
    if topic is not None:
        payload["topic"] = topic
    return payload


def build_site_ai_tool_executor(context: SiteAiToolContext | None) -> ToolExecutor | None:
    if context is None:
        return None
    phase = getattr(context, "phase", None)

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
        if name not in _SITE_AI_TOOL_NAMES:
            return {"status": "error", "error": "unknown_tool", "tool": name}
        if not tool_available_in_phase(name, phase):
            return phase_blocked_error(phase, name)
        if name == "read_generation_guide":
            topic = str(arguments.get("topic") or "")
            if not guide_topic_available_in_phase(topic, phase):
                return phase_blocked_error(phase, name, topic=topic)
        try:
            if name == "read_generation_guide":
                return read_generation_guide(str(arguments.get("topic") or ""))
            if name == "query_apex_urls":
                return _query_apex_urls(context, arguments)
            if name == "count_apex_evidence":
                return _count_apex_evidence(context)
            if name == "query_captures":
                return _query_captures(context, arguments)
            if name == "query_artifacts":
                return _query_artifacts(context, arguments)
            if name == "query_system_table":
                return _query_system_table(context, arguments)
            if name == "query_table":
                return _query_table(context, arguments)
            if name == "query_script_table":
                return _query_script_table(context, arguments)
            if name == "fetch_artifact_content":
                return _fetch_artifact_content(context, arguments)
            if name == "fetch_capture_summary":
                return _fetch_capture_summary(context, arguments)
            if name == "read_notes":
                return _read_notes(context)
            if name == "update_notes":
                return _update_notes(context, arguments)
            if name == "fetch_live_url":
                return fetch_live_url(context, arguments)
            if name == "induce_page_codec":
                return _induce_page_codec(context, arguments)
            if name == "assert_codec":
                return _assert_codec(context, arguments)
            if name == "validate_codec":
                return _validate_codec(context, arguments)
            if name == "render_codec_preview":
                return _render_codec_preview(arguments)
            if name == "merge_page_codecs":
                return _merge_page_codecs(arguments)
            if name == "profile_codec_holes":
                return _profile_codec_holes(context, arguments)
            if name == "scan_codec_relations":
                return _scan_codec_relations(context, arguments)
            return {"status": "error", "error": "unknown_tool", "tool": name}
        except Exception as exc:
            return {"status": "error", "error": type(exc).__name__, "message": str(exc)[:300]}

    return execute


__all__ = [
    "AUTHOR_PHASE_GUIDE_TOPICS",
    "AUTHOR_PHASE_TOOL_NAMES",
    "REPAIR_PHASE_GUIDE_TOPICS",
    "REPAIR_PHASE_TOOL_NAMES",
    "SELECT_PHASE_GUIDE_TOPICS",
    "SELECT_PHASE_TOOL_NAMES",
    "SITE_AI_TOOL_PHASES",
    "SiteAiToolContext",
    "ToolExecutor",
    "build_site_ai_tool_executor",
    "guide_topic_available_in_phase",
    "phase_blocked_error",
    "require_site_ai_tool_phase",
    "site_ai_tool_definitions",
    "tool_available_in_phase",
    "write_capture_candidates",
]
