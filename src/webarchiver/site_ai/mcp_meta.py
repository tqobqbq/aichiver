"""Progressive-disclosure MCP tools over the full site-AI tool surface.

One ``build`` context spans exploration, knowledge, authoring, and final draft
validation. Less frequent capabilities remain discoverable through the three
meta-tools. Pure logic; the stdio transport lives in
:mod:`webarchiver.site_ai.mcp_server`.
"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JsonSchemaValidationError

from webarchiver.site_ai.tool_catalog import (
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    site_ai_tool_definitions,
)
from webarchiver.site_ai.tools import (
    BUILD_PHASE_GUIDE_TOPICS,
    SiteAiToolContext,
    build_site_ai_tool_executor,
    generation_guide_phase_error,
    phase_blocked_error,
    tool_available_in_phase,
    write_capture_evidence,
)


META_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_tools",
        "description": "Escape hatch: list low-frequency tools only for one named capability absent from the direct path.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {}},
    },
    {
        "name": "describe_tool",
        "description": "Escape hatch: describe one already-named low-frequency tool, never a direct-path tool.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
        },
    },
    {
        "name": "call_tool",
        "description": "Escape hatch: invoke one already-named low-frequency tool; call direct-path tools directly.",
        "inputSchema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}},
            "required": ["name"],
        },
    },
]

BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION: dict[str, Any] = {
    "name": BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    "description": (
        "Inspect current apex evidence: counts, compact captures, and conservative same-structure "
        "HTML groups. Induction needs at least two different capture IDs from one group."
    ),
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    },
}

_CAPTURE_SUMMARY_LIMIT = 10
_CAPTURE_URL_CHARS = 300
_CAPTURE_CONTENT_TYPE_CHARS = 100
_HTML_EVIDENCE_LIMIT = 10

_BUILD_DIRECT_DESCRIPTIONS = {
    "list_draft_files": (
        "List active draft package files with relative names, kinds, sizes, and hashes; host paths are never returned."
    ),
    "read_draft_files": (
        "Read bounded UTF-8 ranges with files:[{path,offset?,max_chars?}] and obtain hashes for guarded replacement."
    ),
    "write_draft_files": (
        "Create generated Python files by omitting expected_sha256; replacements require the exact current compare-and-swap hash."
    ),
    "delete_draft_files": (
        "Delete generated root package files with exact current hashes; delete an existing same-number crawler/codec pair "
        "together, while orphans, router.py, and plans.py may be deleted alone. Every failure leaves the batch intact."
    ),
    "list_fetch_routes": (
        "List safe routes and the evidence-backed recommended route for a one-URL connectivity probe."
    ),
    "fetch_live_url": (
        "Fetch and persist one URL through a listed route; the result reports its transport. "
        "Representative success can support route reuse."
    ),
    "fetch_capture_summary": "Read compact structured links, API/media hints, metadata, and embedded-state summaries for one capture.",
    "fetch_artifact_content": (
        "Requires artifact_id (not capture_id or URL). Project structured JSON/state values by a summary schema path "
        "when possible; otherwise read one small non-overlapping raw artifact range or bounded literal excerpt only "
        "when compact evidence is insufficient."
    ),
    "read_notes": "Read local assets and the frozen-approved reusable knowledge entrypoint.",
    "list_knowledge": "List one approved topic directory or this session's changed candidates without loading contents.",
    "read_knowledge": "Read one approved topic or candidate changed this session with pagination.",
    "update_notes": "Replace one explicitly categorized current-apex candidate with reusable, de-noised cross-site or site-type principles.",
    "list_reference_files": (
        "List compact clean-room production-source entrypoints or targeted file metadata without enumerating the tree."
    ),
    "search_reference_files": (
        "Find one exact literal in the complete clean-room production-source snapshot; returns only relative locations."
    ),
    "read_reference_file": (
        "Read one manifest-listed production-source file with path and optional top-level Python symbol, offset, and "
        "max_chars."
    ),
    "read_generation_guide": (
        "Read one relevant rule topic on demand; omit topic for the index. "
        "crawler aliases package, maximal_templates aliases codec, and validation aliases finish."
    ),
    "induce_page_codec": (
        "Create one mechanical codec draft from at least two different capture IDs in one exposed "
        "same-structure group; prefer recommended capture IDs from different URL instances; mixed groups are rejected. "
        "Set overwrite=true to replace that same codec when stronger samples for its route/schema arrive; do not allocate "
        "a new crawler/codec pair for query or fragment variants."
    ),
    "merge_page_codecs": (
        "Atomically merge validated single-form draft codecs for incompatible structures sharing one route shape. Pass "
        "ordered forms entries with codec_path/form_name, output_path, and output expected_sha256 (absent only to create); "
        "order is match priority. No codec text is exposed; validate the output on every form."
    ),
    "profile_codec_holes": (
        "Inspect compact per-record-field evidence plus edit_target_summary with real paths, kinds, and action requirements."
    ),
    "scan_codec_relations": "Inspect paged or field-focused verified cross-field relations for a draft codec.",
    "canonicalize_codec": "Atomically normalize one draft codec's syntax before running full validation.",
    "edit_codec_contract": (
        "Atomically edit top-level page_type, contract:{record_schema:{...},runtime_enrichment:{fields:[...]}}, "
        "hole visibility/names, embedded projection with path_prefixes, and exact equal derives; prefer this over "
        "hand-editing codec config."
    ),
    "validate_codec": (
        "Validate round trip and shared-markup maximality on selected captures. A codec induced in this session must "
        "include an unused same-structure entity holdout; success certifies only its current codec/evidence digests, so "
        "later induction, merge, or edit requires validation again. Use returned "
        "live_contract.record_types/fields verbatim for flat live-check declarations, following "
        "next_offset with contract_offset when the compact contract is paged."
    ),
    "validate_draft": (
        'Run final package validation as validate_draft({"artifacts": {...}}). Each listing live check nests next-URL '
        'proof as "pagination":{"next_url_field":"...","target_crawler":"N.py"}; neither pagination field is '
        "valid at the live-check or tool top level. scripts/codecs are filename-string arrays; "
        "live_checks is non-empty; active_crawl is a strict true/evidence or false/reason decision consistent with plans; "
        "plans maps plans.py:function to null, an interval, or a bounded declaration. Repair every issue; the result "
        "includes the complete live_check_request for conditional real-site execution."
    ),
    "execute_live_check": (
        "Stateless: pass the complete non-empty {checks: [LiveCheck, ...]} request returned by successful validate_draft. "
        "It must pass when checks cover listing discovery/pagination, runtime-enriched primary content, or expect_media=true, "
        "and must be repeated after later changes to checked behavior or declarations."
    ),
    "execute_plan_check": (
        "Explicit and rollback-only: when plans are included, pass the complete non-empty plans mapping returned in "
        "validate_draft.plan_check_request after the latest plan mutation. Failure reports include only allowlisted "
        "failure_phase and execution_error_kind plus progress counts. Final handoff never executes plans implicitly."
    ),
}


def _one_line(text: str) -> str:
    stripped = str(text or "").strip()
    return stripped.splitlines()[0][:200] if stripped else ""


def _schema_error_sort_key(error: JsonSchemaValidationError) -> tuple[tuple[str, ...], tuple[str, ...]]:
    return (
        tuple(str(part) for part in error.absolute_path),
        tuple(str(part) for part in error.absolute_schema_path),
    )


def _schema_error_path(error: JsonSchemaValidationError) -> str:
    path = "$"
    for part in error.absolute_path:
        if isinstance(part, int):
            path += f"[{part}]"
            continue
        text = str(part)
        path += f".{text}" if text.isidentifier() else ".*"
    return path


def _schema_property_name(value: object) -> str:
    text = str(value)
    return text if len(text) <= 64 else text[:61] + "..."


def _missing_required_property(error: JsonSchemaValidationError) -> str | None:
    required = error.validator_value
    instance = error.instance
    if isinstance(required, list) and isinstance(instance, dict):
        missing = next((name for name in required if name not in instance), None)
        if isinstance(missing, str):
            return missing
    return None


def _schema_error_reason(error: JsonSchemaValidationError) -> str:
    validator = str(error.validator or "schema")
    if validator == "required":
        missing = _missing_required_property(error)
        if missing is not None:
            return f"missing required property {_schema_property_name(missing)!r}"
        return "is missing a required property"
    if validator == "additionalProperties":
        instance = error.instance
        properties = error.schema.get("properties", {})
        if isinstance(instance, dict) and isinstance(properties, dict):
            unknown = sorted(
                _schema_property_name(name)
                for name in set(instance) - set(properties)
            )
            if unknown:
                rendered = ", ".join(repr(name) for name in unknown[:3])
                suffix = ", ..." if len(unknown) > 3 else ""
                noun = "property" if len(unknown) == 1 else "properties"
                return f"undeclared {noun} {rendered}{suffix}"
        return "contains undeclared properties"
    if validator == "type":
        expected = error.validator_value
        if isinstance(expected, str):
            return f"must be a JSON {expected}"
        return "has the wrong JSON type"
    if validator == "enum":
        values = error.validator_value
        if isinstance(values, (list, tuple)):
            bounded = list(values[:12])
            rendered = json.dumps(
                bounded,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            suffix = " (additional values omitted)" if len(values) > 12 else ""
            return f"must be one of {rendered}{suffix}"
        return "must use a schema-declared value"
    if validator == "oneOf":
        return "must match exactly one declared shape"
    if validator == "anyOf":
        branches = error.validator_value
        if isinstance(branches, list):
            options = [
                branch["required"][0]
                for branch in branches
                if isinstance(branch, dict)
                and isinstance(branch.get("required"), list)
                and len(branch["required"]) == 1
                and isinstance(branch["required"][0], str)
            ]
            if options and len(options) == len(branches):
                rendered = ", ".join(repr(option) for option in options)
                return f"requires one of {rendered}"
        return "must match one declared shape"
    if validator == "minItems":
        return f"must contain at least {int(error.validator_value)} item(s)"
    if validator == "maxItems":
        return f"must contain at most {int(error.validator_value)} item(s)"
    if validator == "minProperties":
        return f"must contain at least {int(error.validator_value)} property"
    if validator == "uniqueItems":
        return "must not contain duplicate items"
    if validator in {"minLength", "pattern", "minimum", "maximum"}:
        return f"violates the declared {validator} constraint"
    return f"violates the declared {validator} constraint"


def _oneof_action_errors(
    error: JsonSchemaValidationError,
) -> list[JsonSchemaValidationError]:
    if error.validator != "oneOf" or not error.context:
        return []
    instance = error.instance
    branches = error.schema.get("oneOf")
    if not isinstance(instance, dict) or not isinstance(branches, list):
        return []

    action = instance.get("action")
    matching_branch: int | None = None
    if isinstance(action, str):
        for index, branch in enumerate(branches):
            properties = branch.get("properties", {}) if isinstance(branch, dict) else {}
            action_schema = properties.get("action", {}) if isinstance(properties, dict) else {}
            allowed = action_schema.get("enum", ()) if isinstance(action_schema, dict) else ()
            if action in allowed:
                matching_branch = index
                break
    if matching_branch is not None:
        return [
            child
            for child in error.context
            if child.schema_path and child.schema_path[0] == matching_branch
        ]

    missing_action = [
        child
        for child in error.context
        if child.validator == "required"
        and _missing_required_property(child) == "action"
    ]
    return missing_action[:1]


def _actionable_schema_errors(
    error: JsonSchemaValidationError,
) -> list[JsonSchemaValidationError]:
    branch_errors = _oneof_action_errors(error)
    candidates = branch_errors or [error]
    priority = {
        "required": 0,
        "additionalProperties": 1,
        "type": 2,
        "pattern": 3,
        "enum": 4,
    }
    ordered = sorted(
        candidates,
        key=lambda item: (
            priority.get(str(item.validator), 10),
            _schema_error_sort_key(item),
        ),
    )
    selected: list[JsonSchemaValidationError] = []
    seen: set[tuple[str, str]] = set()
    for candidate in ordered:
        marker = (
            _schema_error_path(candidate),
            _schema_error_reason(candidate),
        )
        if marker in seen:
            continue
        seen.add(marker)
        selected.append(candidate)
        if len(selected) == 2:
            break
    return selected


def _tool_argument_error(
    name: str,
    schema: dict[str, Any],
    arguments: object,
) -> dict[str, Any] | None:
    errors = sorted(
        Draft202012Validator(schema).iter_errors(arguments),
        key=_schema_error_sort_key,
    )
    if not errors:
        return None
    error = errors[0]
    actionable = _actionable_schema_errors(error)
    details = "; ".join(
        f"{_schema_error_path(item)} {_schema_error_reason(item)}"
        for item in actionable
    )
    result: dict[str, Any] = {
        "status": "error",
        "error": "invalid_tool_arguments",
        "category": "validation_error",
        "message": f"{name} arguments invalid: {details}"[:400],
    }
    properties = schema.get("properties")
    if isinstance(properties, dict):
        result["allowed_properties"] = sorted(str(item) for item in properties)
    required = schema.get("required")
    if isinstance(required, list):
        result["required_properties"] = sorted(str(item) for item in required)
    if name == "validate_draft":
        result["expected_shape"] = {
            "artifacts": {
                "scripts": ["N.py"],
                "codecs": ["N.codec.html"],
                "router": "router.py",
                "active_crawl": {
                    "worthwhile": False,
                    "reason": "evidence-backed reason",
                },
                "plans": {},
                "live_checks": [
                    {
                        "url": "https://...",
                        "page_type": "...",
                        "page_role": "listing",
                        "crawler": "N.py",
                        "source_capture_ids": [1],
                        "record_types": ["..."],
                        "required_fields": ["next_url", "..."],
                        "inline_entity_fields": ["..."],
                        "pagination": {
                            "next_url_field": "next_url",
                            "target_crawler": "N.py",
                        },
                        "reason": "evidence-backed reason",
                    }
                ],
                "knowledge": {"no_candidate_reason": "concrete reason"},
            }
        }
    return result


class SiteAiMetaTools:
    """The autonomous MCP tools bound to one :class:`SiteAiToolContext`."""

    def __init__(self, context: SiteAiToolContext) -> None:
        self._defs = {str(d["name"]): d for d in site_ai_tool_definitions()}
        self._context = context
        context_phase = getattr(context, "phase", None)
        if str(context_phase).strip().lower() != "build":
            raise ValueError("SiteAiMetaTools requires the autonomous build context")
        self._phase = "build"
        self._execute = build_site_ai_tool_executor(context)

    def mcp_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
            *(self._direct_tool_definition(name) for name in BUILD_DIRECT_TOOL_NAMES),
            *META_TOOL_DEFINITIONS,
        ]

    @property
    def phase(self) -> str:
        return str(self._phase or "").strip().lower()

    def _direct_tool_definition(self, name: str) -> dict[str, Any]:
        definition = self._defs[name]
        parameters = deepcopy(definition.get("parameters", {}))
        properties = parameters.get("properties", {})
        if name == "read_generation_guide":
            topic = deepcopy(properties["topic"])
            topic["enum"] = [
                topic_name
                for topic_name in (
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
                )
                if topic_name in BUILD_PHASE_GUIDE_TOPICS
                or topic_name in {"crawler", "maximal_templates", "validation"}
            ]
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {"topic": topic},
                "required": [],
            }
        elif name == "induce_page_codec":
            keys = ["capture_ids", "output_path", "overwrite"]
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    key: deepcopy(properties[key])
                    for key in keys
                },
                "required": ["capture_ids", "output_path"],
            }
        elif name in {"profile_codec_holes", "scan_codec_relations"}:
            keys = ["codec_path", "capture_ids"]
            if name == "profile_codec_holes":
                keys.extend(("fields", "markup_offset"))
            else:
                keys.extend(("fields", "relation_offset", "relation_limit"))
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    key: deepcopy(properties[key])
                    for key in keys
                },
                "required": ["codec_path", "capture_ids"],
            }
        elif name == "canonicalize_codec":
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "codec_path": deepcopy(properties["codec_path"]),
                },
                "required": ["codec_path"],
            }
        elif name == "validate_codec":
            keys = [
                "codec_path",
                "capture_ids",
                "contract_offset",
                "contract_limit",
            ]
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    key: deepcopy(properties[key])
                    for key in keys
                },
                "required": ["codec_path", "capture_ids"],
            }
        return {
            "name": name,
            "description": _BUILD_DIRECT_DESCRIPTIONS[name],
            "inputSchema": parameters,
        }

    def _tool_input_schema(self, name: str) -> dict[str, Any]:
        if name in BUILD_DIRECT_TOOL_NAMES:
            return self._direct_tool_definition(name)["inputSchema"]
        definition = self._defs[name]
        parameters = definition.get("parameters", {})
        return parameters if isinstance(parameters, dict) else {}

    def inspect_apex_evidence(self) -> dict[str, Any]:
        if self._execute is None:
            return {
                "status": "error",
                "error": "tools_unavailable",
                "name": BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            }

        counts = self._execute("count_apex_evidence", {})
        captures = self._execute(
            "query_captures",
            {"limit": _CAPTURE_SUMMARY_LIMIT, "offset": 0},
        )
        items, induction_groups = write_capture_evidence(
            self._context,
            limit=_HTML_EVIDENCE_LIMIT,
        )
        capture_ids = [int(item["capture_id"]) for item in items]
        count_payload = _compact_result(
            counts,
            (
                "status",
                "error",
                "message",
                "apex_hostname",
                "url_count",
                "capture_count",
                "successful_capture_count",
            ),
        )
        capture_payload = _compact_result(
            captures,
            ("status", "error", "message", "limit", "offset"),
        )
        raw_items = captures.get("items") if isinstance(captures, dict) else None
        capture_payload["items"] = _compact_capture_items(
            raw_items,
            limit=_CAPTURE_SUMMARY_LIMIT,
        )
        upstream_ok = counts.get("status") == captures.get("status") == "ok"
        return {
            "status": "ok" if upstream_ok else "error",
            "count_apex_evidence": count_payload,
            "query_captures": capture_payload,
            "html_capture_ids": capture_ids,
            "html_captures": items,
            "induction_groups": induction_groups,
            "ready_for_induction": upstream_ok and any(
                bool(group.get("ready_for_induction"))
                for group in induction_groups
            ),
        }

    def list_tools(self) -> dict[str, Any]:
        hidden = set(BUILD_DIRECT_TOOL_NAMES)
        return {
            "tools": [
                {"name": definition["name"], "summary": _one_line(definition.get("description", ""))}
                for name, definition in self._defs.items()
                if name not in hidden and tool_available_in_phase(name, self._phase)
            ]
        }

    def describe_tool(self, name: str) -> dict[str, Any]:
        definition = self._defs.get(name)
        if definition is None:
            return {"status": "error", "error": "unknown_tool", "name": name}
        if not tool_available_in_phase(name, self._phase):
            return phase_blocked_error(self._phase, name)
        parameters = definition.get("parameters", {})
        if name in BUILD_DIRECT_TOOL_NAMES:
            direct = self._direct_tool_definition(name)
            return {
                "name": direct["name"],
                "description": direct.get("description", ""),
                "parameters": direct.get("inputSchema", {}),
            }
        if name == "read_generation_guide":
            parameters = deepcopy(parameters)
            parameters["properties"]["topic"]["enum"] = sorted(BUILD_PHASE_GUIDE_TOPICS)
        return {"name": definition["name"], "description": definition.get("description", ""), "parameters": parameters}

    def call_tool(self, name: str, arguments: object | None) -> dict[str, Any]:
        if name not in self._defs:
            return {"status": "error", "error": "unknown_tool", "name": name}
        if not tool_available_in_phase(name, self._phase):
            return phase_blocked_error(self._phase, name)
        raw_arguments: object = {} if arguments is None else arguments
        argument_error = _tool_argument_error(
            name,
            self._tool_input_schema(name),
            raw_arguments,
        )
        if argument_error is not None:
            return argument_error
        assert isinstance(raw_arguments, dict)
        args = dict(raw_arguments)
        if name == "read_generation_guide":
            topic = str(args.get("topic") or "index")
            args["topic"] = topic
            guide_error = generation_guide_phase_error(topic, self._phase)
            if guide_error is not None:
                return guide_error
        if self._execute is None:
            return {"status": "error", "error": "tools_unavailable", "name": name}
        return self._execute(name, args)


def dispatch_meta_tool(
    meta: SiteAiMetaTools,
    name: str,
    arguments: object | None,
) -> dict[str, Any]:
    raw_arguments: object = {} if arguments is None else arguments
    if name == BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME:
        argument_error = _tool_argument_error(
            name,
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION["inputSchema"],
            raw_arguments,
        )
        if argument_error is not None:
            return argument_error
        return meta.inspect_apex_evidence()
    if name in BUILD_DIRECT_TOOL_NAMES:
        argument_error = _tool_argument_error(
            name,
            meta._tool_input_schema(name),
            raw_arguments,
        )
        if argument_error is not None:
            return argument_error
        assert isinstance(raw_arguments, dict)
        args = dict(raw_arguments)
        if name in {
            "list_fetch_routes",
            "fetch_live_url",
            "execute_live_check",
            "execute_plan_check",
        }:
            from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

            if not live_explore_enabled():
                return {
                    "status": "error",
                    "error": "live_exploration_disabled",
                    "tool": name,
                }
        return meta.call_tool(name, args)

    meta_definition = next(
        (definition for definition in META_TOOL_DEFINITIONS if definition["name"] == name),
        None,
    )
    if meta_definition is None:
        return {"status": "error", "error": "unknown_tool", "name": name}
    argument_error = _tool_argument_error(
        name,
        meta_definition["inputSchema"],
        raw_arguments,
    )
    if argument_error is not None:
        return argument_error
    assert isinstance(raw_arguments, dict)
    args = dict(raw_arguments)
    if name == "list_tools":
        return meta.list_tools()
    if name == "describe_tool":
        return meta.describe_tool(str(args.get("name") or ""))
    if name == "call_tool":
        nested = args.get("arguments")
        return meta.call_tool(str(args.get("name") or ""), nested if isinstance(nested, dict) else {})
    return {"status": "error", "error": "unknown_tool", "name": name}


def _compact_result(result: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    compact = {key: result[key] for key in keys if key in result}
    if "apex_hostname" in compact:
        compact["apex_hostname"] = str(compact["apex_hostname"] or "")[:255]
    if "message" in compact:
        compact["message"] = str(compact["message"] or "")[:300]
    return compact


def _compact_capture_items(raw_items: object, *, limit: int) -> list[dict[str, Any]]:
    return [
        {
            "capture_id": item.get("capture_id"),
            "url": str(item.get("url") or "")[:_CAPTURE_URL_CHARS],
            "http_status": item.get("http_status"),
            "content_type": (
                str(item.get("content_type") or "")[:_CAPTURE_CONTENT_TYPE_CHARS]
                or None
            ),
            "has_artifact": bool(item.get("has_artifact")),
            "started_at": item.get("started_at"),
            "finished_at": item.get("finished_at"),
        }
        for item in (raw_items if isinstance(raw_items, list) else [])[:limit]
        if isinstance(item, dict)
    ]
