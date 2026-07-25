from __future__ import annotations

import re

from webarchiver.script_runtime.capabilities import (
    ALL_CAPABILITIES,
    RuntimeMode,
    evaluate_runtime_capability_policy,
)

POLICY_VERSION = "2026-07-25.1"
REQUIRED_GENERATED_CAPABILITIES = ("requests_fetch",)
NON_RUNTIME_GENERATED_CAPABILITIES = frozenset({"schema_declaration"})
ALLOWED_GENERATED_CAPABILITIES = (
    *ALL_CAPABILITIES,
    *sorted(NON_RUNTIME_GENERATED_CAPABILITIES),
)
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


def validate_generated_script_tables(script_tables: list[object]) -> list[str]:
    normalized = [str(table or "").strip() for table in script_tables]
    if not normalized or any(not _is_safe_identifier(table) for table in normalized):
        raise ValueError("script_tables must contain safe Python identifiers")
    return normalized


def required_generated_capabilities(
    extraction_schema: object | None = None,
) -> list[str]:
    required = list(REQUIRED_GENERATED_CAPABILITIES)
    if extraction_schema is not None:
        required.append("extract_structured")
    return required


def build_generated_capability_policy(
    *,
    script_name: object,
    script_tables: list[object],
    requested_capabilities: object,
    extraction_schema: object | None = None,
) -> dict[str, object]:
    requested = _normalize_requested_capabilities(requested_capabilities)
    required = required_generated_capabilities(extraction_schema)
    unsupported = [
        capability
        for capability in requested
        if capability not in _ALLOWED_CAPABILITY_SET
    ]
    missing_required = [
        capability for capability in required if capability not in requested
    ]
    checks = {
        "requested_capabilities_supported": not unsupported,
        "required_capabilities_declared": not missing_required,
        "script_name_safe": _is_safe_identifier(str(script_name or "").strip()),
        "script_tables_safe": _script_tables_are_safe(script_tables),
    }
    failures = []
    if not checks["script_name_safe"]:
        failures.append("script_name must be a safe Python identifier")
    if not checks["script_tables_safe"]:
        failures.append("script_tables must contain safe Python identifiers")
    for capability in unsupported:
        failures.append(f"unsupported capability: {capability}")
    for capability in missing_required:
        failures.append(
            f"requested_capabilities must include required capability: {capability}"
        )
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
        "required_capabilities": required,
        "missing_required_capabilities": missing_required,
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
