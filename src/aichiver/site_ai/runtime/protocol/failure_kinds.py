"""Low-cardinality failure kinds shared by runtime and application edges."""

from __future__ import annotations

FAILURE_KINDS = frozenset(
    {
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
)

_CLASS_ERROR_KIND_MAP = {
    "ConnectError": "network_error",
    "ConnectionError": "network_error",
    "ConnectTimeout": "timeout",
    "FileNotFoundError": "not_found",
    "KeyError": "validation_error",
    "LookupError": "not_found",
    "NetworkError": "network_error",
    "PermissionError": "permission_denied",
    "PoolTimeout": "timeout",
    "ProxyError": "network_error",
    "ReadError": "network_error",
    "ReadTimeout": "timeout",
    "RemoteProtocolError": "network_error",
    "RuntimeError": "runtime_error",
    "ScriptNotFoundError": "not_found",
    "SitePackageError": "site_ai_runtime_error",
    "SitePackageRuntimeError": "site_ai_runtime_error",
    "TimeoutError": "timeout",
    "TimeoutException": "timeout",
    "ValueError": "validation_error",
    "WriteError": "network_error",
    "WriteTimeout": "timeout",
}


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
    token = normalize_failure_token(value, default="runtime_error")
    mapped = _CLASS_ERROR_KIND_MAP.get(token, token)
    return mapped if mapped in FAILURE_KINDS else "runtime_error"


def normalize_failure_token(value: object, *, default: str) -> str:
    if not isinstance(value, str):
        return default
    text = value.strip().lower().replace("-", "_")
    if not text or len(text) > 80:
        return default
    if not all(character.isalnum() or character == "_" for character in text):
        return default
    return text


__all__ = [
    "FAILURE_KINDS",
    "exception_error_kind",
    "normalize_error_kind",
    "normalize_failure_token",
]
