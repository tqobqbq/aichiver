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
    "patch_draft_files",
    "write_draft_files",
    "delete_draft_files",
    "validate_candidate",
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
)
BUILD_DIRECT_PATH_TOOL_NAMES = (
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    *BUILD_DIRECT_TOOL_NAMES,
)

_GUIDE_TOPICS = (
    "index",
    "package",
    "lifecycle",
    "data",
    "content",
    "recurrence",
    "evidence",
    "knowledge",
    "validate",
    "finish",
)


def autonomous_tool_prompt_hint(
    provider: str | None = None,
    *,
    revision: bool = False,
) -> str:
    """Return a compact, code-owned map instead of asking the model to scan tools."""

    resolved = (
        provider or os.environ.get("WEBARCHIVER_LLM_CLI_PROVIDER", "")
    ).strip().lower()
    namespace = (
        "`mcp__webarchiver__<name>`"
        if resolved == "claude"
        else "`tools.mcp__webarchiver__<name>` inside `exec`"
    )
    if revision:
        return (
            f"TOOL MAP ({namespace}): direct names are "
            + ", ".join(BUILD_DIRECT_PATH_TOOL_NAMES)
            + ". Tool schemas are authoritative; do not scan ALL_TOOLS or another runtime registry. This draft already "
            "contains a candidate: preserve proven work and begin with list_draft_files({}), then read only implicated "
            'content with read_draft_files({"files":[{"path":"P","offset":0,"max_chars":24000}]}). Each path appears '
            "once per call, each range and the whole call return at most 24000 actual characters; follow returned next_offset "
            "in a later call. Use patch_draft_files for localized edits: pass the current digest and ordered exact old/new "
            "replacements; each old fragment must match once. Use write_draft_files only for creation or full replacement. "
            "read_reference_file accepts path plus symbol or "
            "offset/max_chars, never line fields. A fetch_live_url response_handle is session-only: continue it with returned "
            "next_body_offset as body_offset, body_chars<=8000, and match context<=1000. Do not repeat apex, route, notes, "
            "guide, reference, or live-evidence reads unless one concrete unresolved gap requires them; do not spend a "
            "response only planning."
        )
    return (
        f"TOOL MAP ({namespace}): exact zero-argument calls are "
        "inspect_apex_evidence({}), list_fetch_routes({}), read_notes({}), "
        "list_draft_files({}), "
        "list_reference_files({}), read_generation_guide({}), and validate_candidate({}). "
        "Guide topics are "
        + ", ".join(_GUIDE_TOPICS)
        + ". All direct names: "
        + ", ".join(BUILD_DIRECT_PATH_TOOL_NAMES)
        + ". Tool schemas are authoritative; use the map in an evidence-driven order without scanning ALL_TOOLS "
        "or another runtime registry. Begin immediately with one real tool batch for apex evidence, routes, notes, the "
        "current draft listing, and the guide index; do not spend a response only planning."
    )


def site_ai_tool_definitions() -> list[dict[str, object]]:
    """Return the complete build surface; no authored manifest is present."""

    return [
        _tool(
            "read_generation_guide",
            "Read one short fresh-package rule set only when it resolves a current uncertainty; omit topic for the index.",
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
            "Read bounded UTF-8 ranges from any regular candidate file. Include each path at most once per call; each range "
            "and all returned chunks total at most 24000 actual characters. Follow next_offset in a later call when "
            "needed. Use the returned SHA-256 for a replacement or deletion.",
            {
                "files": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": DRAFT_FILE_READ_MAX_ITEMS,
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
            "patch_draft_files",
            "Patch existing UTF-8 candidate files with ordered exact text replacements. Every file requires its current "
            "SHA-256, and each old fragment must occur exactly once in the evolving content. The whole batch is rejected "
            "before the existing atomic CAS writer runs if a digest or replacement is stale. Use this for localized edits.",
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
                            "expected_sha256": {
                                "type": "string",
                                "pattern": "^[0-9a-f]{64}$",
                            },
                            "replacements": {
                                "type": "array",
                                "minItems": 1,
                                "maxItems": DRAFT_FILE_PATCH_MAX_REPLACEMENTS,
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
            "Check the complete active candidate directory; takes no manifest or file list. This model-side call binds the "
            "safe tree, Python syntax, router.py:run, lifecycle.py:LIMITS/prepare/trial, and effective limits. It reports "
            "no verdict on evidence coverage, primary-content completeness, durable media, scheduler fairness, or checkpoint "
            "correctness; re-audit those semantics before finish. It reports "
            "dynamic validation as deferred: after finish the host freezes the exact digest, invokes prepare then trial once "
            "in one platform-owned transaction, cleans up processes/helpers, and always rolls back before review. Any later "
            "file change invalidates the static result.",
            {},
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
            "json_path or query over broad raw ranges.",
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
            "Read the small approved-knowledge index.",
            {},
        ),
        _tool(
            "list_knowledge",
            "List knowledge metadata without loading topic bodies. Approved is the read-only default; candidate contains only "
            "this session's optional proposals.",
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
            "Read one relevant approved or current-session candidate Markdown topic with pagination.",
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
            "List bounded relative metadata from the clean-room production-source snapshot. Absolute paths and parent "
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
            "Search the clean-room reference snapshot for one exact literal and return bounded relative locations.",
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
            "Read one manifest-listed clean-room source file or top-level Python symbol. The manifest here protects the "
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
            "List direct, automatic pool, and opaque endpoint route IDs without exposing proxy coordinates or credentials.",
            {},
        ),
        _tool(
            "fetch_live_url",
            "Explicit authoring-evidence action. Supply url once to fetch a public HTTP(S) target, then reuse its opaque "
            "response_handle with body_offset or exact body_query to inspect the same bounded in-memory response without "
            "another network request. Follow next_body_offset only for a concrete missing region. Handles are session-only; "
            "this bounded in-memory observation does not archive content or create capture/Artifact rows and is not router "
            "fetch behavior. Cross-origin APIs/media are allowed; use browser "
            "only when rendered DOM materially differs. Supply exactly one of url or response_handle.",
            {
                "url": {"type": "string", "minLength": 1},
                "response_handle": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 64,
                },
                "route_id": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 100,
                    "default": "pool:auto",
                },
                "transport": {
                    "type": "string",
                    "enum": ["http", "browser"],
                    "default": "http",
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
                    "description": "Optional exact, case-sensitive literal searched in the decoded response.",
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
        ),
    ]


def _candidate_path_schema() -> dict[str, object]:
    return {
        "type": "string",
        "minLength": 1,
        "maxLength": DRAFT_FILE_PATH_MAX_CHARS,
        "description": "Canonical package-relative POSIX path; nested directories are allowed.",
    }


def _tool(
    name: str,
    description: str,
    properties: dict[str, object],
    *,
    required: list[str] | None = None,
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
        },
    }


__all__ = [
    "BUILD_DIRECT_PATH_TOOL_NAMES",
    "BUILD_DIRECT_TOOL_NAMES",
    "BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME",
    "autonomous_tool_prompt_hint",
    "site_ai_tool_definitions",
]
