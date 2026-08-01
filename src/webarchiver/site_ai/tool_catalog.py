from __future__ import annotations

import os

from webarchiver.site_ai.contracts import ACTIVE_CRAWL_TEXT_MAX_CHARS
from webarchiver.site_ai.tool_draft_files import (
    ABSENT_SHA256,
    DRAFT_FILE_DELETE_MAX_ITEMS,
    DRAFT_FILE_LIST_DEFAULT_LIMIT,
    DRAFT_FILE_LIST_MAX_LIMIT,
    DRAFT_FILE_PATH_MAX_CHARS,
    DRAFT_FILE_READ_DEFAULT_CHARS,
    DRAFT_FILE_READ_MAX_CHARS,
    DRAFT_FILE_READ_MAX_ITEMS,
    DRAFT_FILE_WRITE_MAX_BYTES,
    DRAFT_FILE_WRITE_MAX_ITEMS,
)


BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME = "inspect_apex_evidence"
BUILD_DIRECT_TOOL_NAMES = (
    "list_draft_files",
    "read_draft_files",
    "write_draft_files",
    "delete_draft_files",
    "list_fetch_routes",
    "fetch_live_url",
    "fetch_capture_summary",
    "fetch_artifact_content",
    "read_notes",
    "list_knowledge",
    "read_knowledge",
    "update_notes",
    "list_reference_files",
    "search_reference_files",
    "read_reference_file",
    "read_generation_guide",
    "induce_page_codec",
    "merge_page_codecs",
    "profile_codec_holes",
    "scan_codec_relations",
    "canonicalize_codec",
    "edit_codec_contract",
    "validate_codec",
    "validate_draft",
    "execute_live_check",
    "execute_plan_check",
)
BUILD_DIRECT_PATH_TOOL_NAMES = (
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    *BUILD_DIRECT_TOOL_NAMES,
)


def autonomous_tool_prompt_hint(provider: str | None = None) -> str:
    """Return the compact, code-owned tool map for autonomous builds."""

    direct_names = ", ".join(BUILD_DIRECT_PATH_TOOL_NAMES)
    resolved = (provider or os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER", "")).strip().lower()
    namespace = (
        "`mcp__webarchiver__<name>`"
        if resolved == "claude"
        else "`tools.mcp__webarchiver__<name>` inside `exec`"
    )
    return (
        f"TOOL MAP ({namespace}): exact zero-argument calls are "
        "inspect_apex_evidence({}), list_fetch_routes({}), read_notes({}), "
        "list_reference_files({}), and read_generation_guide({}) for its index. "
        "Guide topics are index, evidence, knowledge, codec, package, plans, finish. "
        "All direct names: "
        + direct_names
        + ". Tool schemas are authoritative; use the map in any evidence-driven order "
        "without scanning ALL_TOOLS or the runtime registry."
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
            "list_draft_files",
            "List generated package files in the active draft with relative path, type, byte size, and SHA-256. "
            "Use pagination; physical host paths are never returned.",
            {
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": DRAFT_FILE_LIST_MAX_LIMIT,
                    "default": DRAFT_FILE_LIST_DEFAULT_LIMIT,
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
        ),
        _tool(
            "read_draft_files",
            "Read bounded UTF-8 ranges from generated package files. Always use the returned SHA-256 as "
            "expected_sha256 for a later replacement and follow next_offset only when more content is needed.",
            {
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DRAFT_FILE_READ_MAX_ITEMS,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": DRAFT_FILE_PATH_MAX_CHARS,
                            },
                            "offset": {
                                "type": "integer",
                                "minimum": 0,
                                "default": 0,
                            },
                            "max_chars": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": DRAFT_FILE_READ_MAX_CHARS,
                                "default": DRAFT_FILE_READ_DEFAULT_CHARS,
                            },
                        },
                        "required": ["path"],
                    },
                }
            },
            required=["files"],
        ),
        _tool(
            "write_draft_files",
            "Create or fully replace generated Python files atomically per file. Batch related files; "
            "omit expected_sha256 only for creation, otherwise use the exact digest from read/list. "
            "On any conflict reread current hashes. Codec files must use structured codec tools.",
            {
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DRAFT_FILE_WRITE_MAX_ITEMS,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": DRAFT_FILE_PATH_MAX_CHARS,
                            },
                            "content": {
                                "type": "string",
                                "maxLength": DRAFT_FILE_WRITE_MAX_BYTES,
                            },
                            "expected_sha256": {
                                "type": "string",
                                "pattern": "^(?:absent|[0-9a-f]{64})$",
                                "default": "absent",
                                "description": (
                                    "Omit only to create a file that must not exist; "
                                    "replacement requires the exact current SHA-256."
                                ),
                            },
                        },
                        "required": ["path", "content"],
                    },
                }
            },
            required=["files"],
        ),
        _tool(
            "delete_draft_files",
            "Delete generated root package files as one CAS-preflighted batch. Use exact current hashes from "
            "read/list; if a same-number crawler and codec both exist, include both in one request. An orphan, "
            "router.py, or plans.py may be deleted alone. Any invalid path, hash, pairing, or file type leaves "
            "the whole batch intact.",
            {
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DRAFT_FILE_DELETE_MAX_ITEMS,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": DRAFT_FILE_PATH_MAX_CHARS,
                            },
                            "expected_sha256": {
                                "type": "string",
                                "pattern": "^[0-9a-f]{64}$",
                                "description": (
                                    "Exact current SHA-256 from list_draft_files "
                                    "or read_draft_files."
                                ),
                            },
                        },
                        "required": ["path", "expected_sha256"],
                    },
                }
            },
            required=["files"],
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
            "Return compact entrypoints for the complete clean-room production-source snapshot at the root without "
            "enumerating it. Use a narrow non-empty prefix and pagination only when targeted file metadata is needed. "
            "Absolute paths and parent traversal are unavailable.",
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
            "search_reference_files",
            "Search the read-only clean-room production source for one exact case-sensitive literal and return only "
            "relative path/line/column locations. Use a narrow prefix when known, then read only the smallest relevant "
            "file or top-level Python symbol range. This is not regex or bulk-content retrieval.",
            {
                "query": {
                    "type": "string",
                    "minLength": 2,
                    "maxLength": 256,
                },
                "prefix": {"type": "string", "default": ""},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 50,
                },
                "offset": {"type": "integer", "minimum": 0, "default": 0},
            },
            required=["query"],
        ),
        _tool(
            "read_reference_file",
            "Read one manifest-listed UTF-8 production-source file by relative path with character pagination. For "
            "Python, prefer any exact top-level symbol for a focused definition; offsets then apply within that symbol. "
            "Load only what resolves one concrete implementation question.",
            {
                "path": {"type": "string", "minLength": 1},
                "symbol": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "pattern": "^[A-Za-z_][A-Za-z0-9_]*$",
                    "description": "Optional exact top-level Python symbol in this file.",
                },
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
            "route can be selected after connect/timeout/TLS/blocking failure. direct bypasses environment proxy settings.",
            {},
        ),
        _tool(
            "fetch_live_url",
            "EXPLORE. Fetch one public HTTP(S) URL and store a real capture row + artifact with timestamps. "
            "Cross-origin API and media URLs are allowed. route_id must be direct, pool:auto, or an opaque endpoint ID "
            "returned by list_fetch_routes. direct explicitly bypasses environment proxy "
            "settings; pool:auto selects a healthy configured endpoint. transport 'http' is the raw response (fast); "
            "use 'browser' only when rendered DOM differs and matters. Representative success can support route reuse. "
            "The tool has no local request-count budget or pacing layer; avoid redundant requests and summarize useful "
            "evidence as you explore.",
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
            "refused unless overwrite=true. Overwrite that same codec when stronger samples for the same route/schema "
            "arrive; do not allocate a new crawler/codec pair for query or fragment variants. Autonomous MCP calls "
            "require capture_ids and output_path, and compact/full "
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
            "explicitly irrelevant opaque/noextract/volatile fields, evidence-backed embedded "
            "path projection, and exact equal derives. An identity source and target must be "
            "ordinary atomic leaves in the same executable record scope, with the source earlier. "
            "Contract sections must be nested as "
            "contract:{record_schema:{...},runtime_enrichment:{fields:[...]}}; "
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
                "contract": _edit_codec_contract_schema(),
                "field_actions": _edit_codec_field_actions_schema(),
                "equal_relations": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 64,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "source_field": {
                                "type": "string",
                                "minLength": 1,
                                "description": "Earlier ordinary atomic leaf in the target's executable record scope; use an exact hole path when repeated.",
                            },
                            "target_field": {
                                "type": "string",
                                "minLength": 1,
                                "description": "Later stored ordinary atomic leaf in the same executable record scope; use an exact hole path when repeated.",
                            },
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
            required=["codec_path"],
            parameter_constraints={
                "anyOf": [
                    {"required": [name]}
                    for name in (
                        "page_type",
                        "url_patterns",
                        "contract",
                        "field_actions",
                        "equal_relations",
                    )
                ],
                "dependentRequired": {"equal_relations": ["capture_ids"]},
            },
        ),
        _tool(
            "validate_codec",
            "Validate one authored codec against a batch of stored captures. Pass exactly one of codec_path "
            "(relative to the active draft) or codec_html. "
            "A codec induced in this session must validate an independent same-structure holdout for every inherited "
            "induction group; each holdout must use a normalized URL entity absent from all induction evidence, and "
            "omission returns eligible capture IDs. "
            "Compact output reports fixed point, governance, compile, "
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
            "Atomically merge 2-8 existing draft codecs into one root {{#oneof}} codec. "
            "Each form binds one root-level numbered codec path to its marker-safe form name; declaration order is "
            "match priority. Inputs must share page_type; duplicate paths/names and codecs already containing oneof "
            "fail closed. The merged codec "
            "is normalized, reparsed, compiled, and installed with create-only or exact SHA-256 CAS semantics. "
            "Returns only compact path/hash/count summaries, never codec text; run validate_codec afterwards.",
            {
                "forms": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 8,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "codec_path": {
                                "type": "string",
                                "minLength": 12,
                                "maxLength": DRAFT_FILE_PATH_MAX_CHARS,
                                "pattern": "^(?:0|[1-9][0-9]{0,3})[.]codec[.]html$",
                                "description": "Existing codec in the active draft root.",
                            },
                            "form_name": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 64,
                                "pattern": "^[A-Za-z0-9_.-]+$",
                            },
                        },
                        "required": ["codec_path", "form_name"],
                    },
                },
                "output_path": {
                    "type": "string",
                    "minLength": 12,
                    "maxLength": DRAFT_FILE_PATH_MAX_CHARS,
                    "pattern": "^(?:0|[1-9][0-9]{0,3})[.]codec[.]html$",
                    "description": "Created or replaced codec in the active draft root.",
                },
                "expected_sha256": {
                    "type": "string",
                    "pattern": "^(?:absent|[0-9a-f]{64})$",
                    "default": ABSENT_SHA256,
                    "description": (
                        "Omit only to create a target that must not exist; replacement "
                        "requires the exact current target SHA-256 from list/read."
                    ),
                },
            },
            required=["forms", "output_path"],
        ),
        _tool(
            "profile_codec_holes",
            "Read-only per-hole value evidence over stored captures that match an inline or draft-relative codec: presence, "
            "distinct counts, entropy, URL shape, markup warnings, and skipped-sample counts. Default compact output is a bounded "
            "summary, bounded generic plain-field digests with nearby literal context, and a page of shared-markup candidates; follow next_markup_offset when present. Pass fields to return only "
            "selected holes with longer head/tail values, nearby literal text, and markup shape evidence. Use it to review "
            "maximality. edit_target_summary separately lists real editable hole paths, path_kinds, and action_requirements; "
            "missing_fields are record paths, not edit targets. "
            "must_lift_shared_markup=true requires restoring common structure rather than renaming the hole. "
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
            'Call validate_draft({"artifacts": {...}}) with the exact artifacts object intended for finish. '
            'Inside each listing live check, nest next-URL proof as "pagination": '
            '{"next_url_field": "...", "target_crawler": "N.py"}; do not put either field at the '
            "live-check or tool top level. Fix every reported issue and rerun until status=ok.",
            {"artifacts": _finish_artifacts_schema()},
            required=["artifacts"],
        ),
        _tool(
            "execute_live_check",
            "Pass successful validate_draft's complete live_check_request; this check must pass for listing "
            "discovery/pagination, runtime-enriched primary content, or expect_media=true. The tool is stateless, so {} "
            "and an empty checks array are invalid and no prior validate_draft arguments are remembered. Execute the full "
            "declared check set together from the current draft against the real site and audit the "
            "produced records: non-empty required/primary fields, trusted capture timestamp, record types, "
            "stored media bytes when expect_media=true, and listing discovery/pagination flow. Repeat validate_draft and "
            "the complete check set after later changes to checked behavior or declarations.",
            {
                "checks": {
                    "type": "array",
                    "items": _live_check_schema(),
                    "minItems": 1,
                    "description": (
                        "The complete ordered LiveCheck array, wrapped as "
                        "{\"checks\": [<objects>]}. Copy validate_draft's singular "
                        "live_check_request without dropping checks."
                    ),
                }
            },
            required=["checks"],
        ),
        _tool(
            "execute_plan_check",
            "Explicitly execute every included active-plan declaration in the current draft through a bounded, rollback-only "
            "production-runtime sandbox. Pass validate_draft's complete plan_check_request after the latest plan mutation; "
            "final handoff never runs plans implicitly. Fix every issue and repeat after later plan changes.",
            {
                "plans": {
                    "type": "object",
                    "minProperties": 1,
                    "additionalProperties": _plan_declaration_schema(),
                    "description": (
                        "The complete non-empty plans mapping copied from "
                        "validate_draft.plan_check_request without dropping entries."
                    ),
                }
            },
            required=["plans"],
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


def _edit_codec_field_actions_schema() -> dict[str, object]:
    field = {
        "type": "string",
        "minLength": 1,
        "description": (
            "Exact hole path returned by profile/validation; a bare field name is valid only "
            "when it identifies exactly one hole."
        ),
    }

    def action_schema(
        action: str,
        extra_properties: dict[str, object] | None = None,
        *,
        description: str | None = None,
    ) -> dict[str, object]:
        extras = extra_properties or {}
        schema: dict[str, object] = {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "action": {"type": "string", "enum": [action]},
                "field": field,
                **extras,
            },
            "required": ["action", "field", *extras],
        }
        if description:
            schema["description"] = description
        return schema

    return {
        "type": "array",
        "minItems": 1,
        "maxItems": 64,
        "items": {
            "oneOf": [
                action_schema(
                    "rename",
                    {
                        "new_field": {
                            "type": "string",
                            "minLength": 1,
                            "pattern": "^[A-Za-z0-9_.-]+$",
                            "description": "New unique marker-safe semantic field name.",
                        }
                    },
                ),
                action_schema(
                    "opaque",
                    description="Only valid for an encodable leaf hole; use assert_scope for a scope and do not target containers.",
                ),
                action_schema(
                    "unopaque",
                    description="Only valid for an encoded opaque leaf hole; do not target scope/iter/opt/oneof containers.",
                ),
                action_schema(
                    "noextract",
                    description="Only valid for a bounded scope hole; leaf holes cannot disable extraction.",
                ),
                action_schema(
                    "volatile",
                    description="Only valid for an encodable leaf hole; do not target scope/iter/opt/oneof containers.",
                ),
                action_schema(
                    "derive_identity",
                    {
                        "source_field": {
                            **field,
                            "description": (
                                "Exact source hole path (or a globally unique field name) whose "
                                "value is proven identical to the later target in the same "
                                "executable record scope."
                            ),
                        }
                    },
                ),
                action_schema(
                    "assert_scope",
                    {
                        "assert_depth": {
                            "type": "string",
                            "enum": ["deep", "structure", "self", "none"],
                            "description": (
                                "Subtree assertion depth for a scope hole. Prefer deep/structure; "
                                "none masks the subtree and broad none scopes fail the overmask gate."
                            ),
                        }
                    },
                    description="Only valid for a scope hole.",
                ),
                action_schema(
                    "project_embedded",
                    {
                        "mode": {
                            "type": "string",
                            "enum": ["retain", "ignore"],
                            "description": (
                                "Retain only matching aligned JSON prefixes, or ignore matching prefixes."
                            ),
                        },
                        "path_prefixes": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 256,
                            },
                            "minItems": 1,
                            "maxItems": 16,
                            "uniqueItems": True,
                            "description": "Bounded prefixes from the embedded alignment paths.",
                        },
                    },
                    description=(
                        "Narrow an embedded JSON carrier to evidence-backed aligned path prefixes."
                    ),
                ),
            ]
        },
    }


def _edit_codec_contract_schema() -> dict[str, object]:
    field_name = {"type": "string", "minLength": 1}
    field_list = {
        "type": "array",
        "items": field_name,
        "uniqueItems": True,
    }
    record_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "record_type": field_name,
            "required_fields": {**field_list, "minItems": 1},
            "optional_fields": field_list,
            "key_fields": {**field_list, "minItems": 1},
        },
        "required": ["record_type", "required_fields", "key_fields"],
    }
    record_schema_choice = {
        "oneOf": [
            record_schema,
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "oneof_forms": {
                        "type": "object",
                        "minProperties": 2,
                        "propertyNames": {
                            "type": "string",
                            "minLength": 1,
                            "pattern": "^\\S(?:.*\\S)?$",
                        },
                        "additionalProperties": record_schema,
                        "description": (
                            "Map each top-level codec oneof arm name to its complete record schema."
                        ),
                    }
                },
                "required": ["oneof_forms"],
            },
        ],
        "description": (
            "Complete single-record schema, or oneof_forms matching every top-level record oneof arm."
        ),
    }
    match_mode = {
        "type": "string",
        "description": (
            "One of exact, normalized, numeric, regex, or numeric followed by a non-negative "
            "epsilon using numeric+/-N, numeric+-N, or numeric±N."
        ),
    }
    failure_action = {
        "type": "string",
        "enum": ["freeze_apex_and_request_llm_rewrite", "hold_for_human"],
    }
    nullable_non_negative_integer = {
        "anyOf": [
            {"type": "null"},
            {"type": "integer", "minimum": 0},
        ]
    }
    volatile_spec = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "type": {"type": "string", "enum": ["string", "number"]},
            "charset": {"anyOf": [{"type": "null"}, {"type": "string"}]},
            "min_len": nullable_non_negative_integer,
            "max_len": nullable_non_negative_integer,
            "digits": nullable_non_negative_integer,
            "range": {
                "anyOf": [
                    {"type": "null"},
                    {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 2,
                        "maxItems": 2,
                    },
                ]
            },
        },
    }
    properties: dict[str, object] = {
        "record_schema": record_schema_choice,
        "record_identity": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "source_url_field": field_name,
                "render_key": field_name,
                "url_to_record_cardinality": {
                    "type": "string",
                    "enum": ["one", "many", "none"],
                },
                "upsert_policy": {
                    "type": "string",
                    "enum": [
                        "replace_latest",
                        "keep_versions",
                        "merge_fields",
                        "llm_decides",
                    ],
                },
            },
        },
        "semantic_policy": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "useful_data": {**field_list, "minItems": 1},
                "noise_even_if_variable": field_list,
                "llm_decides_borderline_cases": {"type": "boolean"},
            },
            "required": ["useful_data"],
        },
        "record_asserts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "assert": {"type": "string", "enum": ["equal"]},
                    "fields": {**field_list, "minItems": 2},
                    "tol": match_mode,
                },
                "required": ["fields"],
            },
        },
        "runtime_enrichment": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "fields": {
                    **field_list,
                    "description": (
                        "Fields supplied by deterministic runtime work; source_url, form, and "
                        "underscore-prefixed names are reserved."
                    ),
                }
            },
        },
        "runtime_asserts": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "body_not_empty": {"type": "boolean"},
                "body_min_chars": {"type": "integer", "minimum": 0},
                "title_min_chars": {"type": "integer", "minimum": 0},
                "artifact_refs_must_exist": {"type": "boolean", "enum": [True]},
                "render_must_include": field_list,
            },
        },
        "failure_policy": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "on_unknown_route": failure_action,
                "on_structure_assert_fail": failure_action,
                "on_record_assert_fail": failure_action,
                "on_render_assert_fail": failure_action,
            },
        },
        "defaults": {
            "type": "object",
            "additionalProperties": True,
            "description": "Map record field names to deterministic JSON default values.",
        },
        "volatiles": {
            "type": "object",
            "additionalProperties": volatile_spec,
            "description": "Map volatile record field names to exact volatility specifications.",
        },
    }
    return {
        "type": "object",
        "additionalProperties": False,
        "minProperties": 1,
        "description": (
            "Optional section-level replacements. Each supplied section replaces that entire "
            "section and must match its schema exactly; omitted sections remain unchanged."
        ),
        "properties": properties,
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
            "expected_media_count_field": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Optional required record field containing a source-advertised "
                    "positive collection count. Requires expect_media=true; every "
                    "declared media field must contain exactly this many items."
                ),
            },
            "discovery_links": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "field": {
                            "type": "string",
                            "minLength": 1,
                            "description": "Required record field containing discovered detail URLs.",
                        },
                        "target_crawler": {"type": "string", "minLength": 1},
                        "target_page_type": {"type": "string", "minLength": 1},
                        "min_urls": {
                            "type": "integer",
                            "minimum": 1,
                            "default": 1,
                        },
                    },
                    "required": [
                        "field",
                        "target_crawler",
                        "target_page_type",
                    ],
                },
                "description": (
                    "Listing-only detail discovery declarations. Every field must also "
                    "appear in required_fields."
                ),
            },
            "inline_entity_fields": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "minItems": 1,
                "uniqueItems": True,
                "description": (
                    "Listing-only fields containing complete inline entity collections; "
                    "every item must also appear in required_fields."
                ),
            },
            "pagination": {
                "oneOf": [
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "next_url_field": {"type": "string", "minLength": 1},
                            "target_crawler": {"type": "string", "minLength": 1},
                        },
                        "required": ["next_url_field", "target_crawler"],
                    },
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "collected_count_field": {
                                "type": "string",
                                "minLength": 1,
                            },
                            "total_count_field": {
                                "type": "string",
                                "minLength": 1,
                            },
                        },
                        "required": [
                            "collected_count_field",
                            "total_count_field",
                        ],
                    },
                    {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "terminal_field": {"type": "string", "minLength": 1},
                        },
                        "required": ["terminal_field"],
                    },
                ],
                "description": (
                    "Listing-only strict pagination proof. Evidence fields must also "
                    "appear in required_fields."
                ),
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
        "allOf": [
            {
                "if": {
                    "properties": {"page_role": {"const": "listing"}},
                    "required": ["page_role"],
                },
                "then": {
                    "required": ["pagination"],
                    "anyOf": [
                        {"required": ["discovery_links"]},
                        {"required": ["inline_entity_fields"]},
                    ],
                },
                "else": {
                    "not": {
                        "anyOf": [
                            {"required": ["discovery_links"]},
                            {"required": ["inline_entity_fields"]},
                            {"required": ["pagination"]},
                        ]
                    }
                },
            }
        ],
    }


def _plan_declaration_schema() -> dict[str, object]:
    return {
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


def _active_crawl_schema() -> dict[str, object]:
    return {
        "oneOf": [
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "worthwhile": {"type": "boolean", "const": True},
                    "evidence": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": ACTIVE_CRAWL_TEXT_MAX_CHARS,
                    },
                },
                "required": ["worthwhile", "evidence"],
            },
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "worthwhile": {"type": "boolean", "const": False},
                    "reason": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": ACTIVE_CRAWL_TEXT_MAX_CHARS,
                    },
                },
                "required": ["worthwhile", "reason"],
            },
        ],
        "description": (
            "Evidence-based periodic active-crawl decision. worthwhile=true "
            "requires evidence and at least one positive-interval plan; false "
            "requires a reason and plans={}."
        ),
    }


def _finish_artifacts_schema() -> dict[str, object]:
    live_check = _live_check_schema()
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
                "additionalProperties": _plan_declaration_schema(),
                "default": {},
            },
            "active_crawl": _active_crawl_schema(),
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
        "required": [
            "scripts",
            "codecs",
            "router",
            "active_crawl",
            "live_checks",
            "knowledge",
        ],
    }


def _tool(
    name: str,
    description: str,
    properties: dict[str, object],
    *,
    required: list[str] | None = None,
    parameter_constraints: dict[str, object] | None = None,
) -> dict[str, object]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "properties": properties,
            "required": required or [],
            **(parameter_constraints or {}),
        },
    }
