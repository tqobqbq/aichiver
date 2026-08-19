from __future__ import annotations

import aichiver.site_ai.authoring.generation.guide as _guide
import aichiver.site_ai.authoring.tools.candidate_validation as _candidate_validation
import aichiver.site_ai.authoring.tools.codec as _codec
import aichiver.site_ai.authoring.tools.context as _context
import aichiver.site_ai.authoring.tools.draft_files as _draft_files
import aichiver.site_ai.authoring.tools.live_fetch as _live_fetch
import aichiver.site_ai.authoring.tools.live_routes as _live_routes
import aichiver.site_ai.authoring.tools.queries_apex as _queries_apex
import aichiver.site_ai.authoring.tools.queries_sql as _queries_sql
import aichiver.site_ai.authoring.tools.reference_tools as _reference_tools


def invoke_site_ai_tool(
    context: _context.SiteAiToolContext,
    name: str,
    arguments: dict[str, object],
) -> dict[str, object]:
    if name == "read_generation_guide":
        return _guide.read_generation_guide(str(arguments.get("topic") or "index"))
    if name == "list_draft_files":
        return _draft_files.list_draft_files(context, arguments)
    if name == "read_draft_files":
        return _draft_files.read_draft_files(context, arguments)
    if name == "patch_draft_files":
        return _draft_files.patch_draft_files(context, arguments)
    if name == "write_draft_files":
        return _draft_files.write_draft_files(context, arguments)
    if name == "delete_draft_files":
        return _draft_files.delete_draft_files(context, arguments)
    if name == "induce_page_codec":
        return _codec.induce_page_codec(context, arguments)
    if name == "validate_page_codec":
        return _codec.validate_page_codec(context, arguments)
    if name == "profile_page_codec":
        return _codec.profile_page_codec(context, arguments)
    if name == "scan_page_codec_relations":
        return _codec.scan_page_codec_relations(context, arguments)
    if name == "render_page_codec_preview":
        return _codec.render_page_codec_preview(context, arguments)
    if name == "merge_page_codecs":
        return _codec.merge_page_codecs(context, arguments)
    if name == "query_apex_urls":
        return _queries_apex._query_apex_urls(context, arguments)
    if name == "count_apex_evidence":
        return _queries_apex._count_apex_evidence(context)
    if name == "query_captures":
        return _queries_apex._query_captures(context, arguments)
    if name == "query_artifacts":
        return _queries_apex._query_artifacts(context, arguments)
    if name == "query_system_table":
        return _queries_sql._query_system_table(context, arguments)
    if name == "fetch_artifact_content":
        return _queries_sql._fetch_artifact_content(context, arguments)
    if name == "fetch_capture_summary":
        return _queries_apex._fetch_capture_summary(context, arguments)
    if name == "read_notes":
        return _queries_apex._read_notes(context)
    if name == "list_knowledge":
        return _queries_apex._list_knowledge(context, arguments)
    if name == "read_knowledge":
        return _queries_apex._read_knowledge(context, arguments)
    if name == "update_notes":
        return _queries_apex._update_notes(context, arguments)
    if name == "list_reference_files":
        return _reference_tools.list_reference_files(context, arguments)
    if name == "search_reference_files":
        return _reference_tools.search_reference_files(context, arguments)
    if name == "read_reference_file":
        return _reference_tools.read_reference_file(context, arguments)
    if name == "list_fetch_routes":
        return _live_routes.list_fetch_routes(context, arguments)
    if name == "fetch_live_url":
        return _live_fetch.fetch_live_url(context, arguments)
    if name == "validate_candidate":
        return _candidate_validation.validate_candidate(context, arguments)
    return {"status": "error", "error": "unknown_tool", "tool": name}


__all__ = ["invoke_site_ai_tool"]
