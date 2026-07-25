"""Progressive-disclosure MCP tools over the full site-AI tool surface.

One ``build`` context spans exploration, knowledge, authoring, and final draft
validation. Less frequent capabilities remain discoverable through the three
meta-tools. Pure logic; the stdio transport lives in
:mod:`webarchiver.site_ai.mcp_server`.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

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
    "list_fetch_routes": (
        "List safe routes, the evidence-backed recommended route for a one-URL connectivity probe, and "
        "exploration budget used/limit/remaining values."
    ),
    "fetch_live_url": (
        "Fetch and persist one URL through a listed route; the result reports its transport and budget "
        "used/limit/remaining. Representative success can support route reuse."
    ),
    "fetch_capture_summary": "Read compact structured links, API/media hints, metadata, and embedded-state summaries for one capture.",
    "fetch_artifact_content": (
        "Project structured JSON/state values by a summary schema path when possible; otherwise read one small "
        "non-overlapping raw artifact range or bounded literal excerpt only when compact evidence is insufficient."
    ),
    "read_notes": "Read local assets and the frozen-approved reusable knowledge entrypoint.",
    "list_knowledge": "List one approved topic directory or this session's changed candidates without loading contents.",
    "read_knowledge": "Read one approved topic or candidate changed this session with pagination.",
    "update_notes": "Replace one explicitly categorized current-apex candidate with reusable, de-noised cross-site or site-type principles.",
    "list_reference_files": (
        "List the compact public-interface profile catalog and targeted file metadata; "
        "repository implementation is unavailable."
    ),
    "read_reference_file": (
        "Read one catalogued public-interface file by relative path with character pagination."
    ),
    "read_generation_guide": (
        "Read one relevant rule topic on demand; omit topic for the index. "
        "crawler aliases package, maximal_templates aliases codec, and validation aliases finish."
    ),
    "induce_page_codec": (
        "Create one mechanical codec draft from at least two different capture IDs in one exposed "
        "same-structure group; mixed groups are rejected."
    ),
    "profile_codec_holes": "Inspect compact per-field maximality and shared-markup evidence for a draft codec.",
    "scan_codec_relations": "Inspect paged or field-focused verified cross-field relations for a draft codec.",
    "canonicalize_codec": "Atomically normalize one draft codec's syntax before running full validation.",
    "edit_codec_contract": (
        "Atomically edit page type, record contract, field visibility/names, and exact equal derives; "
        "prefer this over hand-editing a large codec config block."
    ),
    "validate_codec": (
        "Validate round trip and shared-markup maximality on selected captures; use returned "
        "live_contract.record_types/fields verbatim for flat live-check declarations, following "
        "next_offset with contract_offset when the compact contract is paged."
    ),
    "validate_draft": "Run final package validation on the active draft; repair every issue and rerun until ok.",
    "execute_live_check": (
        "Execute one declared live check from the current draft against the real site and audit the "
        "records (fields, timestamps, media bytes); the finish gate runs the same audit, so pass here first."
    ),
}


def _one_line(text: str) -> str:
    stripped = str(text or "").strip()
    return stripped.splitlines()[0][:200] if stripped else ""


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
            keys = ["capture_ids", "output_path"]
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

    def call_tool(self, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        if name not in self._defs:
            return {"status": "error", "error": "unknown_tool", "name": name}
        if not tool_available_in_phase(name, self._phase):
            return phase_blocked_error(self._phase, name)
        args = dict(arguments or {})
        if name == "read_generation_guide":
            topic = str(args.get("topic") or "index")
            args["topic"] = topic
            guide_error = generation_guide_phase_error(topic, self._phase)
            if guide_error is not None:
                return guide_error
        if self._execute is None:
            return {"status": "error", "error": "tools_unavailable", "name": name}
        return self._execute(name, args)


def dispatch_meta_tool(meta: SiteAiMetaTools, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    args = dict(arguments or {})
    if name == BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME:
        return meta.inspect_apex_evidence()
    if name in BUILD_DIRECT_TOOL_NAMES:
        if name in {"list_fetch_routes", "fetch_live_url", "execute_live_check"}:
            from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

            if not live_explore_enabled():
                return {
                    "status": "error",
                    "error": "live_exploration_disabled",
                    "tool": name,
                }
        return meta.call_tool(name, args)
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
