from __future__ import annotations

import re

from webarchiver.script_runtime.capabilities import (
    ALL_CAPABILITIES,
    RuntimeMode,
    evaluate_runtime_capability_policy,
)

POLICY_VERSION = "2026-05-12.1"
ALLOWED_GENERATED_TRANSPORTS = {
    "webarchiver.capture.requests_capture.fetch_url": ("requests_fetch",),
}
NON_RUNTIME_GENERATED_CAPABILITIES = frozenset({"schema_declaration"})
ALLOWED_GENERATED_CAPABILITIES = (*ALL_CAPABILITIES, *sorted(NON_RUNTIME_GENERATED_CAPABILITIES))
RUNTIME_GENERATED_CAPABILITIES = frozenset(ALL_CAPABILITIES)
_ALLOWED_CAPABILITY_SET = set(ALLOWED_GENERATED_CAPABILITIES)


def _capability_policy_allowed_capabilities() -> list[str]:
    ordered = [
        "requests_fetch",
        "proxy_fetch",
        "extract_structured",
        "collect_links",
        "emit_capture",
        "emit_discovered_url",
        "browser_navigate",
        "browser_click",
        "browser_type",
        "browser_wait",
        "browser_scroll",
        "browser_screenshot",
        "schema_declaration",
    ]
    return [capability for capability in ordered if capability in _ALLOWED_CAPABILITY_SET]


_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def validate_generated_script_name(name: object) -> str:
    text = str(name or "").strip()
    if not _is_safe_identifier(text):
        raise ValueError("script_name must be a safe Python identifier")
    return text


def validate_generated_transport(transport: object) -> str:
    text = str(transport or "").strip()
    if text not in ALLOWED_GENERATED_TRANSPORTS:
        raise ValueError("transport must be an allowed generated-script transport")
    return text


def validate_generated_script_tables(script_tables: list[object]) -> list[str]:
    normalized = [str(table or "").strip() for table in script_tables]
    if not normalized or any(not _is_safe_identifier(table) for table in normalized):
        raise ValueError("script_tables must contain safe Python identifiers")
    return normalized


def build_generated_capability_policy(
    *,
    script_name: object,
    transport: object,
    script_tables: list[object],
    requested_capabilities: object,
    extraction_schema: object | None = None,
) -> dict[str, object]:
    requested = _normalize_requested_capabilities(requested_capabilities)
    transport_text = str(transport or "").strip()
    transport_required = list(ALLOWED_GENERATED_TRANSPORTS.get(transport_text, ()))
    unsupported = [capability for capability in requested if capability not in _ALLOWED_CAPABILITY_SET]
    missing_transport = [capability for capability in transport_required if capability not in requested]
    missing_extraction = "extract_structured" not in requested if extraction_schema is not None else False
    checks = {
        "transport_allowed": transport_text in ALLOWED_GENERATED_TRANSPORTS,
        "requested_capabilities_supported": not unsupported,
        "transport_capabilities_declared": not missing_transport,
        "script_name_safe": _is_safe_identifier(str(script_name or "").strip()),
        "script_tables_safe": _script_tables_are_safe(script_tables),
    }
    failures = []
    if not checks["script_name_safe"]:
        failures.append("script_name must be a safe Python identifier")
    if not checks["transport_allowed"]:
        failures.append("transport must be an allowed generated-script transport")
    if not checks["script_tables_safe"]:
        failures.append("script_tables must contain safe Python identifiers")
    for capability in unsupported:
        failures.append(f"unsupported capability: {capability}")
    for capability in missing_transport:
        failures.append(f"requested_capabilities must include transport capability: {capability}")
    if missing_extraction:
        failures.append("requested_capabilities must include extract_structured when extraction_schema is present")
    runtime_capabilities = _runtime_capabilities(requested)
    runtime_decision = evaluate_runtime_capability_policy(
        requested_capabilities=runtime_capabilities,
        runtime_mode=RuntimeMode.REQUESTS_ONLY,
    )
    return {
        "policy_version": POLICY_VERSION,
        "status": "allowed" if not failures else "blocked",
        "requested_capabilities": requested,
        "allowed_capabilities": _capability_policy_allowed_capabilities(),
        "blocked_capabilities": unsupported,
        "required_transport_capabilities": transport_required,
        "missing_transport_capabilities": missing_transport,
        "checks": checks,
        "failures": failures,
        "runtime_policy_version": runtime_decision.policy_version,
        "runtime_capabilities": runtime_capabilities,
        "non_runtime_capabilities": _non_runtime_capabilities(requested),
        "runtime_capability_decision": runtime_decision.as_dict(),
    }


def _normalize_requested_capabilities(value: object) -> list[str]:
    if not isinstance(value, list):
        raise ValueError("requested_capabilities must be a list")
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("requested_capabilities must contain non-empty strings")
        capability = item.strip()
        if capability not in normalized:
            normalized.append(capability)
    return normalized


def _runtime_capabilities(requested: list[str]) -> list[str]:
    return [capability for capability in requested if capability in RUNTIME_GENERATED_CAPABILITIES]


def _non_runtime_capabilities(requested: list[str]) -> list[str]:
    return [capability for capability in requested if capability in NON_RUNTIME_GENERATED_CAPABILITIES]


def _script_tables_are_safe(script_tables: list[object]) -> bool:
    if not isinstance(script_tables, list) or not script_tables:
        return False
    return all(_is_safe_identifier(str(table or "").strip()) for table in script_tables)


def _is_safe_identifier(value: str) -> bool:
    return bool(_SAFE_IDENTIFIER.fullmatch(value))
