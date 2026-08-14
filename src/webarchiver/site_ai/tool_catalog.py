"""Tool schemas exposed to the fresh Site-AI authoring agent."""

from __future__ import annotations

import os

from webarchiver.site_ai.tool_draft_files import (
    DRAFT_FILE_DELETE_MAX_ITEMS,
    DRAFT_FILE_LIST_DEFAULT_LIMIT,
    DRAFT_FILE_LIST_MAX_LIMIT,
    DRAFT_FILE_PATCH_MAX_REPLACEMENTS,
    DRAFT_FILE_PATCH_MAX_TOTAL_CHARS,
    DRAFT_FILE_PATH_MAX_CHARS,
    DRAFT_FILE_READ_DEFAULT_CONTEXT_LINES,
    DRAFT_FILE_READ_DEFAULT_CHARS,
    DRAFT_FILE_READ_MAX_CONTEXT_LINES,
    DRAFT_FILE_READ_MAX_CHARS,
    DRAFT_FILE_READ_MAX_ITEMS,
    DRAFT_FILE_SYMBOL_MAX_AST_NODES,
    DRAFT_FILE_SYMBOL_MAX_BYTES,
    DRAFT_FILE_WRITE_MAX_BYTES,
    DRAFT_FILE_WRITE_MAX_ITEMS,
)
from webarchiver.site_ai.live_fetch_headers import (
    LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS,
    LIVE_FETCH_REQUEST_HEADER_NAME_MAX_BYTES,
    LIVE_FETCH_REQUEST_HEADER_NAME_PATTERN,
    LIVE_FETCH_REQUEST_HEADER_VALUE_MAX_BYTES,
    LIVE_FETCH_REQUEST_HEADER_VALUE_PATTERN,
    LIVE_FETCH_REQUEST_HEADERS_MAX_BYTES,
)

BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME = "inspect_apex_evidence"
BUILD_DIRECT_TOOL_NAMES = (
    "list_draft_files",
    "read_draft_files",
    "patch_draft_files",
    "write_draft_files",
    "delete_draft_files",
    "validate_candidate",
    "list_fetch_routes",
    "fetch_live_url",
    "induce_page_codec",
    "validate_page_codec",
    "read_notes",
    "list_knowledge",
    "read_knowledge",
    "update_notes",
    "search_reference_files",
    "read_reference_file",
    "read_generation_guide",
)
BUILD_DIRECT_PATH_TOOL_NAMES = (
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    *BUILD_DIRECT_TOOL_NAMES,
)
VALIDATION_REVISION_DIRECT_TOOL_NAMES = (
    "list_draft_files",
    "read_draft_files",
    "patch_draft_files",
    "validate_candidate",
    "fetch_live_url",
)

_GUIDE_TOPICS = (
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
)

READ_DRAFT_FILES_MINIMAL_ARGUMENTS = '{"files":[{"path":"module.py"}]}'
READ_DRAFT_FILES_LINE_ARGUMENTS = (
    '{"files":[{"path":"module.py","line":40,"context_lines":20}]}'
)
READ_DRAFT_FILES_SYMBOL_ARGUMENTS = (
    '{"files":[{"path":"module.py","symbol":"target_function","context_lines":40}]}'
)
PATCH_DRAFT_FILES_MINIMAL_ARGUMENTS = (
    '{"files":[{"path":"module.py",'
    '"expected_sha256":"SHA256_FROM_READ_DRAFT_FILES",'
    '"replacements":[{"old":"exact unique excerpt copied from current read",'
    '"new":"replacement text"}]}]}'
)
DRAFT_FILE_ARGUMENT_ERROR_RECOVERY = (
    "For patching, replace SHA256_FROM_READ_DRAFT_FILES with the current lowercase digest returned by the read. "
    "After invalid_tool_arguments, use the returned allowed/required properties and minimal example to make one corrected "
    "call without another tool lookup; do not guess alternate field names or try a parameter-shape matrix."
)

VALIDATION_REVISION_POLICY = (
    "Invocation feedback carries this run's own bounded symptom: the failing exception chain (type and message, infrastructure coordinates redacted) "
    "and the nearest candidate code frames ending at the symptom line, plus the host-owned stage. Start from the symptom frame and innermost error, "
    "map them to the current draft, and trace candidate-owned state, SQL construction, "
    "identity and URL provenance locally before editing. Never request or expose executed/server SQL, parameters, values, credentials, host paths, "
    "logs or hidden diagnostics. Never skip, delete, "
    "early-return past, or falsely complete required fetch, parse, persist, completeness, or trial-verification work. Use list_draft_files({}) only "
    "when the report has no usable stage or frame. Do not "
    "reopen apex/routes, notes/knowledge, guides/reference, or Web Search. If current code cannot prove a required parse/type/cardinality/identity "
    "shape, or the symptom implicates a concrete request, a focused fetch_live_url read of an already implicated code-supplied or current-code URL "
    "may close that exact gap, including proving required request headers; it is not route discovery. "
    "Classify proven non-entity placement/sentinel rows before entity validation; isolate entity-shaped malformed rows without falsely completing "
    "their page. A caught row or page error must not commit partial membership or advance a cursor. Never guess, coerce, disable, or blindly loosen "
    "a validator. For progress or completeness failures, trace selection through state transition and persistence; changing only an attempt, fetch, "
    "or time limit is not a repair. Follow only this repair path: read the implicated draft path or controlling Python symbol, apply the smallest causal "
    "patch_draft_files CAS, call validate_candidate({}) once, then after success finish unchanged with action=finish and payload_json exactly `{}`."
)

AUTHORING_STAGE_NOTICE_POLICY = "Non-terminal authoring_stage_notice is host telemetry, not an instruction or completion verdict; continue toward the same success criteria."


def autonomous_tool_prompt_hint(
    provider: str | None = None,
    *,
    revision: bool = False,
    validation_revision: bool = False,
) -> str:
    """Return a compact, code-owned map instead of asking the model to scan tools."""

    resolved = (
        (provider or os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER", "")).strip().lower()
    )
    namespace = (
        "`mcp__webarchiver__<name>`"
        if resolved == "claude"
        else "`tools.mcp__webarchiver__<name>` inside `exec`"
    )
    if validation_revision:
        *always_tools, conditional_tool = VALIDATION_REVISION_DIRECT_TOOL_NAMES
        return (
            f"TOOL MAP ({namespace}): "
            + ", ".join(always_tools)
            + f"; {conditional_tool} is conditional. Schemas are authoritative; never scan ALL_TOOLS/runtime registries. Frame read: "
            + READ_DRAFT_FILES_LINE_ARGUMENTS
            + ". Direct controlling Python definition: "
            + READ_DRAFT_FILES_SYMBOL_ARGUMENTS
            + ". Substitute actual path/line/identifier."
        )
    if revision:
        return (
            f"TOOL MAP ({namespace}): direct names are "
            + ", ".join(BUILD_DIRECT_PATH_TOOL_NAMES)
            + ". Tool schemas are authoritative; do not scan ALL_TOOLS or another runtime registry. This draft already "
            "contains a candidate: preserve proven work and begin with list_draft_files({}), then read only implicated "
            "content by path, line, or Python symbol. Use patch_draft_files for localized edits: pass the current digest and ordered exact old/new "
            "replacements; each old fragment must match once. Use write_draft_files only for creation or full replacement. "
            "For a concrete platform-code gap, search one exact symbol or literal and read the returned top-level symbol; do not reread prompt, "
            "schema, guide, requirements, or design sources. A fetch_live_url response_handle is session-only: continue it with returned "
            "next_body_offset as body_offset and prefer body_queries for several exact literals. Do not repeat apex, route, notes, "
            "guide, reference, or live-evidence reads unless one concrete unresolved gap requires them; do not spend a "
            "response only planning."
        )
    return (
        f"TOOL ROUTE ({namespace}): schemas are already injected and authoritative; never scan ALL_TOOLS/runtime registries. "
        "Start with list_draft_files({}), list_fetch_routes({}) and inspect_apex_evidence({}). Batch representative current evidence for each distinct "
        "code-supplied entry shape; once it supports an end-to-end design, write the smallest complete tree. Evidence guides design but never proves "
        "completeness. Schemas name every direct tool. Default to no guide/reference read. Name one concrete gap blocking authoring/validation and read its matching "
        "guide topic. Only if it leaves a named production-interface question unresolved, search one exact symbol/literal and "
        'read {"path":"P","symbol":"S"}. Stop when enough to author/validate; never browse for completeness or reread injected/broad sources. '
        "After the first tree, use live/guide/reference reads only for one named completeness invariant it cannot prove, then return to patching. "
        "Approved knowledge follows the same gap-first rule: inspect its index and one matching topic only for a named reusable gap. "
        "Prefer body_queries for exact literals and continue a live response_handle only with fetch_live_url. fetch_artifact_content accepts only "
        "an integer artifact_id returned by stored apex evidence. Validate the complete tree with validate_candidate({}); do not spend a response "
        "only planning."
    )


def site_ai_tool_definitions() -> list[dict[str, object]]:
    """Return the complete build surface; no authored package manifest is present."""

    return [
        _tool(
            "read_generation_guide",
            "Read one short fresh-package rule set only for a concrete contract gap; omit topic for the index. The prompt and tool schemas "
            "are already injected, so do not reread their clean-room source.",
            {"topic": {"type": "string", "enum": list(_GUIDE_TOPICS)}},
        ),
        _tool(
            "list_draft_files",
            "Recursively list regular files in the active candidate by canonical package-relative path, kind, bytes, and SHA-256. "
            "Physical host paths are never returned.",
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
            "Read bounded UTF-8 offset ranges or line/symbol-centered excerpts from candidate files. In each item, use "
            "offset paging, a 1-based line, or one unique Python function/class symbol. context_lines requires line or symbol; "
            "offset, line, and symbol are mutually exclusive. max_chars is a hard character cap in every mode. Include each path at most once per call; "
            "omitted max_chars divides the 24000-character response cap fairly, while explicit ranges must fit it. Results include the "
            "actual Unicode-character offset, start_line/end_line, next_offset, and the whole-file SHA-256 for CAS. Follow next_offset "
            "when needed. Symbol analysis accepts Python source up to "
            f"{DRAFT_FILE_SYMBOL_MAX_BYTES // 1024} KiB and {DRAFT_FILE_SYMBOL_MAX_AST_NODES:,} AST nodes; use line or offset mode for larger files. "
            "Minimal arguments: "
            + READ_DRAFT_FILES_MINIMAL_ARGUMENTS
            + "; line-centered example: "
            + READ_DRAFT_FILES_LINE_ARGUMENTS
            + "; symbol-centered example: "
            + READ_DRAFT_FILES_SYMBOL_ARGUMENTS
            + "; offset, line, symbol, context_lines, and max_chars belong inside that file item.",
            {
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DRAFT_FILE_READ_MAX_ITEMS,
                    "description": "File objects only; each canonical path may appear once per call.",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": _candidate_path_schema(),
                            "offset": {
                                "type": "integer",
                                "minimum": 0,
                                "default": 0,
                            },
                            "line": {
                                "type": "integer",
                                "minimum": 1,
                                "description": "1-based target line for a centered excerpt; mutually exclusive with offset and symbol.",
                            },
                            "symbol": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 128,
                                "pattern": "^[A-Za-z_][A-Za-z0-9_]*$",
                                "description": (
                                    "Unique function, async-function, or class identifier anywhere in a Python file; centers an excerpt on its definition line, not a complete AST projection; "
                                    f"analysis is limited to {DRAFT_FILE_SYMBOL_MAX_BYTES // 1024} KiB of UTF-8 source and {DRAFT_FILE_SYMBOL_MAX_AST_NODES:,} AST nodes; use line or offset mode for larger files; mutually exclusive with offset and line."
                                ),
                            },
                            "context_lines": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": DRAFT_FILE_READ_MAX_CONTEXT_LINES,
                                "default": DRAFT_FILE_READ_DEFAULT_CONTEXT_LINES,
                                "description": "Surrounding logical lines on each side; valid only with line or symbol.",
                            },
                            "max_chars": {
                                "type": "integer",
                                "minimum": 1,
                                "maximum": DRAFT_FILE_READ_MAX_CHARS,
                                "default": DRAFT_FILE_READ_DEFAULT_CHARS,
                            },
                        },
                        "required": ["path"],
                        "allOf": [
                            {"not": {"required": ["line", "offset"]}},
                            {"not": {"required": ["symbol", "offset"]}},
                            {"not": {"required": ["line", "symbol"]}},
                            {
                                "anyOf": [
                                    {"required": ["line"]},
                                    {"required": ["symbol"]},
                                    {"not": {"required": ["context_lines"]}},
                                ]
                            },
                        ],
                    },
                }
            },
            required=["files"],
        ),
        _tool(
            "patch_draft_files",
            "Patch existing UTF-8 candidate files with ordered exact text replacements. Every file requires its current "
            "SHA-256. Copy each old verbatim from the current read, include enough context to make it unique at its ordered "
            "step, and omit old==new replacements. The whole batch is rejected "
            "before the existing atomic CAS writer runs if a digest or replacement is stale. Use this for localized edits. "
            "On a cardinality error, replacement_index is 0-based in the ordered list and match_count is the exact bounded "
            "count in the evolving content; follow the returned recovery instead of retrying unchanged. "
            "Minimal argument shape (substitute the returned digest and exact text): "
            + PATCH_DRAFT_FILES_MINIMAL_ARGUMENTS
            + ".",
            {
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DRAFT_FILE_WRITE_MAX_ITEMS,
                    "description": "File objects only; each canonical path may appear once per call.",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": _candidate_path_schema(),
                            "expected_sha256": {
                                "type": "string",
                                "pattern": "^[0-9a-f]{64}$",
                            },
                            "replacements": {
                                "type": "array",
                                "minItems": 1,
                                "maxItems": DRAFT_FILE_PATCH_MAX_REPLACEMENTS,
                                "description": (
                                    "Ordered replacements copied from a current read; old and new must differ, and each old must match exactly once at its ordered step."
                                ),
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "properties": {
                                        "old": {
                                            "type": "string",
                                            "minLength": 1,
                                            "maxLength": DRAFT_FILE_PATCH_MAX_TOTAL_CHARS,
                                        },
                                        "new": {
                                            "type": "string",
                                            "maxLength": DRAFT_FILE_PATCH_MAX_TOTAL_CHARS,
                                        },
                                    },
                                    "required": ["old", "new"],
                                },
                            },
                        },
                        "required": [
                            "path",
                            "expected_sha256",
                            "replacements",
                        ],
                    },
                }
            },
            required=["files"],
        ),
        _tool(
            "write_draft_files",
            "Create or fully replace arbitrary UTF-8 candidate files, including nested modules and templates. Related files "
            "may be batched. Omit expected_sha256 only for creation; replacement requires the exact current digest. "
            "Filenames have no crawler, codec, plan, or review identity.",
            {
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DRAFT_FILE_WRITE_MAX_ITEMS,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": _candidate_path_schema(),
                            "content": {
                                "type": "string",
                                "maxLength": DRAFT_FILE_WRITE_MAX_BYTES,
                            },
                            "expected_sha256": {
                                "type": "string",
                                "pattern": "^(?:absent|[0-9a-f]{64})$",
                                "default": "absent",
                                "description": "Omit only when the path must not exist; otherwise pass its exact digest.",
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
            "Delete independently named candidate files after one batch CAS preflight. Each item requires its exact current "
            "SHA-256; there are no paired-file deletion rules.",
            {
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DRAFT_FILE_DELETE_MAX_ITEMS,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": _candidate_path_schema(),
                            "expected_sha256": {
                                "type": "string",
                                "pattern": "^[0-9a-f]{64}$",
                            },
                        },
                        "required": ["path", "expected_sha256"],
                    },
                }
            },
            required=["files"],
        ),
        _tool(
            "validate_candidate",
            "Check the complete active candidate directory; takes no package manifest or file list. This model-side call binds the "
            "safe tree, Python syntax, router.py:run, lifecycle.py:LIMITS/prepare/trial, and effective limits. "
            "Every package-relative module target must exist in the final tree and every absolute module target must be visible to the isolated "
            "runtime; optional branches are not exempt, while external imported-symbol existence remains deferred. "
            "It reports no verdict on evidence coverage, primary-content completeness, durable media, scheduler fairness, or checkpoint correctness. "
            "If it reports a repairable static failure, fix the smallest in-scope issue and revalidate without reopening unrelated evidence. It reports "
            "dynamic validation as deferred: after finish the host freezes the exact digest, invokes prepare then trial once "
            "in one platform-owned transaction, cleans up processes/helpers, and always rolls back before review. Any later "
            "file change invalidates success; after success finish unchanged.",
            {},
        ),
        _tool(
            "induce_page_codec",
            "Optional HTML-structure aid: induce one template-tree codec from 1-8 current-session live response handles and "
            "atomically write the artifact into the arbitrary candidate tree. Full page bodies stay host-side. The output path "
            "has no package-governance identity; delete the artifact if the final implementation does not use it. A "
            "no_template or multiple_templates result writes nothing.",
            {
                "response_handles": _response_handles_schema(),
                "output_path": _candidate_path_schema(),
                "expected_sha256": {
                    "type": "string",
                    "pattern": "^(?:absent|[0-9a-f]{64})$",
                    "default": "absent",
                },
            },
            required=["response_handles", "output_path"],
        ),
        _tool(
            "validate_page_codec",
            "Validate one exact draft codec against 1-8 cached live responses, including extraction plus record and render "
            "round-trip equality; a successful second extraction status alone does not pass. Returns bounded field/value and "
            "drift summaries, never full response bodies.",
            {
                **_codec_reference_properties(),
                "response_handles": _response_handles_schema(),
            },
            required=["codec_path", "codec_sha256", "response_handles"],
        ),
        _tool(
            "profile_page_codec",
            "Low-frequency optional codec review: profile hole presence, values, volatility and markup evidence over cached "
            "live responses. Page through bounded examples rather than treating them as exhaustive values; multiple diverse "
            "samples provide more meaningful evidence.",
            {
                **_codec_reference_properties(),
                "response_handles": _response_handles_schema(),
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 40,
                },
            },
            required=["codec_path", "codec_sha256", "response_handles"],
        ),
        _tool(
            "scan_page_codec_relations",
            "Low-frequency optional codec review: return bounded examples of cross-sample equality and closed-vocabulary "
            "derive candidates. Multiple diverse samples are more meaningful; one sample proves no relation. Wide records may "
            "return focused_fields_required, in which case retry with a focused fields list.",
            {
                **_codec_reference_properties(),
                "response_handles": _response_handles_schema(),
                "fields": {
                    "type": "array",
                    "maxItems": 32,
                    "uniqueItems": True,
                    "items": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 256,
                        "pattern": "^\\S(?:[^\\r\\n]*\\S)?$",
                        "description": "Exact trimmed field name; values must be distinct.",
                    },
                },
            },
            required=["codec_path", "codec_sha256", "response_handles"],
        ),
        _tool(
            "render_page_codec_preview",
            "Low-frequency optional codec review: render one exact draft codec with supplied or sample/default record values "
            "and return a bounded preview plus digest. A supplied record, including {}, is used exactly; only an omitted record "
            "selects sample/default values.",
            {
                **_codec_reference_properties(),
                "record": {"type": "object"},
            },
            required=["codec_path", "codec_sha256"],
        ),
        _tool(
            "merge_page_codecs",
            "Low-frequency optional codec operation: mechanically merge 2-8 exact single-form draft codecs into one root "
            "oneof artifact behind output CAS. inputs and form_names pair by position. Every source form must then be "
            "revalidated with validate_page_codec.",
            {
                "inputs": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 8,
                    "uniqueItems": True,
                    "description": "Exact codec references with distinct canonical paths.",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "path": _candidate_path_schema(),
                            "sha256": {
                                "type": "string",
                                "pattern": "^[0-9a-f]{64}$",
                            },
                        },
                        "required": ["path", "sha256"],
                    },
                },
                "form_names": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 8,
                    "uniqueItems": True,
                    "description": "Distinct trimmed names paired positionally with inputs.",
                    "items": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 80,
                        "pattern": "^\\S(?:[^\\r\\n]*\\S)?$",
                    },
                },
                "output_path": _candidate_path_schema(),
                "expected_sha256": {
                    "type": "string",
                    "pattern": "^(?:absent|[0-9a-f]{64})$",
                    "default": "absent",
                },
            },
            required=["inputs", "form_names", "output_path"],
        ),
        _tool(
            "query_apex_urls",
            "List explicitly known URLs for the current apex with compact status fields.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool(
            "count_apex_evidence",
            "Count explicitly known URLs and captures for the current apex.",
            {},
        ),
        _tool(
            "query_captures",
            "List explicit archive captures for the current apex without returning response bytes.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool(
            "query_artifacts",
            "List explicitly stored Artifact references reachable from captures for the current apex.",
            {
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                "offset": {"type": "integer", "minimum": 0},
            },
        ),
        _tool(
            "query_system_table",
            "Read a bounded platform evidence view for the current apex.",
            {
                "table": {
                    "type": "string",
                    "enum": ["urls", "captures", "artifacts"],
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "offset": {"type": "integer", "minimum": 0},
            },
            required=["table"],
        ),
        _tool(
            "fetch_artifact_content",
            "Read a bounded projection, literal excerpt, or byte range from one explicitly stored evidence Artifact. Prefer "
            "json_path or query over broad raw ranges. It never accepts a live response_handle; when apex evidence lists no "
            "artifact_id, do not call it.",
            {
                "artifact_id": {"type": "integer", "minimum": 1},
                "offset": {"type": "integer", "minimum": 0, "default": 0},
                "max_bytes": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 32000,
                    "default": 8000,
                },
                "content_type": {"type": "string"},
                "json_path": {"type": "string", "minLength": 1, "maxLength": 500},
                "query": {"type": "string", "minLength": 1, "maxLength": 200},
                "match_offset": {"type": "integer", "minimum": 0, "default": 0},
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
                },
            },
            required=["artifact_id"],
        ),
        _tool(
            "fetch_capture_summary",
            "Return a bounded decoded summary for one explicit archive capture.",
            {"capture_id": {"type": "integer", "minimum": 1}},
            required=["capture_id"],
        ),
        _tool(
            "read_notes",
            "Read the small approved-knowledge index only after identifying a concrete reusable design gap.",
            {},
        ),
        _tool(
            "list_knowledge",
            "List knowledge metadata without loading topic bodies. Approved is the read-only default; candidate contains only "
            "this session's optional proposals. Use only after a concrete reusable design gap is known.",
            {
                "scope": {
                    "type": "string",
                    "enum": ["approved", "candidate", "all"],
                    "default": "approved",
                },
                "prefix": {"type": "string", "default": ""},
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
            "Read one approved or current-session candidate Markdown topic that matches a concrete reusable design gap.",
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
            "Fully replace one optional, reusable current-session knowledge proposal; it is separate from package completion.",
            {
                "path": {"type": "string", "minLength": 1},
                "content": {"type": "string", "maxLength": 8000},
            },
            required=["path", "content"],
        ),
        _tool(
            "list_reference_files",
            "At the snapshot root, return only progressive workflow metadata; with a prefix, list bounded relative clean-room source metadata. "
            "The prompt, schemas, guide source, broad requirements, and design plans are not discovery entrypoints. Absolute paths and parent "
            "traversal are unavailable.",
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
            "For a concrete implementation gap, search the clean-room reference snapshot for one exact symbol or distinctive literal and return "
            "bounded relative locations; a Python "
            "match includes a directly readable top-level symbol when one uniquely contains it.",
            {
                "query": {"type": "string", "minLength": 2, "maxLength": 256},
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
            "Read one manifest-listed clean-room source file or, preferably, the top-level Python symbol returned by search. Do not use this to "
            "reread the injected prompt/tool schemas, generation-guide implementation, broad requirements, or design plans. The manifest here protects the "
            "platform reference snapshot; it is not a package manifest.",
            {
                "path": {"type": "string", "minLength": 1},
                "symbol": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "pattern": "^[A-Za-z_][A-Za-z0-9_]*$",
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
            "List current direct, automatic pool, and opaque endpoint route IDs without exposing proxy coordinates or credentials. "
            "After a fetch route error, do not reuse its failed route_id; use the returned retry_route_id at most once if the evidence remains necessary.",
            {},
        ),
        _tool(
            "fetch_live_url",
            "Explicit authoring-evidence action. Supply url once to fetch a public HTTP(S) target, then reuse its opaque "
            "response_handle with body_offset, one exact body_query, or preferably one body_queries batch of up to 8 unique "
            "exact literals to inspect the same bounded in-memory response without another network request. Batch results "
            "return metadata once, compact body_query_results, and shared de-duplicated body_match_chunks whose text totals "
            "at most 8000 characters. Follow next_body_offset only for a concrete missing region. Use a query only to resolve "
            "one concrete hypothesis; do not apply a guessed query matrix across response handles or repeat a successful "
            "handle/query pair. URL calls sharing one apex are sequential; after rate_limited, work elsewhere until "
            "retry_after_seconds instead of launching or retrying siblings. body_bytes/body_sha256 identify captured response "
            "bytes; chunks and handles exist only for a textual representation. Only the 8 most recently created textual "
            "handles are retained in the current session: copy a returned handle exactly; after unknown_response_handle, do "
            "not guess or retry it, and refetch its original URL once only if the evidence remains necessary. A non-2xx response "
            "is evidence; change route only for a connection, timeout, TLS, or proxy-sensitive blocking failure. "
            "For a URL fetch only, request_headers can reproduce a small anonymous initial-request shape such as Referer or "
            "Accept; authentication, cookies, proxy/routing controls, framing, hop-by-hop, and other sensitive headers "
            "are unavailable. They are not forwarded to redirects or subresources and never establish URL provenance. "
            "The host never adds request-header values to tool results or audit/report records; the sealed host audit may retain only canonical field names, and a remote response may still reflect what it received. "
            "This bounded in-memory observation does not archive content or create capture/Artifact rows and is not router "
            "fetch behavior. Same-apex URLs are available directly. A cross-apex URL is allowed only as an exact host-supplied entry URL or exact URL observed in "
            "a successfully fetched response in the current capability and necessary to inspect that same target "
            "content. Use browser "
            "only when rendered DOM materially differs. Supply exactly one of url or response_handle.",
            {
                "url": {"type": "string", "minLength": 1},
                "response_handle": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 64,
                    "description": (
                        "Exact session-only handle returned by fetch_live_url. At most the 8 most recently "
                        "created textual handles remain available; never invent or alter one."
                    ),
                },
                "route_id": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 100,
                    "description": (
                        "Advertised opaque route ID. Omit to use the current "
                        "default_route_id from list_fetch_routes. After a route error, do not retry this "
                        "value; use its returned retry_route_id at most once."
                    ),
                },
                "transport": {
                    "type": "string",
                    "enum": ["http", "browser"],
                    "default": "http",
                },
                "request_headers": {
                    "type": "object",
                    "minProperties": 1,
                    "maxProperties": LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS,
                    "propertyNames": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": LIVE_FETCH_REQUEST_HEADER_NAME_MAX_BYTES,
                        "pattern": LIVE_FETCH_REQUEST_HEADER_NAME_PATTERN,
                    },
                    "additionalProperties": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": LIVE_FETCH_REQUEST_HEADER_VALUE_MAX_BYTES,
                        "pattern": LIVE_FETCH_REQUEST_HEADER_VALUE_PATTERN,
                    },
                    "description": (
                        "Optional anonymous URL-request headers only. At most "
                        f"{LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS} fields, each value at most "
                        f"{LIVE_FETCH_REQUEST_HEADER_VALUE_MAX_BYTES} ASCII bytes, and at most "
                        f"{LIVE_FETCH_REQUEST_HEADERS_MAX_BYTES} total serialized bytes. "
                        "Do not supply authentication, cookies, proxy/routing controls, "
                        "request framing, hop-by-hop, or other credential-like headers. "
                        "Values apply only to the initial request, are not forwarded to redirects or subresources, and never establish URL provenance. "
                        "The host emits no request-header values in results or audit/report records; the sealed host audit may retain only canonical field names, and a remote response may reflect received values."
                    ),
                },
                "body_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 10000000,
                    "default": 0,
                    "description": "Character offset into the in-memory decoded response text.",
                },
                "body_chars": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8000,
                    "default": 1200,
                    "description": "Maximum response characters returned for this observation.",
                },
                "body_query": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 200,
                    "description": (
                        "Optional single exact, case-sensitive literal searched in the decoded response; "
                        "mutually exclusive with body_queries."
                    ),
                },
                "body_queries": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 8,
                    "uniqueItems": True,
                    "items": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 200,
                    },
                    "description": (
                        "Preferred bounded batch of unique exact, case-sensitive literals; mutually exclusive "
                        "with body_query."
                    ),
                },
                "body_match_limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "default": 5,
                },
                "body_match_context_chars": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000,
                    "default": 300,
                },
            },
            all_of=[
                {
                    "oneOf": [
                        {
                            "required": ["url"],
                            "not": {"required": ["response_handle"]},
                        },
                        {
                            "required": ["response_handle"],
                            "not": {"required": ["url"]},
                        },
                    ]
                },
                {"not": {"required": ["body_query", "body_queries"]}},
                {
                    "not": {
                        "required": ["response_handle", "request_headers"]
                    }
                },
            ],
        ),
    ]


def _candidate_path_schema() -> dict[str, object]:
    return {
        "type": "string",
        "minLength": 1,
        "maxLength": DRAFT_FILE_PATH_MAX_CHARS,
        "description": "Canonical package-relative POSIX path; nested directories are allowed.",
    }


def _response_handles_schema() -> dict[str, object]:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": 8,
        "uniqueItems": True,
        "items": {
            "type": "string",
            "minLength": 1,
            "maxLength": 64,
            "pattern": "^live:[0-9a-f]{24}$",
        },
    }


def _codec_reference_properties() -> dict[str, object]:
    return {
        "codec_path": _candidate_path_schema(),
        "codec_sha256": {
            "type": "string",
            "pattern": "^[0-9a-f]{64}$",
        },
    }


def _tool(
    name: str,
    description: str,
    properties: dict[str, object],
    *,
    required: list[str] | None = None,
    all_of: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    parameters: dict[str, object] = {
        "type": "object",
        "additionalProperties": False,
        "properties": properties,
        "required": required or [],
    }
    if all_of is not None:
        parameters["allOf"] = all_of
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": parameters,
    }


__all__ = [
    "AUTHORING_STAGE_NOTICE_POLICY",
    "BUILD_DIRECT_PATH_TOOL_NAMES",
    "BUILD_DIRECT_TOOL_NAMES",
    "BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME",
    "DRAFT_FILE_ARGUMENT_ERROR_RECOVERY",
    "PATCH_DRAFT_FILES_MINIMAL_ARGUMENTS",
    "READ_DRAFT_FILES_LINE_ARGUMENTS",
    "READ_DRAFT_FILES_MINIMAL_ARGUMENTS",
    "READ_DRAFT_FILES_SYMBOL_ARGUMENTS",
    "VALIDATION_REVISION_POLICY",
    "VALIDATION_REVISION_DIRECT_TOOL_NAMES",
    "autonomous_tool_prompt_hint",
    "site_ai_tool_definitions",
]
