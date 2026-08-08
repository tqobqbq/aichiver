"""Progressive-disclosure MCP tools over the full site-AI tool surface.

One ``build`` context spans exploration, knowledge, authoring, and final draft
validation. Less frequent capabilities remain discoverable through the three
meta-tools. Pure logic; the stdio transport lives in
:mod:`webarchiver.site_ai.mcp_server`.
"""

from __future__ import annotations

import json
import logging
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
    SiteAiToolContext,
    build_site_ai_tool_executor,
    generation_guide_phase_error,
    phase_blocked_error,
    tool_available_in_phase,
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
        "Inspect current apex evidence through the same audited tool executor as every other "
        "model-visible operation: counts and compact capture summaries only."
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

_LOGGER = logging.getLogger(__name__)
_META_DEFINITIONS_BY_NAME = {
    str(definition["name"]): definition for definition in META_TOOL_DEFINITIONS
}
if len(_META_DEFINITIONS_BY_NAME) != len(META_TOOL_DEFINITIONS):  # pragma: no cover
    raise RuntimeError("duplicate Site-AI MCP meta-tool definition")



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


def _actionable_schema_errors(
    error: JsonSchemaValidationError,
) -> list[JsonSchemaValidationError]:
    candidates = (
        list(error.context)
        if error.validator in {"oneOf", "anyOf"} and error.context
        else [error]
    )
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
    return result


class SiteAiMetaTools:
    """The autonomous MCP tools bound to one :class:`SiteAiToolContext`."""

    def __init__(self, context: SiteAiToolContext) -> None:
        definitions = site_ai_tool_definitions()
        self._defs = {str(definition["name"]): definition for definition in definitions}
        if len(self._defs) != len(definitions):
            raise ValueError("duplicate Site-AI tool definition")
        missing_direct = set(BUILD_DIRECT_TOOL_NAMES) - set(self._defs)
        if missing_direct:
            raise ValueError(
                "direct Site-AI tools missing from catalog: "
                + ", ".join(sorted(missing_direct))
            )
        reserved = {
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            *_META_DEFINITIONS_BY_NAME,
        }
        collisions = reserved & set(self._defs)
        if collisions:
            raise ValueError(
                "reserved Site-AI MCP names present in tool catalog: "
                + ", ".join(sorted(collisions))
            )
        context_phase = getattr(context, "phase", None)
        if str(context_phase).strip().lower() != "build":
            raise ValueError("SiteAiMetaTools requires the autonomous build context")
        self._phase = "build"
        self._execute = build_site_ai_tool_executor(context)
        self._indirect_names = frozenset(self._defs) - frozenset(
            BUILD_DIRECT_TOOL_NAMES
        )

    def mcp_tool_definitions(self) -> list[dict[str, Any]]:
        return [
            deepcopy(BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION),
            *(self._direct_tool_definition(name) for name in BUILD_DIRECT_TOOL_NAMES),
            *(deepcopy(definition) for definition in META_TOOL_DEFINITIONS),
        ]

    @property
    def phase(self) -> str:
        return str(self._phase or "").strip().lower()

    def _direct_tool_definition(self, name: str) -> dict[str, Any]:
        definition = self._defs[name]
        parameters = deepcopy(definition.get("parameters", {}))
        if not isinstance(parameters, dict):
            raise TypeError(f"invalid tool schema: {name}")
        return {
            "name": name,
            "description": str(definition.get("description") or ""),
            "inputSchema": parameters,
        }

    def _tool_input_schema(self, name: str) -> dict[str, Any]:
        if name in BUILD_DIRECT_TOOL_NAMES:
            return self._direct_tool_definition(name)["inputSchema"]
        definition = self._defs[name]
        parameters = definition.get("parameters", {})
        return parameters if isinstance(parameters, dict) else {}

    def inspect_apex_evidence(self, arguments: object | None = None) -> dict[str, Any]:
        raw_arguments: object = {} if arguments is None else arguments
        argument_error = _tool_argument_error(
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME,
            BUILD_EVIDENCE_BOOTSTRAP_TOOL_DEFINITION["inputSchema"],
            raw_arguments,
        )
        if argument_error is not None:
            return argument_error

        # This aggregate must not query the context directly. Each constituent
        # call passes through the authoritative executor's exception scrubbing
        # and model-visibility audit before its values can enter this payload.
        counts = self._invoke_catalog_tool("count_apex_evidence", {})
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
        if counts.get("status") != "ok":
            return {
                "status": "error",
                "count_apex_evidence": count_payload,
                "query_captures": {
                    "status": "skipped",
                    "error": "upstream_evidence_unavailable",
                    "items": [],
                },
                "capture_ids": [],
            }
        captures = self._invoke_catalog_tool(
            "query_captures",
            {"limit": _CAPTURE_SUMMARY_LIMIT, "offset": 0},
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
        capture_ids = [
            item["capture_id"]
            for item in capture_payload["items"]
            if isinstance(item.get("capture_id"), int)
            and not isinstance(item.get("capture_id"), bool)
        ]
        upstream_ok = (
            counts.get("status") == "ok" and captures.get("status") == "ok"
        )
        return {
            "status": "ok" if upstream_ok else "error",
            "count_apex_evidence": count_payload,
            "query_captures": capture_payload,
            "capture_ids": capture_ids,
        }

    def list_tools(self) -> dict[str, Any]:
        return {
            "tools": [
                {"name": definition["name"], "summary": _one_line(definition.get("description", ""))}
                for name, definition in self._defs.items()
                if name in self._indirect_names
                and tool_available_in_phase(name, self._phase)
            ]
        }

    def describe_tool(self, name: str) -> dict[str, Any]:
        definition = self._defs.get(name)
        if definition is None:
            return {"status": "error", "error": "unknown_tool"}
        if name not in self._indirect_names:
            return {
                "status": "error",
                "error": "direct_tool_required",
                "tool": name,
            }
        if not tool_available_in_phase(name, self._phase):
            return phase_blocked_error(self._phase, name)
        parameters = definition.get("parameters", {})
        return {
            "name": definition["name"],
            "description": definition.get("description", ""),
            "parameters": deepcopy(parameters),
        }

    def call_tool(self, name: str, arguments: object | None) -> dict[str, Any]:
        if name not in self._defs:
            return {"status": "error", "error": "unknown_tool"}
        if name not in self._indirect_names:
            return {
                "status": "error",
                "error": "direct_tool_required",
                "tool": name,
            }
        return self._invoke_catalog_tool(name, arguments)

    def call_direct_tool(
        self,
        name: str,
        arguments: object | None,
    ) -> dict[str, Any]:
        if name not in BUILD_DIRECT_TOOL_NAMES:
            return {"status": "error", "error": "unknown_tool"}
        return self._invoke_catalog_tool(name, arguments)

    def _invoke_catalog_tool(
        self,
        name: str,
        arguments: object | None,
    ) -> dict[str, Any]:
        if name not in self._defs:
            return {"status": "error", "error": "unknown_tool"}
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
        if name in {"list_fetch_routes", "fetch_live_url"}:
            from webarchiver.site_ai.tool_live_fetch import live_explore_enabled

            if not live_explore_enabled():
                return {
                    "status": "error",
                    "error": "live_exploration_disabled",
                    "tool": name,
                }
        if self._execute is None:
            return {"status": "error", "error": "tools_unavailable"}
        try:
            result = self._execute(name, args)
        except Exception:
            _LOGGER.error("Site-AI MCP audited executor failed: tool=%s", name)
            return {"status": "error", "error": "tool_execution_failed"}
        if not isinstance(result, dict):
            _LOGGER.error("Site-AI MCP executor returned a non-object: tool=%s", name)
            return {"status": "error", "error": "invalid_tool_result"}
        if result.get("error") == "unknown_tool":
            _LOGGER.error("Site-AI MCP catalog/handler mismatch: tool=%s", name)
            return {"status": "error", "error": "tool_handler_unavailable"}
        return result


def dispatch_meta_tool(
    meta: SiteAiMetaTools,
    name: str,
    arguments: object | None,
) -> dict[str, Any]:
    raw_arguments: object = {} if arguments is None else arguments
    if name == BUILD_EVIDENCE_BOOTSTRAP_TOOL_NAME:
        return meta.inspect_apex_evidence(raw_arguments)
    if name in BUILD_DIRECT_TOOL_NAMES:
        return meta.call_direct_tool(name, raw_arguments)

    meta_definition = _META_DEFINITIONS_BY_NAME.get(name)
    if meta_definition is None:
        return {"status": "error", "error": "unknown_tool"}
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
        return meta.call_tool(
            str(args.get("name") or ""),
            args.get("arguments", {}),
        )
    return {"status": "error", "error": "unknown_tool"}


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
