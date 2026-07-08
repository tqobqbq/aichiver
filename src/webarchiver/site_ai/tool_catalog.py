from __future__ import annotations


def site_ai_tool_definitions() -> list[dict[str, object]]:
    return [
        _tool(
            "query_apex_urls",
            "List URLs for the current apex with pagination and compact status fields.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool("count_apex_evidence", "Count URLs and successful captures for the current apex.", {}),
        _tool(
            "query_captures",
            "List successful GET captures for the current apex without raw HTML.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool(
            "query_artifacts",
            "List artifact references reachable from captures for the current apex without returning bytes.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool(
            "query_system_table",
            "Query an allowed system table view for the current apex; table must be urls, captures, or artifacts.",
            {
                "table": {"type": "string", "enum": ["urls", "captures", "artifacts"]},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            required=["table"],
        ),
        _tool(
            "query_table",
            "Query any database table by table name with optional equality filters, selected columns, ordering, and pagination. "
            "Use this for explicit evidence discovery: apex_domains -> full_domains -> urls -> get_captures/post_captures -> artifacts.",
            {
                "table": {"type": "string"},
                "columns": {"type": "array", "items": {"type": "string"}},
                "where": {"type": "object", "additionalProperties": True},
                "order_by": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "offset": {"type": "integer", "minimum": 0},
            },
            required=["table"],
        ),
        _tool(
            "query_script_table",
            "Query a reviewed script-owned table by name with pagination; unavailable unless the table is declared in context.",
            {
                "table": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            required=["table"],
        ),
        _tool(
            "fetch_artifact_content",
            "Load artifact bytes by artifact_id and return decoded text/content metadata, capped by max_bytes. "
            "Use this to inspect stored HTML or text when building a template.",
            {
                "artifact_id": {"type": "integer", "minimum": 1},
                "max_bytes": {"type": "integer", "minimum": 1, "maximum": 1000000},
                "content_type": {"type": "string"},
            },
            required=["artifact_id"],
        ),
        _tool(
            "fetch_capture_summary",
            "Return a compact decoded summary for one capture in the current apex.",
            {"capture_id": {"type": "integer", "minimum": 1}},
            required=["capture_id"],
        ),
        _tool("read_notes", "Read current local/global notes exposed to generation.", {}),
        _tool(
            "induce_page_codec",
            "Induce the apex page template and return its codec.html artifact plus a region_digest "
            "(one row per hole: field, kind, presence, a few real sample values). Read the codec.html "
            "(it IS the page skeleton with {{holes}}), name fields, and apply relaxations "
            "(data-wa--assert-depth / {{@opaque}} / {{@volatile}}), then write it as the same-number "
            "N.codec.html beside the routed N.py.",
            {"limit": {"type": "integer", "minimum": 2, "maximum": 30}},
        ),
        _tool(
            "assert_codec",
            "Self-check an edited codec.html against one stored capture: returns status "
            "(ok | drift | extract_incomplete | route_mismatch) + per-anchor drift + extracted record "
            "+ residual_breakdown + quality. Eats the artifact you authored, so it validates exactly your codec.",
            {"codec_html": {"type": "string"}, "capture_id": {"type": "integer", "minimum": 1}},
            required=["codec_html", "capture_id"],
        ),
        _tool(
            "render_codec_preview",
            "Render an authored codec.html with an optional record object or sample values, returning preview HTML for human/LLM review.",
            {"codec_html": {"type": "string"}, "record": {"type": "object", "additionalProperties": True}},
            required=["codec_html"],
        ),
        _tool(
            "merge_page_codecs",
            "Mechanically wrap several page-form codec.html artifacts into one root {{#oneof}} codec; "
            "you decide whether to merge and what each {{#form}} is named. Declaration order is match priority.",
            {
                "codecs": {"type": "array", "items": {"type": "string"}},
                "form_names": {"type": "array", "items": {"type": "string"}},
            },
            required=["codecs", "form_names"],
        ),
        _tool(
            "profile_codec_holes",
            "Read-only per-hole value evidence over stored captures that match the supplied codec: presence, "
            "distinct counts, entropy, charset mix, URL shape, plus skipped-sample counts. Use it to decide "
            "{{@volatile:}} / opaque markings yourself — nothing is auto-proposed.",
            {"codec_html": {"type": "string"}, "limit": {"type": "integer", "minimum": 2, "maximum": 30}},
            required=["codec_html"],
        ),
        _tool(
            "scan_codec_relations",
            "Read-only cross-field relation candidates verified on every stored capture that matches the supplied "
            "codec: exact equal pairs and selected derive relations (each with fields, fn, verified_on), plus "
            "skipped-sample counts. Use it to decide derives / record_asserts annotations yourself — nothing is auto-proposed.",
            {"codec_html": {"type": "string"}, "limit": {"type": "integer", "minimum": 2, "maximum": 30}},
            required=["codec_html"],
        ),
    ]


def _tool(name: str, description: str, properties: dict[str, object], *, required: list[str] | None = None) -> dict[str, object]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": required or [],
        },
    }
