from __future__ import annotations


SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME = "inspect_select_evidence"
WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME = "inspect_write_evidence"
WRITE_DIRECT_TOOL_NAMES = (
    "induce_page_codec",
    "read_generation_guide",
    "profile_codec_holes",
    "scan_codec_relations",
    "validate_codec",
)
AUTHOR_DIRECT_TOOL_NAMES: tuple[str, ...] = ()
WRITE_DIRECT_PATH_TOOL_NAMES = (
    WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    *WRITE_DIRECT_TOOL_NAMES,
)
AUTHOR_DIRECT_PATH_TOOL_NAMES = AUTHOR_DIRECT_TOOL_NAMES


def site_ai_tool_definitions() -> list[dict[str, object]]:
    return [
        _tool(
            "read_generation_guide",
            "Read one short, versioned authoring rule set only when that topic is needed.",
            {
                "topic": {
                    "type": "string",
                    "enum": [
                        "mission",
                        "evidence",
                        "package",
                        "codec",
                        "write",
                        "supervisor_write",
                        "plans",
                        "finish",
                    ],
                }
            },
            required=["topic"],
        ),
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
            "Raw-content escape for codec authoring only after profile_codec_holes(fields:[one exact unresolved field]) "
            "remains insufficient. Load one smallest relevant artifact once; never bulk-fetch or repeat captures.",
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
            "update_notes",
            "Replace the persistent cross-site global notes with refined generation lessons. Read first via "
            "read_notes, then write the complete improved text: keep it compact, general, and directly reusable "
            "as prompt guidance for future site generations.",
            {
                "content": {
                    "type": "string",
                    "maxLength": 4000,
                    "description": "Full replacement text for global notes (compact markdown).",
                }
            },
            required=["content"],
        ),
        _tool(
            "fetch_live_url",
            "Live-explore one same-apex URL when stored evidence is absent or insufficient: fetches through the "
            "shared proxy, stores a real capture row + artifact with fetch timestamps, and returns a bounded "
            "summary with capture_id. transport 'http' is raw HTML (fast, no JS); use 'browser' only when the "
            "rendered DOM differs and matters. Budgeted and rate-limited; every call spends budget, so plan "
            "distinct representative URLs, never repeats.",
            {
                "url": {"type": "string", "minLength": 10, "maxLength": 500},
                "transport": {
                    "type": "string",
                    "enum": ["http", "browser"],
                    "default": "http",
                },
            },
            required=["url"],
        ),
        _tool(
            "induce_page_codec",
            "Induce one unified apex codec.html. Compact output is bounded and includes codec identity plus form, "
            "structural, and hole summaries with review candidates and omission cursors; use focused profile tools "
            "for field values. Full output includes structural_decisions and the recursive region_digest. Pass "
            "output_path as the same-number N.codec.html "
            "relative to the active write draft to atomically write the complete codec in this call; existing files are "
            "refused unless overwrite=true. Compact requires output_path. With output_path, compact and full omit "
            "codec_html and return codec_path/hash/chars; an inline call defaults to full for compatibility. "
            "Value differences never create forms here; scope-safe full-sample exact equality becomes identity derives.",
            {
                "capture_ids": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "minItems": 2,
                    "maxItems": 30,
                    "uniqueItems": True,
                },
                "limit": {"type": "integer", "minimum": 2, "maximum": 30},
                "output_path": {
                    "type": "string",
                    "minLength": 12,
                    "pattern": "\\.codec\\.html$",
                    "description": "Safe path relative to the active write draft; its parent must already exist.",
                },
                "overwrite": {
                    "type": "boolean",
                    "default": False,
                    "description": "Replace an existing regular codec file only when explicitly true.",
                },
                "detail": {
                    "type": "string",
                    "enum": ["compact", "full"],
                    "default": "compact",
                },
            },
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
            "validate_codec",
            "Validate one authored codec against a batch of stored captures. Pass exactly one of codec_path "
            "(relative to the active draft) or codec_html. Compact output reports fixed point, governance, compile, "
            "stored-address collision targets, per-capture assert/round-trip, field-key counts, drift hints, and one "
            "aggregate field-key union plus quality totals. Full output retains per-page field keys and assertions.",
            {
                **_codec_source_properties(),
                "capture_ids": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "minItems": 1,
                    "maxItems": 30,
                    "uniqueItems": True,
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
                "detail": {
                    "type": "string",
                    "enum": ["compact", "full"],
                    "default": "compact",
                },
            },
        ),
        _tool(
            "render_codec_preview",
            "Render an authored codec.html with an optional record object or sample values, returning preview HTML for human/LLM review.",
            {"codec_html": {"type": "string"}, "record": {"type": "object", "additionalProperties": True}},
            required=["codec_html"],
        ),
        _tool(
            "merge_page_codecs",
            "Mechanically wrap several legacy single-form codec.html artifacts into one root {{#oneof}} codec. "
            "Inputs that already contain any oneof fail closed; declaration order is match priority.",
            {
                "codecs": {"type": "array", "items": {"type": "string"}},
                "form_names": {"type": "array", "items": {"type": "string"}},
            },
            required=["codecs", "form_names"],
        ),
        _tool(
            "profile_codec_holes",
            "Read-only per-hole value evidence over stored captures that match an inline or draft-relative codec: presence, "
            "distinct counts, entropy, URL shape, markup warnings, and skipped-sample counts. Default compact output is a bounded "
            "summary, bounded generic plain-field digests with nearby literal context, and a page of shared-markup candidates; follow next_markup_offset when present. Pass fields to return only "
            "selected holes with longer head/tail values, nearby literal text, and markup shape evidence. Use it to review "
            "maximality; must_lift_shared_markup=true requires restoring common structure rather than renaming the hole. "
            "Nothing is auto-edited. Volatile is only for proven nonce/CSRF-like non-data; opaque is only "
            "for an explicitly irrelevant bounded subtree, never a shortcut around maximality or drift.",
            {
                **_codec_source_properties(),
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 12,
                    "uniqueItems": True,
                    "description": "Optional exact extracted field paths for focused evidence.",
                },
                "markup_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 100000,
                    "default": 0,
                    "description": "Offset into the bounded compact markup-candidate list; omit when fields is present.",
                },
                "capture_ids": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "minItems": 1,
                    "maxItems": 30,
                    "uniqueItems": True,
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
                "detail": {
                    "type": "string",
                    "enum": ["compact", "full"],
                    "default": "compact",
                },
            },
        ),
        _tool(
            "scan_codec_relations",
            "Read-only cross-field relation candidates verified on every stored capture that matches an inline or draft-relative "
            "codec: exact equal pairs and selected derive relations (each with fields, fn, verified_on), plus "
            "skipped-sample counts. Use it to decide derives / record_asserts annotations yourself; nothing is "
            "auto-edited or applied.",
            {
                **_codec_source_properties(),
                "capture_ids": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "minItems": 2,
                    "maxItems": 30,
                    "uniqueItems": True,
                },
                "limit": {"type": "integer", "minimum": 2, "maximum": 30},
                "detail": {
                    "type": "string",
                    "enum": ["compact", "full"],
                    "default": "compact",
                },
            },
        ),
    ]


def _codec_source_properties() -> dict[str, object]:
    return {
        "codec_path": {
            "type": "string",
            "description": "Path relative to the active draft root.",
        },
        "codec_html": {"type": "string", "description": "Inline codec.html content."},
    }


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
