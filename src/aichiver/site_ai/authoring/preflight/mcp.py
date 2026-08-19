from __future__ import annotations

import importlib.util
import os
from types import SimpleNamespace

from aichiver.site_ai.authoring.mcp.probe import probe_mcp_stdio


def _mcp_status(
    *,
    runtime_source_root: str | os.PathLike[str] | None = None,
    runtime_source_sha256: str | None = None,
) -> dict[str, object]:
    module = "aichiver.site_ai.authoring.mcp.server"
    if (runtime_source_root is None) != (runtime_source_sha256 is None):
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -B -m aichiver.site_ai.authoring.mcp.server",
            "reason": "runtime_source_binding_incomplete",
        }
    runtime_binding = {
        "pinned": runtime_source_root is not None,
        "sha256": runtime_source_sha256,
    }
    spec = importlib.util.find_spec(module)
    if spec is None:
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -B -m aichiver.site_ai.authoring.mcp.server",
            "reason": "module_unavailable",
            "runtime_source": runtime_binding,
        }
    try:
        from aichiver.site_ai.authoring.mcp.meta import SiteAiMetaTools
        from aichiver.site_ai.authoring.tools.catalog import (
            BUILD_DIRECT_PATH_TOOL_NAMES,
        )

        definitions = SiteAiMetaTools(
            SimpleNamespace(phase="build")
        ).mcp_tool_definitions()
        names = tuple(str(item.get("name") or "") for item in definitions)
        by_name = {name: item for name, item in zip(names, definitions)}
        expected_names = {
            *BUILD_DIRECT_PATH_TOOL_NAMES,
            "list_tools",
            "describe_tool",
            "call_tool",
        }
        checks = {
            "build_surface_exact": (
                len(names) == len(expected_names) and set(names) == expected_names
            ),
            "build_direct_schemas": _build_direct_schemas_ready(by_name),
            "unknown_context_phase_rejected": _mcp_phase_rejected(
                SiteAiMetaTools,
                SimpleNamespace(phase="unknown"),
            ),
            "missing_context_phase_rejected": _mcp_phase_rejected(
                SiteAiMetaTools,
                SimpleNamespace(),
            ),
        }
        probe_kwargs = {
            "runtime_source_root": runtime_source_root,
            "runtime_source_sha256": runtime_source_sha256,
        }
        stdio_attempts = [
            probe_mcp_stdio(**probe_kwargs),
            probe_mcp_stdio(**probe_kwargs),
        ]
        stdio = stdio_attempts[-1]
        checks["stdio_runtime_source_binding"] = all(
            attempt.get("runtime_source") == runtime_binding
            for attempt in stdio_attempts
        )
        checks["stdio_initialize_and_tools_list"] = all(
            attempt.get("status") == "ok"
            and isinstance(attempt.get("surface"), dict)
            and attempt["surface"].get("initialized") is True
            and attempt["surface"].get("exact_surface") is True
            for attempt in stdio_attempts
        )
    except Exception as exc:
        return {
            "status": "not_ready",
            "module": module,
            "entrypoint": "python -B -m aichiver.site_ai.authoring.mcp.server",
            "reason": "surface_probe_failed",
            "error_kind": type(exc).__name__,
            "runtime_source": runtime_binding,
        }
    return {
        "status": "ready" if all(checks.values()) else "not_ready",
        "module": module,
        "entrypoint": "python -B -m aichiver.site_ai.authoring.mcp.server",
        "checks": checks,
        "build_tool_count": len(names),
        "runtime_source": runtime_binding,
        "stdio": stdio,
        "stdio_restart": {
            "attempts": len(stdio_attempts),
            "all_ready": checks["stdio_initialize_and_tools_list"],
        },
    }


def _mcp_phase_rejected(factory: type, context: object) -> bool:
    try:
        factory(context)
    except (TypeError, ValueError):
        return True
    return False


def _build_direct_schemas_ready(
    definitions: dict[str, dict[str, object]],
) -> bool:
    from aichiver.site_ai.authoring.tools.catalog import (
        BUILD_DIRECT_TOOL_NAMES,
        site_ai_tool_definitions,
    )

    canonical = {
        str(definition["name"]): definition.get("parameters", {})
        for definition in site_ai_tool_definitions()
        if str(definition["name"]) in BUILD_DIRECT_TOOL_NAMES
    }
    if set(canonical) != set(BUILD_DIRECT_TOOL_NAMES):
        return False

    for name, expected_schema in canonical.items():
        definition = definitions.get(name)
        schema = definition.get("inputSchema") if isinstance(definition, dict) else None
        if schema != expected_schema or not isinstance(schema, dict):
            return False
        properties = schema.get("properties")
        required = schema.get("required")
        if (
            schema.get("type") != "object"
            or schema.get("additionalProperties") is not False
            or not isinstance(properties, dict)
            or not isinstance(required, list)
            or not set(required).issubset(properties)
        ):
            return False

    candidate_schema = canonical.get("validate_candidate")
    if candidate_schema != {
        "type": "object",
        "additionalProperties": False,
        "properties": {},
        "required": [],
    }:
        return False

    guide_schema = canonical.get("read_generation_guide")
    guide_properties = (
        guide_schema.get("properties") if isinstance(guide_schema, dict) else None
    )
    guide_topic = (
        guide_properties.get("topic") if isinstance(guide_properties, dict) else None
    )
    if not isinstance(guide_topic, dict) or set(guide_topic.get("enum") or ()) != {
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
    }:
        return False

    return True
