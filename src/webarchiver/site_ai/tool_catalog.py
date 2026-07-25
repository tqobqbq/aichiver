from __future__ import annotations

import os


BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME = "inspect_apex_evidence"
BUILD_DIRECT_TOOL_NAMES = (
    "list_fetch_routes",
    "fetch_live_url",
    "fetch_capture_summary",
    "fetch_artifact_content",
    "read_notes",
    "list_knowledge",
    "read_knowledge",
    "update_notes",
    "list_reference_files",
    "read_reference_file",
    "read_generation_guide",
    "induce_page_codec",
    "profile_codec_holes",
    "scan_codec_relations",
    "canonicalize_codec",
    "edit_codec_contract",
    "validate_codec",
    "validate_draft",
    "execute_live_check",
)
BUILD_DIRECT_PATH_TOOL_NAMES = (
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    *BUILD_DIRECT_TOOL_NAMES,
)


def autonomous_tool_prompt_hint(provider: str | None = None) -> str:
    """Return the compact, code-owned tool map for autonomous builds."""

    direct_names = ", ".join(BUILD_DIRECT_PATH_TOOL_NAMES)
    resolved = (provider or os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER", "")).strip().lower()
    if resolved == "claude":
        return (
            "Call the MCP tools directly as `mcp__webarchiver__<name>`. Direct names: "
            + direct_names
            + ". Edit draft files with your built-in file tools on relative paths. Read production code only with "
            "the MCP reference tools. For a missing named capability, call `mcp__webarchiver__list_tools`, then "
            "`mcp__webarchiver__describe_tool`/`mcp__webarchiver__call_tool`. The map covers normal work; use tools "
            "in any evidence-driven order."
        )
    return (
        "Invoke the registered Codex custom tool `exec` with JavaScript; only inside that real call use "
        "`tools.mcp__webarchiver__<name>({...})`. "
        "Direct names: "
        + direct_names
        + ". Inside `exec`, edit with `tools.apply_patch` and inspect/test with `tools.exec_command`. Never put "
        "`to=...`, tool JavaScript, patches, or commands in assistant text; wait for tool output to confirm execution. "
        "Shell paths stay inside draft `.`; read production code only with the MCP reference tools. For a missing "
        "named capability, call `tools.mcp__webarchiver__list_tools({})`, then "
        "`tools.mcp__webarchiver__describe_tool`/`tools.mcp__webarchiver__call_tool`. The map covers "
        "normal work; use tools in any evidence-driven order without scanning ALL_TOOLS or the runtime registry."
    )


def site_ai_tool_definitions() -> list[dict[str, object]]:
    return [
        _tool(
            "read_generation_guide",
            "Read one short, versioned authoring rule set only when needed; omit topic for the index. "
            "crawler aliases package, maximal_templates aliases codec, and validation aliases finish.",
            {
                "topic": {
                    "type": "string",
                    "enum": [
                        "index",
                        "evidence",
                        "knowledge",
                        "codec",
                        "package",
                        "plans",
                        "finish",
                        "crawler",
                        "maximal_templates",
                        "validation",
                    ],
                }
            },
            required=[],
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
            "List GET captures for the current apex with status, artifact presence, and capture timestamps, without raw HTML.",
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
            "Focused artifact escape when compact summaries leave an exact gap unresolved. Prefer json_path with a "
            "schema path returned by fetch_capture_summary to project structured JSON/state values; dot fields and [] "
            "array wildcards are supported, with match_offset pagination. Otherwise prefer query for a literal location "
            "with bounded excerpts. Raw byte ranges remain fully reachable with offset, but use the smaller default page "
            "and avoid sequential whole-document scans; disclosed raw ranges cannot overlap.",
            {
                "artifact_id": {"type": "integer", "minimum": 1},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "max_bytes": {"type": "integer", "minimum": 1, "maximum": 32000, "default": 8000},
                "content_type": {"type": "string"},
                "json_path": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 500,
                    "description": "Structured path from a capture summary, for example props.items[].body; mutually exclusive with query.",
                },
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 200,
                    "description": "Literal text to locate when structured projection is unavailable; mutually exclusive with json_path.",
                },
                "match_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Occurrence offset for paginating query matches.",
                },
                "max_matches": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "default": 5,
                },
                "context_chars": {
                    "type": "integer",
                    "minimum": 20,
                    "maximum": 1000,
                    "default": 240,
                },
                "case_sensitive": {"type": "boolean", "default": False},
                "max_value_chars": {
                    "type": "integer",
                    "minimum": 64,
                    "maximum": 32000,
                    "default": 4000,
                    "description": "Per-match JSON projection size; increase only when the projected value itself needs more detail.",
                },
            },
            required=["artifact_id"],
        ),
        _tool(
            "fetch_capture_summary",
            "Return a compact decoded summary for one capture, including capture timestamps, bounded document metadata, "
            "links, public API candidates, media URLs, embedded JSON carriers, and identifier samples. Prefer this bounded view whenever "
            "raw artifact bytes are unnecessary.",
            {"capture_id": {"type": "integer", "minimum": 1}},
            required=["capture_id"],
        ),
        _tool(
            "read_notes",
            "Read current local assets and the approved knowledge index exposed to generation.",
            {},
        ),
        _tool(
            "list_knowledge",
            "List compact metadata without loading topic contents. Approved topics are the frozen default; "
            "use prefix to disclose only one relevant cross-site or site-type directory. Candidate/all can show only "
            "topics created or changed in this session; prior-run candidates are never generation input.",
            {
                "scope": {
                    "type": "string",
                    "enum": ["approved", "candidate", "all"],
                    "default": "approved",
                },
                "prefix": {
                    "type": "string",
                    "default": "",
                    "description": (
                        "Optional scope-relative topic path, such as principles/content or "
                        "site-types/forums; candidate/ is accepted but unnecessary."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
        ),
        _tool(
            "read_knowledge",
            "Read one markdown topic from the global knowledge directory with pagination. "
            "Start from the small approved index, list one relevant topic directory, and read only a file that "
            "resolves a concrete uncertainty. Candidate paths resolve only after this session creates or changes them; "
            "prior-run proposals remain unavailable until reviewed and promoted into approved.",
            {
                "path": {"type": "string", "default": "index.md"},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "max_chars": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50000,
                    "default": 12000,
                },
            },
        ),
        _tool(
            "update_notes",
            "Fully replace one explicitly categorized current-apex candidate topic. If this session already changed that topic, merge its "
            "still-useful ideas before replacing it again; never recover a prior-run candidate. "
            "Propose only deduplicated cross-site principles or reusable site-type principles (for example, forums "
            "or search engines). Omit current-site URLs, IDs, selectors, brands, subject terms, timestamps, and "
            "one-run failures; approved topics are frozen until human review promotes a candidate.",
            {
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "description": (
                        "Required virtual markdown path inside this apex's private candidate namespace: use "
                        "candidate/principles/<topic>.md or candidate/site-types/<type>/<topic>.md; approved topics are read-only."
                    ),
                },
                "content": {
                    "type": "string",
                    "maxLength": 8000,
                    "description": "Concise full replacement markdown for this topic; host byte, topic-count, and apex-total budgets apply.",
                }
            },
            required=["path", "content"],
        ),
        _tool(
            "list_reference_files",
            "Return the complete compact role/symbol catalog for the small public-interface reference profile at the "
            "root without enumerating files. Choose one relevant entrypoint, then use a narrow non-empty prefix and "
            "pagination for metadata. Repository/implementation files, absolute paths, and parent traversal are "
            "unavailable.",
            {
                "prefix": {"type": "string", "default": ""},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 100,
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
        ),
        _tool(
            "read_reference_file",
            "Read one catalogued UTF-8 public-interface file by relative path with character pagination. Files "
            "outside the reference profile are unavailable. Load a file only when guides and tool schemas leave "
            "one concrete interface question unresolved.",
            {
                "path": {"type": "string", "minLength": 1},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "max_chars": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50000,
                    "default": 12000,
                },
            },
            required=["path"],
        ),
        _tool(
            "list_fetch_routes",
            "EXPLORE. List direct access, automatic proxy-pool selection, and anonymous endpoint route IDs. "
            "The result never includes proxy URLs, hosts, ports, labels, or credentials. Returned IDs are the valid "
            "route_id values for fetch_live_url; recommended_route_id is useful for a representative probe, and another "
            "route can be selected after connect/timeout/TLS/blocking failure. The result includes safe exploration budget "
            "used/limit/remaining values. direct bypasses environment proxy settings.",
            {},
        ),
        _tool(
            "fetch_live_url",
            "EXPLORE. Fetch one public HTTP(S) URL and store a real capture row + artifact with timestamps. "
            "Cross-origin API and media URLs are allowed. route_id must be direct, pool:auto, or an opaque endpoint ID "
            "returned by list_fetch_routes. direct explicitly bypasses environment proxy "
            "settings; pool:auto selects a healthy configured endpoint. transport 'http' is the raw response (fast); "
            "use 'browser' only when rendered DOM differs and matters. Representative success can support route reuse. "
            "The result reports safe exploration budget used/limit/remaining values; honor a finite limit, avoid redundant "
            "requests, and summarize useful evidence as you explore.",
            {
                "url": {"type": "string", "minLength": 1},
                "route_id": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 100,
                    "default": "pool:auto",
                    "description": "direct, pool:auto, or an opaque route_id returned by list_fetch_routes.",
                },
                "transport": {
                    "type": "string",
                    "enum": ["http", "browser"],
                    "default": "http",
                    "description": "http returns the raw response; browser renders the DOM.",
                },
            },
            required=["url"],
        ),
        _tool(
            "induce_page_codec",
            "Induce one unified codec.html from at least two different capture IDs in one same-structure evidence group; "
            "mixed route/DOM groups are rejected with group IDs and a recovery action. Compact output is bounded and includes codec identity plus form, "
            "structural, and hole summaries with review candidates and omission cursors; use focused profile tools "
            "for field values. Full output includes structural_decisions and the recursive region_digest. Pass "
            "output_path as the same-number N.codec.html "
            "relative to the active write draft to atomically write the complete codec in this call; existing files are "
            "refused unless overwrite=true. Autonomous MCP calls require capture_ids and output_path, and compact/full "
            "both omit codec_html and return only codec_path/hash/chars plus bounded evidence. "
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
            required=["capture_ids", "output_path"],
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
            "canonicalize_codec",
            "Parse and atomically rewrite one existing draft-relative codec into the exact canonical text expected by "
            "the fixed-point gate. This only normalizes codec syntax; run validate_codec afterwards for governance, "
            "extraction, round-trip, and shared-markup checks.",
            {
                "codec_path": {
                    "type": "string",
                    "minLength": 12,
                    "pattern": "\\.codec\\.html$",
                    "description": "Existing codec path relative to the active draft root.",
                }
            },
            required=["codec_path"],
        ),
        _tool(
            "edit_codec_contract",
            "Atomically apply structured contract and hole edits to an existing draft codec. "
            "Use this for page_type/record_schema/runtime metadata, verified field renames, "
            "explicitly irrelevant opaque/noextract/volatile fields, and exact equal derives; "
            "it parses and revalidates the result before writing, so do not hand-edit the large "
            "codec config block. Run validate_codec afterwards.",
            {
                "codec_path": {
                    "type": "string",
                    "minLength": 12,
                    "pattern": "\\.codec\\.html$",
                    "description": "Existing codec path relative to the active draft root.",
                },
                "page_type": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Semantic page type, not type-N.",
                },
                "url_patterns": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                    "uniqueItems": True,
                },
                "contract": {
                    "type": "object",
                    "additionalProperties": True,
                    "description": (
                        "Partial replacement for record_schema, record_identity, semantic_policy, "
                        "record_asserts, runtime_enrichment, runtime_asserts, failure_policy, defaults, or volatiles."
                    ),
                },
                "field_actions": {
                    "type": "array",
                    "maxItems": 64,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "action": {
                                "type": "string",
                                "enum": [
                                    "rename",
                                    "opaque",
                                    "unopaque",
                                    "noextract",
                                    "volatile",
                                    "derive_identity",
                                    "assert_scope",
                                ],
                            },
                            "field": {"type": "string", "minLength": 1},
                            "new_field": {"type": "string", "minLength": 1},
                            "source_field": {"type": "string", "minLength": 1},
                            "assert_depth": {
                                "type": "string",
                                "enum": ["deep", "structure", "self", "none"],
                                "description": (
                                    "assert_scope only: subtree assertion depth. Prefer deep/structure; "
                                    "none masks the subtree entirely and broad none scopes fail the "
                                    "overmask gate."
                                ),
                            },
                        },
                        "required": ["action", "field"],
                    },
                },
                "equal_relations": {
                    "type": "array",
                    "maxItems": 64,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "source_field": {"type": "string", "minLength": 1},
                            "target_field": {"type": "string", "minLength": 1},
                        },
                        "required": ["source_field", "target_field"],
                    },
                },
                "capture_ids": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 1},
                    "minItems": 2,
                    "maxItems": 30,
                    "uniqueItems": True,
                    "description": "Required when equal_relations is non-empty; every relation is verified on these captures.",
                },
            },
        ),
        _tool(
            "validate_codec",
            "Validate one authored codec against a batch of stored captures. Pass exactly one of codec_path "
            "(relative to the active draft) or codec_html. Compact output reports fixed point, governance, compile, "
            "stored-address collision targets, per-capture assert/round-trip, field-key counts, drift hints, and the "
            "shared-markup maximality gate. live_contract.record_types/fields are exact flat declarations for live "
            "checks; compact returns a bounded priority page (key, required, runtime, then optional fields). Follow "
            "live_contract.next_offset with contract_offset to read every field without loss; contract_limit may only "
            "reduce the strict 64-field maximum. Extraction paths are not valid declarations. A whole-page rich "
            "variable fails shared_markup even when byte round-trip succeeds. Full output retains the complete contract, "
            "per-page field keys, and assertions.",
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
                "contract_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Compact live_contract field offset; continue from live_contract.next_offset.",
                },
                "contract_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 64,
                    "default": 64,
                    "description": "Compact live_contract field page size; values above 64 are never returned.",
                },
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
            "skipped-sample counts. Compact output is paged across all candidates; continue from next_relation_offset "
            "or pass fields for a focused scan. Use it to decide derives / record_asserts annotations yourself; "
            "nothing is auto-edited or applied.",
            {
                **_codec_source_properties(),
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 12,
                    "uniqueItems": True,
                    "description": "Optional exact field paths; return only relations touching one of them.",
                },
                "relation_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 1000000,
                    "default": 0,
                },
                "relation_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 40,
                    "default": 12,
                },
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
        _tool(
            "validate_draft",
            "Run the same fail-closed package validation used by final handoff against the active draft. "
            "Pass the exact artifacts object intended for finish; fix every reported issue and rerun until status=ok.",
            {"artifacts": _finish_artifacts_schema()},
            required=["artifacts"],
        ),
        _tool(
            "execute_live_check",
            "Execute one declared live check from the current draft against the real site and audit the "
            "produced records: non-empty required/primary fields, trusted capture timestamp, record types, "
            "and stored media bytes when expect_media=true. This is the same gate finish must pass; run it "
            "per live check and fix issues before emitting finish. One real fetch per call — do not loop it.",
            {"check": _live_check_schema()},
            required=["check"],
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


def _live_check_schema() -> dict[str, object]:
    string_list = {
        "type": "array",
        "items": {"type": "string", "minLength": 1},
        "minItems": 1,
        "uniqueItems": True,
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "url": {"type": "string", "minLength": 1},
            "page_type": {"type": "string", "minLength": 1},
            "page_role": {
                "type": "string",
                "enum": ["listing", "detail", "other"],
                "description": "Semantic route role. Use detail for a reader-facing entity/item page, listing for discovery/index pages, otherwise other.",
            },
            "crawler": {"type": "string", "minLength": 1},
            "source_capture_ids": {
                "type": "array",
                "items": {"type": "integer", "minimum": 1},
                "minItems": 1,
                "uniqueItems": True,
            },
            "record_types": string_list,
            "required_fields": string_list,
            "primary_content_fields": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "uniqueItems": True,
                "default": [],
                "description": "Exact codec record fields containing the reader-facing body, structured content, or core media. Required for detail; exclude title/summary/document metadata.",
            },
            "min_records": {"type": "integer", "minimum": 1, "default": 1},
            "expect_media": {"type": "boolean", "default": False},
            "media_fields": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "uniqueItems": True,
                "default": [],
            },
            "reason": {
                "type": "string",
                "minLength": 1,
                "description": "Concise evidence or coverage rationale for this check.",
            },
        },
        "required": [
            "url",
            "page_type",
            "page_role",
            "crawler",
            "source_capture_ids",
            "record_types",
            "required_fields",
            "reason",
        ],
    }


def _finish_artifacts_schema() -> dict[str, object]:
    live_check = _live_check_schema()
    string_list = {
        "type": "array",
        "items": {"type": "string", "minLength": 1},
        "minItems": 1,
        "uniqueItems": True,
    }
    plan_declaration = {
        "anyOf": [
            {"type": "null"},
            {"type": "integer", "minimum": 1},
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "interval_seconds": {
                        "anyOf": [
                            {"type": "null"},
                            {"type": "integer", "minimum": 1},
                        ]
                    },
                    "max_run_seconds": {"type": "number", "exclusiveMinimum": 0},
                    "no_progress_seconds": {
                        "type": "number",
                        "exclusiveMinimum": 0,
                    },
                },
            },
        ]
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "scripts": string_list,
            "codecs": string_list,
            "router": {"type": "string", "minLength": 1},
            "supersedes": {
                "type": "object",
                "additionalProperties": {"type": "integer", "minimum": 0},
                "default": {},
            },
            "plans": {
                "type": "object",
                "additionalProperties": plan_declaration,
                "default": {},
            },
            "live_checks": {
                "type": "array",
                "items": live_check,
                "minItems": 1,
            },
            "knowledge": {
                "type": "object",
                "additionalProperties": False,
                "description": (
                    "Finish-time knowledge declaration: exactly one of updated_topics "
                    "(candidate topics written via update_notes this session) or a "
                    "concrete non-empty no_candidate_reason."
                ),
                "properties": {
                    "updated_topics": {
                        "type": "array",
                        "items": {"type": "string", "minLength": 1},
                        "minItems": 1,
                        "uniqueItems": True,
                    },
                    "no_candidate_reason": {"type": "string", "minLength": 1},
                },
                "oneOf": [
                    {"required": ["updated_topics"]},
                    {"required": ["no_candidate_reason"]},
                ],
            },
        },
        "required": ["scripts", "codecs", "router", "live_checks", "knowledge"],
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
