from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session

from webarchiver.site_ai.tool_catalog import site_ai_tool_definitions
from webarchiver.site_ai.tool_codec import (
    _assert_codec,
    _induce_page_codec,
    _merge_page_codecs,
    _profile_codec_holes,
    _render_codec_preview,
    _scan_codec_relations,
)
from webarchiver.site_ai.tool_queries_apex import (
    _count_apex_evidence,
    _fetch_capture_summary,
    _query_apex_urls,
    _query_artifacts,
    _query_captures,
    _read_notes,
)
from webarchiver.site_ai.tool_queries_sql import (
    _fetch_artifact_content,
    _query_script_table,
    _query_system_table,
    _query_table,
)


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


ToolExecutor = Callable[[str, dict[str, object]], dict[str, object]]


def build_site_ai_tool_executor(context: SiteAiToolContext | None) -> ToolExecutor | None:
    if context is None:
        return None

    def execute(name: str, arguments: dict[str, object]) -> dict[str, object]:
        try:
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
            if name == "induce_page_codec":
                return _induce_page_codec(context, arguments)
            if name == "assert_codec":
                return _assert_codec(context, arguments)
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
    "SiteAiToolContext",
    "ToolExecutor",
    "build_site_ai_tool_executor",
    "site_ai_tool_definitions",
]
