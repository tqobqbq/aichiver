from __future__ import annotations

from collections.abc import Mapping


_CLASS_ERROR_KIND_MAP = {
    "ConnectionError": "network_error",
    "FileNotFoundError": "not_found",
    "KeyError": "validation_error",
    "LookupError": "not_found",
    "PermissionError": "permission_denied",
    "RuntimeError": "runtime_error",
    "ScriptNotFoundError": "not_found",
    "SitePackageError": "site_ai_runtime_error",
    "SitePackageRuntimeError": "site_ai_runtime_error",
    "TimeoutError": "timeout",
    "ValueError": "validation_error",
}

_ALLOWED_ERROR_KINDS = {
    "auth_error",
    "challenge_blocked",
    "configuration_error",
    "conflict",
    "historical_acceptance_fail",
    "network_error",
    "not_found",
    "permission_denied",
    "quota_exhausted",
    "record_assert_fail",
    "render_assert_fail",
    "runtime_error",
    "script_error",
    "site_ai_runtime_error",
    "storage_error",
    "structure_assert_fail",
    "timeout",
    "unavailable",
    "unknown_route",
    "validation_error",
    "worker_error",
}

_ALLOWED_NEXT_ACTIONS = {
    "claim_handoff",
    "configure_handoff",
    "fix_request",
    "inspect_logs",
    "no_action",
    "regenerate_package",
    "retry_capture",
    "retry_later",
    "review_failure",
    "review_package",
    "submit_valid_token",
}


def failure_payload(
    *,
    status: str,
    error_kind: object,
    reason: object,
    next_action: object,
    extras: Mapping[str, object] | None = None,
) -> dict[str, object]:
    payload = {
        "status": status,
        "error_kind": normalize_error_kind(error_kind),
        "reason": normalize_token(reason, default="operation_failed"),
        "next_action": normalize_next_action(next_action),
    }
    if extras:
        payload.update(extras)
    return payload


def http_failure_detail(
    *,
    error_kind: object,
    reason: object,
    next_action: object,
    extras: Mapping[str, object] | None = None,
) -> dict[str, object]:
    return failure_payload(
        status="error",
        error_kind=error_kind,
        reason=reason,
        next_action=next_action,
        extras=extras,
    )


def exception_error_kind(exc: Exception) -> str:
    explicit = getattr(exc, "failure_kind", None) or getattr(exc, "error_kind", None)
    if explicit is not None:
        return normalize_error_kind(explicit)
    return normalize_error_kind(type(exc).__name__)


def normalize_error_kind(value: object) -> str:
    if isinstance(value, str):
        mapped = _CLASS_ERROR_KIND_MAP.get(value.strip())
        if mapped is not None:
            return mapped
    token = normalize_token(value, default="runtime_error")
    mapped = _CLASS_ERROR_KIND_MAP.get(token, token)
    return mapped if mapped in _ALLOWED_ERROR_KINDS else "runtime_error"


def normalize_next_action(value: object) -> str:
    token = normalize_token(value, default="inspect_logs")
    return token if token in _ALLOWED_NEXT_ACTIONS else "inspect_logs"


def normalize_token(value: object, *, default: str) -> str:
    if not isinstance(value, str):
        return default
    text = value.strip().lower().replace("-", "_")
    if not text or len(text) > 80:
        return default
    if not all(character.isalnum() or character == "_" for character in text):
        return default
    return text


__all__ = [
    "exception_error_kind",
    "failure_payload",
    "http_failure_detail",
    "normalize_error_kind",
    "normalize_next_action",
    "normalize_token",
]
