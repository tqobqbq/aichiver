"""Progressive-disclosure MCP tools over the full site-AI tool surface.

Production uses one ``build`` context whose direct path spans exploration, knowledge,
authoring, and final draft validation. Less frequent capabilities remain discoverable
through the three meta-tools. Legacy phase surfaces stay available for compatibility.
Pure logic; the stdio transport lives in :mod:`webarchiver.site_ai.mcp_server`.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from webarchiver.site_ai.tool_catalog import (
    AUTHOR_DIRECT_TOOL_NAMES,
    BUILD_DIRECT_TOOL_NAMES,
    BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    WRITE_DIRECT_TOOL_NAMES,
    WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    site_ai_tool_definitions,
)
from webarchiver.site_ai.tools import (
    AUTHOR_PHASE_GUIDE_TOPICS,
    BUILD_PHASE_GUIDE_TOPICS,
    REPAIR_PHASE_GUIDE_TOPICS,
    SELECT_PHASE_GUIDE_TOPICS,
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

SELECT_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION: dict[str, Any] = {
    "name": SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    "description": (
        "Start SELECT here. Return apex evidence counts and up to 10 compact capture summaries; "
        "never returns artifact content or HTML."
    ),
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    },
}

WRITE_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION: dict[str, Any] = {
    "name": WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    "description": (
        "Return compact successful HTML evidence grouped by conservative route and DOM "
        "structure. Induce with at least two different capture IDs from one group; never returns HTML."
    ),
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    },
}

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

SELECT_LIVE_EXPLORE_TOOL_NAMES = (
    "list_fetch_routes",
    "fetch_live_url",
    "fetch_capture_summary",
    "fetch_artifact_content",
    "read_notes",
    "list_knowledge",
    "read_knowledge",
    "update_notes",
)

_SELECT_LIVE_DESCRIPTIONS = {
    "list_fetch_routes": (
        "EXPLORE. List direct, pool:auto, and anonymous proxy endpoint route IDs without exposing "
        "proxy addresses or credentials. Call before fetch_live_url."
    ),
    "fetch_live_url": (
        "EXPLORE. Fetch any HTTP(S) URL through route_id and store a real capture. direct bypasses "
        "environment proxies; pool:auto or an opaque listed route uses the configured proxy pool. "
        "transport http = raw response; browser = rendered DOM; playwright is an input alias normalized "
        "to browser. Returns capture_id + bounded body head."
    ),
    "fetch_capture_summary": "EXPLORE. Compact decoded summary of one stored capture by capture_id.",
    "fetch_artifact_content": (
        "EXPLORE. Project a discovered JSON/state schema path (json_path with [] wildcards) or read one stored "
        "artifact's bounded decoded content by artifact_id."
    ),
    "read_notes": "EXPLORE. Read the compact approved knowledge index and local generation notes.",
    "list_knowledge": (
        "EXPLORE. List knowledge topic metadata without loading contents. Approved is the default; "
        "choose candidate or all explicitly when reviewing the current apex's private proposals."
    ),
    "read_knowledge": "EXPLORE. Read one relevant knowledge topic with pagination.",
    "update_notes": "EXPLORE. Persist one compact current-apex candidate topic with provenance.",
}

_SELECT_CAPTURE_LIMIT = 10
_SELECT_URL_CHARS = 300
_SELECT_CONTENT_TYPE_CHARS = 100
_WRITE_CAPTURE_LIMIT = 10

_DIRECT_DESCRIPTIONS = {
    "induce_page_codec": (
        "Write one codec from at least two different capture IDs in one same-structure "
        "evidence group; mixed groups are rejected."
    ),
    "read_generation_guide": "Read one relevant authoring rule topic on demand.",
    "profile_codec_holes": "Inspect compact maximality evidence, optionally focused on named fields.",
    "scan_codec_relations": "Inspect compact verified field relations for the selected captures.",
    "canonicalize_codec": "Normalize exact codec syntax after an edit when the fixed-point check fails.",
    "edit_codec_contract": "Apply structured semantic contract, field visibility, rename, and verified equality edits atomically.",
    "validate_codec": (
        "Run fail-closed round-trip and shared-markup validation over every selected "
        "capture; use live_contract's fields/types in live checks and follow next_offset with contract_offset."
    ),
}

_AUTHOR_DIRECT_DESCRIPTIONS: dict[str, str] = {}

_BUILD_DIRECT_DESCRIPTIONS = {
    "list_fetch_routes": "List safe routes and the evidence-backed recommended route for a one-URL connectivity probe.",
    "fetch_live_url": (
        "Fetch and persist one URL through a listed route; transport playwright aliases browser and the "
        "result reports the canonical transport. Representative success can support route reuse."
    ),
    "fetch_capture_summary": "Read compact structured links, API/media hints, metadata, and embedded-state summaries for one capture.",
    "fetch_artifact_content": (
        "Project structured JSON/state values by a summary schema path when possible; otherwise read one small "
        "non-overlapping raw artifact range or bounded literal excerpt only when compact evidence is insufficient."
    ),
    "read_notes": "Read local assets and the approved reusable knowledge entrypoint.",
    "list_knowledge": "List approved or current-apex candidate knowledge without loading every topic.",
    "read_knowledge": "Read one relevant knowledge topic with pagination.",
    "update_notes": "Replace one current-apex candidate knowledge topic with evidence-backed lessons.",
    "list_reference_files": "List files plus a compact role/symbol entrypoint map for targeted source reads.",
    "read_reference_file": "Read one verified reference file by relative path with character pagination.",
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
}


def _one_line(text: str) -> str:
    stripped = str(text or "").strip()
    return stripped.splitlines()[0][:200] if stripped else ""


class SiteAiMetaTools:
    """The phase-scoped MCP tools bound to one :class:`SiteAiToolContext`."""

    def __init__(self, context: SiteAiToolContext | None) -> None:
        self._defs = {str(d["name"]): d for d in site_ai_tool_definitions()}
        self._context = context
        self._phase = getattr(context, "phase", None) if context is not None else None
        self._execute = build_site_ai_tool_executor(context)

    def mcp_tool_definitions(self) -> list[dict[str, Any]]:
        phase = str(self._phase or "").strip().lower()
        if phase == "build":
            return [
                BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
                *(self._direct_tool_definition(name) for name in BUILD_DIRECT_TOOL_NAMES),
                *META_TOOL_DEFINITIONS,
            ]
        if phase == "select":
            from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

            live_tools = (
                [
                    self._select_live_tool_definition(name)
                    for name in SELECT_LIVE_EXPLORE_TOOL_NAMES
                ]
                if live_explore_enabled()
                else []
            )
            return [
                SELECT_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
                *live_tools,
                *META_TOOL_DEFINITIONS,
            ]
        if phase == "write":
            return [
                WRITE_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION,
                *(self._direct_tool_definition(name) for name in WRITE_DIRECT_TOOL_NAMES),
                *META_TOOL_DEFINITIONS,
            ]
        if phase == "author":
            return [
                *(self._direct_tool_definition(name) for name in AUTHOR_DIRECT_TOOL_NAMES),
            ]
        if phase == "repair":
            return []
        return []

    @property
    def phase(self) -> str:
        return str(self._phase or "").strip().lower()

    def _select_live_tool_definition(self, name: str) -> dict[str, Any]:
        definition = self._defs[name]
        return {
            "name": name,
            "description": _SELECT_LIVE_DESCRIPTIONS.get(
                name, _one_line(definition.get("description", ""))
            ),
            "inputSchema": deepcopy(definition.get("parameters", {})),
        }

    def _direct_tool_definition(self, name: str) -> dict[str, Any]:
        definition = self._defs[name]
        parameters = deepcopy(definition.get("parameters", {}))
        properties = parameters.get("properties", {})
        phase = str(self._phase or "").strip().lower()
        if name == "read_generation_guide":
            topic = deepcopy(properties["topic"])
            if phase == "build":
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
            else:
                topic["enum"] = (
                    ["package", "plans", "finish", "crawler", "validation"]
                    if phase == "author"
                    else [
                        "codec",
                        "package",
                        "plans",
                        "finish",
                        "crawler",
                        "maximal_templates",
                        "validation",
                    ]
                )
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
            "description": (
                _BUILD_DIRECT_DESCRIPTIONS[name]
                if phase == "build"
                else _AUTHOR_DIRECT_DESCRIPTIONS[name]
                if phase == "author"
                else _DIRECT_DESCRIPTIONS.get(
                    name, _one_line(definition.get("description", ""))
                )
            ),
            "inputSchema": parameters,
        }

    def inspect_apex_evidence(self) -> dict[str, Any]:
        if str(self._phase or "").strip().lower() != "build":
            return phase_blocked_error(self._phase, BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME)
        if self._execute is None:
            return {
                "status": "error",
                "error": "tools_unavailable",
                "name": BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            }

        counts = self._execute("count_apex_evidence", {})
        captures = self._execute(
            "query_captures",
            {"limit": _SELECT_CAPTURE_LIMIT, "offset": 0},
        )
        items, induction_groups = write_capture_evidence(
            self._context,
            limit=_WRITE_CAPTURE_LIMIT,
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
            limit=_SELECT_CAPTURE_LIMIT,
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

    def inspect_select_evidence(self) -> dict[str, Any]:
        if str(self._phase or "").strip().lower() != "select":
            return phase_blocked_error(self._phase, SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME)
        if self._execute is None:
            return {
                "status": "error",
                "error": "tools_unavailable",
                "name": SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            }

        counts = self._execute("count_apex_evidence", {})
        captures = self._execute(
            "query_captures",
            {"limit": _SELECT_CAPTURE_LIMIT, "offset": 0},
        )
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
            limit=_SELECT_CAPTURE_LIMIT,
        )
        return {
            "status": "ok" if counts.get("status") == captures.get("status") == "ok" else "error",
            "count_apex_evidence": count_payload,
            "query_captures": capture_payload,
        }

    def inspect_write_evidence(self) -> dict[str, Any]:
        if str(self._phase or "").strip().lower() != "write":
            return phase_blocked_error(self._phase, WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME)
        if self._execute is None:
            return {
                "status": "error",
                "error": "tools_unavailable",
                "name": WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            }
        counts = self._execute("count_apex_evidence", {})
        items, induction_groups = write_capture_evidence(
            self._context,
            limit=_WRITE_CAPTURE_LIMIT,
        )
        capture_ids = [int(item["capture_id"]) for item in items]
        upstream_ok = counts.get("status") == "ok"
        ready = upstream_ok and any(
            bool(group.get("ready_for_induction"))
            for group in induction_groups
        )
        return {
            "status": "ok" if ready else "error",
            **(
                {}
                if ready
                else {
                    "error": (
                        "insufficient_same_structure_html_captures"
                        if upstream_ok
                        else "evidence_query_failed"
                    )
                }
            ),
            "apex_hostname": str(counts.get("apex_hostname") or "")[:255],
            "successful_capture_count": counts.get("successful_capture_count"),
            "capture_ids": capture_ids,
            "captures": items,
            "induction_groups": induction_groups,
            "ready_for_induction": ready,
            **(
                {"next_tool": "induce_page_codec"}
                if ready
                else {
                    "next_action": (
                        "fetch another successful HTML capture matching one route/DOM group, then "
                        "inspect evidence again"
                    )
                }
            ),
        }

    def call_direct_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None,
    ) -> dict[str, Any]:
        if not tool_available_in_phase(name, self._phase):
            return phase_blocked_error(self._phase, name)
        args = dict(arguments or {})
        if name == "read_generation_guide":
            allowed = {"topic"}
            required = set()
        elif name == "induce_page_codec":
            allowed = {"capture_ids", "output_path"}
            required = {"capture_ids", "output_path"}
            args["detail"] = "compact"
        elif name == "profile_codec_holes":
            allowed = {"codec_path", "capture_ids", "fields", "markup_offset"}
            required = {"codec_path", "capture_ids"}
            args["detail"] = "compact"
        elif name == "scan_codec_relations":
            allowed = {
                "codec_path",
                "capture_ids",
                "fields",
                "relation_offset",
                "relation_limit",
            }
            required = {"codec_path", "capture_ids"}
            args["detail"] = "compact"
        elif name == "canonicalize_codec":
            allowed = {"codec_path"}
            required = allowed
        elif name == "validate_codec":
            allowed = {
                "codec_path",
                "capture_ids",
                "contract_offset",
                "contract_limit",
            }
            required = {"codec_path", "capture_ids"}
            args["detail"] = "compact"
        else:
            return {"status": "error", "error": "unknown_direct_tool", "name": name}
        extras = sorted(set(arguments or {}) - allowed)
        missing = sorted(required - set(arguments or {}))
        if extras or missing:
            reason = ", ".join(
                part
                for part in (
                    f"extra: {','.join(extras)}" if extras else "",
                    f"missing: {','.join(missing)}" if missing else "",
                )
                if part
            )
            return _invalid_direct_arguments(name, reason)
        return self.call_tool(name, args)

    def list_tools(self) -> dict[str, Any]:
        hidden = (
            set(BUILD_DIRECT_TOOL_NAMES)
            if str(self._phase or "").strip().lower() == "build"
            else set(WRITE_DIRECT_TOOL_NAMES)
            if str(self._phase or "").strip().lower() == "write"
            else set(AUTHOR_DIRECT_TOOL_NAMES)
            if str(self._phase or "").strip().lower() == "author"
            else set()
        )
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
        phase = str(self._phase).strip().lower()
        if phase == "build" and name in BUILD_DIRECT_TOOL_NAMES:
            direct = self._direct_tool_definition(name)
            return {
                "name": direct["name"],
                "description": direct.get("description", ""),
                "parameters": direct.get("inputSchema", {}),
            }
        guide_topics = {
            "build": BUILD_PHASE_GUIDE_TOPICS,
            "select": SELECT_PHASE_GUIDE_TOPICS,
            "author": AUTHOR_PHASE_GUIDE_TOPICS,
            "repair": REPAIR_PHASE_GUIDE_TOPICS,
        }.get(phase)
        if guide_topics is not None and name == "read_generation_guide":
            parameters = deepcopy(parameters)
            parameters["properties"]["topic"]["enum"] = sorted(guide_topics)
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
    if name == SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME:
        return meta.inspect_select_evidence()
    if name == WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME:
        return meta.inspect_write_evidence()
    if name in WRITE_DIRECT_TOOL_NAMES:
        return meta.call_direct_tool(name, args)
    if name in BUILD_DIRECT_TOOL_NAMES and meta.phase == "build":
        if name in {"list_fetch_routes", "fetch_live_url"}:
            from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

            if not live_explore_enabled():
                return {
                    "status": "error",
                    "error": "live_exploration_disabled",
                    "tool": name,
                }
        return meta.call_tool(name, args)
    if name in SELECT_LIVE_EXPLORE_TOOL_NAMES and meta.phase == "select":
        from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

        if not live_explore_enabled():
            return {"status": "error", "error": "live_exploration_disabled", "tool": name}
        return meta.call_tool(name, args)
    if meta.phase not in {"build", "select", "write"}:
        return phase_blocked_error(meta.phase, name)
    if name == "list_tools":
        return meta.list_tools()
    if name == "describe_tool":
        return meta.describe_tool(str(args.get("name") or ""))
    if name == "call_tool":
        nested = args.get("arguments")
        return meta.call_tool(str(args.get("name") or ""), nested if isinstance(nested, dict) else {})
    return {"status": "error", "error": "unknown_meta_tool", "name": name}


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
            "url": str(item.get("url") or "")[:_SELECT_URL_CHARS],
            "http_status": item.get("http_status"),
            "content_type": (
                str(item.get("content_type") or "")[:_SELECT_CONTENT_TYPE_CHARS]
                or None
            ),
            "has_artifact": bool(item.get("has_artifact")),
            "started_at": item.get("started_at"),
            "finished_at": item.get("finished_at"),
        }
        for item in (raw_items if isinstance(raw_items, list) else [])[:limit]
        if isinstance(item, dict)
    ]


def _invalid_direct_arguments(name: str, message: str) -> dict[str, Any]:
    return {
        "status": "error",
        "error": "invalid_direct_arguments",
        "name": name,
        "message": message[:300],
    }
