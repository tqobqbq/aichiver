"""Value-safe bounds for optional Site-AI live-fetch request headers."""

from __future__ import annotations

import re
from collections.abc import Mapping


LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS = 8
LIVE_FETCH_REQUEST_HEADER_NAME_MAX_BYTES = 64
LIVE_FETCH_REQUEST_HEADER_VALUE_MAX_BYTES = 1024
LIVE_FETCH_REQUEST_HEADERS_MAX_BYTES = 4096
LIVE_FETCH_REQUEST_HEADER_NAME_PATTERN = r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$"
LIVE_FETCH_REQUEST_HEADER_VALUE_PATTERN = r"^[\x20-\x7e]+$"

_HEADER_NAME_RE = re.compile(LIVE_FETCH_REQUEST_HEADER_NAME_PATTERN)
_HEADER_VALUE_RE = re.compile(LIVE_FETCH_REQUEST_HEADER_VALUE_PATTERN)
_FORBIDDEN_HEADER_NAMES = frozenset(
    {
        # Authentication and session material must stay outside this anonymous
        # authoring-evidence surface.
        "authorization",
        "authentication-info",
        "cookie",
        "cookie2",
        "proxy-authenticate",
        "proxy-authentication-info",
        "proxy-authorization",
        "set-cookie",
        "set-cookie2",
        "www-authenticate",
        # HTTP hop-by-hop and request-framing fields.
        "connection",
        "cf-connecting-ip",
        "content-length",
        "content-type",
        "expect",
        "host",
        "keep-alive",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        # Common reverse-proxy routing and method-override controls.  The URL
        # argument, not a header, remains the sole network target authority.
        "forwarded",
        "max-forwards",
        "proxy",
        "via",
        "true-client-ip",
        "x-host",
        "x-forwarded",
        "x-http-method-override",
        "x-method-override",
        "x-real-ip",
        "x-rewrite-url",
    }
)
_FORBIDDEN_HEADER_PREFIXES = (
    "proxy-",
    "sec-websocket-",
    "x-forwarded-",
    "x-original-",
    "x-rewrite-",
)
_SENSITIVE_HEADER_COMPONENTS = frozenset(
    {
        "auth",
        "authentication",
        "authorization",
        "cookie",
        "credential",
        "key",
        "passwd",
        "password",
        "secret",
        "signature",
        "token",
    }
)
_SENSITIVE_COMPACT_MARKERS = (
    "apikey",
    "authentication",
    "authorization",
    "authkey",
    "authtoken",
    "csrftoken",
    "securitytoken",
    "sessiontoken",
    "signatureinput",
)


def validate_live_fetch_request_headers(
    value: object,
) -> tuple[dict[str, str], dict[str, object] | None]:
    """Return a detached safe header mapping or a value-free fixed error."""

    if value is None:
        return {}, None
    if not isinstance(value, Mapping):
        return {}, _request_header_error("wrong_shape")
    if not value:
        return {}, _request_header_error("empty")
    if len(value) > LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS:
        return {}, _request_header_error("too_many_headers")

    validated: dict[str, str] = {}
    normalized_names: set[str] = set()
    total_bytes = 0
    for raw_name, raw_value in value.items():
        if type(raw_name) is not str or type(raw_value) is not str:
            return {}, _request_header_error("wrong_shape")
        name_bytes = raw_name.encode("utf-8")
        value_bytes = raw_value.encode("utf-8")
        if (
            not name_bytes
            or len(name_bytes) > LIVE_FETCH_REQUEST_HEADER_NAME_MAX_BYTES
            or _HEADER_NAME_RE.fullmatch(raw_name) is None
        ):
            return {}, _request_header_error("invalid_name")
        normalized_name = raw_name.casefold()
        if normalized_name in normalized_names:
            return {}, _request_header_error("duplicate_name")
        if _forbidden_header_name(normalized_name):
            return {}, _request_header_error("forbidden_name")
        if (
            not value_bytes
            or len(value_bytes) > LIVE_FETCH_REQUEST_HEADER_VALUE_MAX_BYTES
            or _HEADER_VALUE_RE.fullmatch(raw_value) is None
        ):
            return {}, _request_header_error("invalid_value")
        # Count the actual HTTP/1 field-line shape.  HTTP/2 compression is not
        # used to weaken this deterministic authoring-input bound.
        total_bytes += len(name_bytes) + 2 + len(value_bytes) + 2
        if total_bytes > LIVE_FETCH_REQUEST_HEADERS_MAX_BYTES:
            return {}, _request_header_error("total_too_large")
        normalized_names.add(normalized_name)
        validated[raw_name] = raw_value
    return validated, None


def _forbidden_header_name(normalized_name: str) -> bool:
    if normalized_name in _FORBIDDEN_HEADER_NAMES or normalized_name.startswith(
        _FORBIDDEN_HEADER_PREFIXES
    ):
        return True
    components = frozenset(re.split(r"[-_]+", normalized_name))
    if components.intersection(_SENSITIVE_HEADER_COMPONENTS):
        return True
    compact = normalized_name.replace("-", "").replace("_", "")
    return any(marker in compact for marker in _SENSITIVE_COMPACT_MARKERS)


def _request_header_error(reason: str) -> dict[str, object]:
    return {
        "status": "error",
        "error": "invalid_request_headers",
        "reason": reason,
        "limits": {
            "maximum_items": LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS,
            "name_max_bytes": LIVE_FETCH_REQUEST_HEADER_NAME_MAX_BYTES,
            "value_max_bytes": LIVE_FETCH_REQUEST_HEADER_VALUE_MAX_BYTES,
            "total_max_bytes": LIVE_FETCH_REQUEST_HEADERS_MAX_BYTES,
        },
    }


__all__ = [
    "LIVE_FETCH_REQUEST_HEADER_MAX_ITEMS",
    "LIVE_FETCH_REQUEST_HEADER_NAME_MAX_BYTES",
    "LIVE_FETCH_REQUEST_HEADER_NAME_PATTERN",
    "LIVE_FETCH_REQUEST_HEADER_VALUE_MAX_BYTES",
    "LIVE_FETCH_REQUEST_HEADER_VALUE_PATTERN",
    "LIVE_FETCH_REQUEST_HEADERS_MAX_BYTES",
    "validate_live_fetch_request_headers",
]
