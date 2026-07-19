"""Progressive-disclosure MCP tools over the full site-AI tool surface.

SELECT exposes one bounded evidence bootstrap. Bootstrap WRITE exposes induction plus its
critical path and three low-frequency meta-tools. Post-bootstrap AUTHOR exposes no MCP
tools: its deterministic brief is complete, so no discovery or validation escape hatch
exists. Pure
logic; the stdio transport lives in :mod:`webarchiver.site_ai.mcp_server`.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from webarchiver.site_ai.tool_catalog import (
    AUTHOR_DIRECT_TOOL_NAMES,
    SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    WRITE_DIRECT_TOOL_NAMES,
    WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME,
    site_ai_tool_definitions,
)
from webarchiver.site_ai.tools import (
    AUTHOR_PHASE_GUIDE_TOPICS,
    REPAIR_PHASE_GUIDE_TOPICS,
    SELECT_PHASE_GUIDE_TOPICS,
    SiteAiToolContext,
    build_site_ai_tool_executor,
    guide_topic_available_in_phase,
    phase_blocked_error,
    tool_available_in_phase,
    write_capture_candidates,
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
        "WRITE 1/6. Return up to 10 compact successful HTML captures and exact capture_ids. "
        "Next call induce_page_codec directly; never returns HTML."
    ),
    "inputSchema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
    },
}

SELECT_LIVE_EXPLORE_TOOL_NAMES = (
    "fetch_live_url",
    "fetch_capture_summary",
    "fetch_artifact_content",
    "read_notes",
    "update_notes",
)

_SELECT_LIVE_DESCRIPTIONS = {
    "fetch_live_url": (
        "EXPLORE. Fetch one same-apex URL live through the shared proxy and store a real capture "
        "(budgeted + rate limited). transport http = raw HTML; browser = rendered DOM. Returns capture_id "
        "+ bounded body head."
    ),
    "fetch_capture_summary": "EXPLORE. Compact decoded summary of one stored capture by capture_id.",
    "fetch_artifact_content": "EXPLORE. Read one stored artifact's bounded decoded content by artifact_id.",
    "read_notes": "EXPLORE. Read persistent cross-site generation notes before exploring or deciding.",
    "update_notes": "EXPLORE. Persist refined cross-site generation lessons (full replacement, compact).",
}

_SELECT_CAPTURE_LIMIT = 10
_SELECT_URL_CHARS = 300
_SELECT_CONTENT_TYPE_CHARS = 100
_WRITE_CAPTURE_LIMIT = 10

_DIRECT_DESCRIPTIONS = {
    "induce_page_codec": "WRITE 2/6. Write one unified codec; next call read_generation_guide directly.",
    "read_generation_guide": "WRITE 3/6. Read mandatory WRITE rules; next call profile_codec_holes directly.",
    "profile_codec_holes": "WRITE 4/6. Compact maximality evidence; focus named fields, edit, then scan directly.",
    "scan_codec_relations": "WRITE 5/6. Compact verified relations; apply evidence, then validate directly.",
    "validate_codec": "WRITE 6/6. Fail-closed validation over every selected capture; finish only if all pass.",
}

_AUTHOR_DIRECT_DESCRIPTIONS: dict[str, str] = {}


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
        if name == "read_generation_guide":
            topic = deepcopy(properties["topic"])
            topic["enum"] = (
                ["supervisor_write", "plans", "finish"]
                if str(self._phase or "").strip().lower() == "author"
                else ["write", "plans"]
            )
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {"topic": topic},
                "required": ["topic"],
            }
        elif name == "induce_page_codec":
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    key: deepcopy(properties[key])
                    for key in ("capture_ids", "output_path")
                },
                "required": ["capture_ids", "output_path"],
            }
        elif name in {"profile_codec_holes", "scan_codec_relations"}:
            keys = ["codec_path", "capture_ids"]
            if name == "profile_codec_holes":
                keys.extend(("fields", "markup_offset"))
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    key: deepcopy(properties[key])
                    for key in keys
                },
                "required": ["codec_path", "capture_ids"],
            }
        elif name == "validate_codec":
            parameters = {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "codec_path": deepcopy(properties["codec_path"]),
                    "capture_ids": deepcopy(properties["capture_ids"]),
                },
                "required": ["codec_path", "capture_ids"],
            }
        return {
            "name": name,
            "description": (
                _AUTHOR_DIRECT_DESCRIPTIONS[name]
                if str(self._phase or "").strip().lower() == "author"
                else _DIRECT_DESCRIPTIONS[name]
            ),
            "inputSchema": parameters,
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
        items = write_capture_candidates(
            self._context,
            limit=_WRITE_CAPTURE_LIMIT,
        )
        capture_ids = [int(item["capture_id"]) for item in items]
        upstream_ok = counts.get("status") == "ok"
        ready = upstream_ok and len(capture_ids) >= 2
        return {
            "status": "ok" if ready else "error",
            **(
                {}
                if ready
                else {
                    "error": (
                        "insufficient_html_captures"
                        if upstream_ok
                        else "evidence_query_failed"
                    )
                }
            ),
            "apex_hostname": str(counts.get("apex_hostname") or "")[:255],
            "successful_capture_count": counts.get("successful_capture_count"),
            "capture_ids": capture_ids,
            "captures": items,
            "next_tool": "induce_page_codec",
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
            required = allowed
        elif name == "induce_page_codec":
            allowed = {"capture_ids", "output_path"}
            required = allowed
            args["detail"] = "compact"
        elif name == "profile_codec_holes":
            allowed = {"codec_path", "capture_ids", "fields", "markup_offset"}
            required = {"codec_path", "capture_ids"}
            args["detail"] = "compact"
        elif name == "scan_codec_relations":
            allowed = {"codec_path", "capture_ids"}
            required = allowed
            args["detail"] = "compact"
        elif name == "validate_codec":
            allowed = {"codec_path", "capture_ids"}
            required = allowed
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
            set(WRITE_DIRECT_TOOL_NAMES)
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
        guide_topics = {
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
            topic = str(args.get("topic") or "")
            if not guide_topic_available_in_phase(topic, self._phase):
                return phase_blocked_error(self._phase, name, topic=topic)
        if self._execute is None:
            return {"status": "error", "error": "tools_unavailable", "name": name}
        return self._execute(name, args)


def dispatch_meta_tool(meta: SiteAiMetaTools, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    args = dict(arguments or {})
    if name == SELECT_EVIDENCE_BOOTSTRAP_TOOL_NAME:
        return meta.inspect_select_evidence()
    if name == WRITE_EVIDENCE_BOOTSTRAP_TOOL_NAME:
        return meta.inspect_write_evidence()
    if name in WRITE_DIRECT_TOOL_NAMES:
        return meta.call_direct_tool(name, args)
    if name in SELECT_LIVE_EXPLORE_TOOL_NAMES and meta.phase == "select":
        from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

        if not live_explore_enabled():
            return {"status": "error", "error": "live_exploration_disabled", "tool": name}
        return meta.call_tool(name, args)
    if meta.phase not in {"select", "write"}:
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
