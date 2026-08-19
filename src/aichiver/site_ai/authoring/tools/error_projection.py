from __future__ import annotations

import re
from urllib.parse import urlsplit

from aichiver.site_ai.authoring.tools.draft_files import (
    DRAFT_FILE_PATCH_MAX_MATCH_COUNT,
    DRAFT_FILE_PATCH_MAX_REPLACEMENTS,
    DRAFT_PATCH_CARDINALITY_RECOVERY,
    DRAFT_PATCH_CONFLICT_REASON_CODES,
    DraftFileConflictError,
)
from aichiver.site_ai.runtime.protocol.failure_kinds import exception_error_kind

_MODEL_ERROR_MESSAGE_MAX_CHARS = 300
_MODEL_ERROR_CONTEXT_KEYS = frozenset(
    {
        "compile_error",
        "decode_error",
        "error",
        "errors",
        "extraction_errors",
        "failure",
        "failures",
        "governance_error",
        "issue",
        "issues",
        "last_error",
        "record_schema_error",
        "repair_error",
        "runtime_contract_issues",
    }
)
_MODEL_ERROR_STATUSES = frozenset(
    {"error", "failed", "failure", "invalid", "validation_failed"}
)
_ENV_CONNECTION_RE = re.compile(r"""(?ix)
    \b
    (?P<name>
        (?:[A-Z][A-Z0-9_]*_)?
        (?:
            ALL_PROXY|CONNECTION_STRING|DATABASE_DSN|DATABASE_URL|DB_DSN|DB_URI|
            DB_URL|HTTP_PROXY|HTTPS_PROXY|MONGODB_URI|NO_PROXY|REDIS_URL|
            SQLALCHEMY_DATABASE_URI
        )
    )
    \s*=\s*
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s]+)
    """)
_DATABASE_DSN_RE = re.compile(r"""(?ix)
    \b(?:
        cockroachdb|mariadb|mongodb(?:\+srv)?|mssql|mysql|oracle|
        postgres(?:ql)?|redis|rediss|sqlite
    )
    (?:\+[a-z0-9_.-]+)?://[^\s'"<>]+
    """)
_URL_USERINFO_RE = re.compile(r"(?i)\b(?P<scheme>[a-z][a-z0-9+.-]*://)[^/\s]+@")
_URL_QUERY_SECRET_RE = re.compile(
    r"(?i)(?P<label>[?&](?:access_token|api_key|key|password|passwd|secret|signature|token)=)[^&#\s]+"
)
_NAMED_SECRET_RE = re.compile(r"""(?ix)
    \b(?P<label>authorization|api[_-]?key|password|passwd|secret|token)
    \s*(?:=|:)\s*
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)
    """)
_CONNECTION_VALUE_RE = re.compile(r"""(?ix)
    \b(?P<label>
        data\s+source|database|dbname|host|hostname|initial\s+catalog|password|
        passwd|port|pwd|server|uid|user(?:\s+id|name)?
    )
    \s*=\s*
    (?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;]+)
    """)
_PROXY_URL_RE = re.compile(r"""(?ix)
    (?P<label>\bproxy\b(?:\s+(?:endpoint|host|server|url))?\s*(?:=|:|at|is|via)?\s*)
    (?:https?|socks4a?|socks5h?)://[^\s'"<>]+
    """)
_PROXY_ENDPOINT_RE = re.compile(r"""(?ix)
    (?P<label>\bproxy\b(?:\s+(?:endpoint|host|server))?\s*(?:=|:|at|is|via)?\s*)
    (?:
        (?:
            \[[0-9a-f:.]+\]|localhost|(?:\d{1,3}\.){3}\d{1,3}|
            [a-z0-9-]+(?:\.[a-z0-9-]+)+
        )(?::\d{1,5})?
        |
        [a-z0-9-]+:\d{1,5}
    )
    """)
_SERVER_AT_RE = re.compile(r"""(?ix)
    (?P<label>\b(?:host|proxy|server)\s+(?:at|is)\s*)
    (?:"[^"]+"|'[^']+'|\[[0-9a-f:.]+\]|[a-z0-9.-]+)
    """)
_NETWORK_ENDPOINT_RE = re.compile(r"""(?ix)
    (?<![\w.])
    (?:
        \[[0-9a-f:.]+\]|localhost|(?:\d{1,3}\.){3}\d{1,3}|
        [a-z0-9-]+(?:\.[a-z0-9-]+)+
    ):\d{1,5}\b
    """)
_IP_ADDRESS_RE = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_LABELED_PORT_RE = re.compile(r"(?i)\b(?P<label>port\s*(?:=|:|is)?\s*)\d{1,5}\b")
_HTTP_URL_RE = re.compile(r"(?i)\bhttps?://[^\s'\"<>]+")
_FILE_URL_RE = re.compile(r"""(?i)\bfile:(?://)?/[^\s'"<>]+""")
_QUOTED_ABSOLUTE_PATH_RE = re.compile(
    r"(?P<quote>['\"])(?:/(?!/)[^'\"\r\n]+|[a-zA-Z]:\\[^'\"\r\n]+|\\\\[^'\"\r\n]+)(?P=quote)"
)
_WINDOWS_ABSOLUTE_PATH_RE = re.compile(r"(?i)(?<![\w])(?:[a-z]:\\|\\\\)[^\s'\"<>|]+")
_UNIX_ABSOLUTE_PATH_RE = re.compile(
    r"(?<![:/a-zA-Z0-9_.-])/(?!/)(?:[a-zA-Z0-9._~+@%=-]+/)*[a-zA-Z0-9._~+@%=-]+"
)
_SECRET_TOKEN_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35})\b"
)


def scrub_model_error_message(
    value: object,
    *,
    max_chars: int = _MODEL_ERROR_MESSAGE_MAX_CHARS,
) -> str:
    """Return one bounded diagnostic without host paths or connection material."""

    message = str(value or "")
    message = _ENV_CONNECTION_RE.sub(
        lambda match: f"{match.group('name')}=[environment-value-redacted]",
        message,
    )
    message = _DATABASE_DSN_RE.sub("[database-connection-redacted]", message)
    message = _PROXY_URL_RE.sub(
        lambda match: f"{match.group('label')}[proxy-endpoint-redacted]",
        message,
    )
    message = _PROXY_ENDPOINT_RE.sub(
        lambda match: f"{match.group('label')}[proxy-endpoint-redacted]",
        message,
    )
    message = _URL_USERINFO_RE.sub(
        lambda match: f"{match.group('scheme')}[userinfo-redacted]@",
        message,
    )
    message = _URL_QUERY_SECRET_RE.sub(
        lambda match: f"{match.group('label')}[redacted]",
        message,
    )
    message, protected_http_urls = _protect_http_urls(message)
    message = _NAMED_SECRET_RE.sub(
        lambda match: f"{match.group('label')}=[redacted]",
        message,
    )
    message = _CONNECTION_VALUE_RE.sub(
        lambda match: f"{match.group('label')}=[connection-value-redacted]",
        message,
    )
    message = _SERVER_AT_RE.sub(
        lambda match: f"{match.group('label')}[network-endpoint-redacted]",
        message,
    )
    message = _NETWORK_ENDPOINT_RE.sub("[network-endpoint-redacted]", message)
    message = _IP_ADDRESS_RE.sub("[ip-address-redacted]", message)
    message = _LABELED_PORT_RE.sub(
        lambda match: f"{match.group('label')}[redacted]",
        message,
    )
    message = _FILE_URL_RE.sub("[absolute-path-redacted]", message)
    message = _QUOTED_ABSOLUTE_PATH_RE.sub(
        lambda match: f"{match.group('quote')}[absolute-path-redacted]{match.group('quote')}",
        message,
    )
    message = _WINDOWS_ABSOLUTE_PATH_RE.sub("[absolute-path-redacted]", message)
    message = _UNIX_ABSOLUTE_PATH_RE.sub("[absolute-path-redacted]", message)
    message = _SECRET_TOKEN_RE.sub("[secret-redacted]", message)
    for marker, url in protected_http_urls:
        message = message.replace(marker, url)
    message = " ".join(message.split())
    if not message:
        message = "tool execution failed; inspect the error category and arguments"
    return message[: max(1, int(max_chars))]


def _protect_http_urls(value: str) -> tuple[str, list[tuple[str, str]]]:
    protected: list[tuple[str, str]] = []
    marker_prefix = "WAHTTPURLPROTECTED"
    while marker_prefix in value:
        marker_prefix += "X"

    def protect(match: re.Match[str]) -> str:
        url = match.group(0)
        try:
            parsed = urlsplit(url)
        except ValueError:
            return url
        if parsed.scheme.casefold() not in {"http", "https"} or not parsed.netloc:
            return url
        marker = f"{marker_prefix}{len(protected):06d}"
        protected.append((marker, url))
        return marker

    return _HTTP_URL_RE.sub(protect, value), protected


def scrub_model_error_payload(payload: dict[str, object]) -> dict[str, object]:
    """Copy a tool result while scrubbing strings only in error contexts."""

    def scrub(value: object, *, in_error_context: bool) -> object:
        if isinstance(value, dict):
            status = str(value.get("status") or "").strip().casefold()
            node_is_error = (
                in_error_context
                or status in _MODEL_ERROR_STATUSES
                or status.startswith("invalid_")
                or status.endswith("_failed")
                or ("error" in value and value.get("error") not in (None, "", False))
            )
            return {
                key: scrub(
                    item,
                    in_error_context=(
                        node_is_error
                        or str(key).strip().casefold() in _MODEL_ERROR_CONTEXT_KEYS
                    ),
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [scrub(item, in_error_context=in_error_context) for item in value]
        if isinstance(value, tuple):
            return tuple(
                scrub(item, in_error_context=in_error_context) for item in value
            )
        if isinstance(value, str) and in_error_context:
            return scrub_model_error_message(value)
        return value

    scrubbed = scrub(payload, in_error_context=False)
    assert isinstance(scrubbed, dict)
    return scrubbed


def model_safe_exception_payload(exc: Exception) -> dict[str, object]:
    payload: dict[str, object] = {
        "status": "error",
        "error": type(exc).__name__,
        "category": exception_error_kind(exc),
        "message": scrub_model_error_message(exc),
    }
    if isinstance(exc, DraftFileConflictError):
        reason_code = exc.reason_code
        path = exc.path
        if reason_code in DRAFT_PATCH_CONFLICT_REASON_CODES and path is not None:
            payload["reason_code"] = reason_code
            payload["path"] = path
            if reason_code == "replacement_cardinality_mismatch":
                replacement_index = exc.replacement_index
                match_count = exc.match_count
                if (
                    type(replacement_index) is int
                    and 0 <= replacement_index < DRAFT_FILE_PATCH_MAX_REPLACEMENTS
                    and type(match_count) is int
                    and 0 <= match_count <= DRAFT_FILE_PATCH_MAX_MATCH_COUNT
                ):
                    payload["replacement_index"] = replacement_index
                    payload["match_count"] = match_count
                    payload["recovery"] = DRAFT_PATCH_CARDINALITY_RECOVERY
    return payload


__all__ = [
    "model_safe_exception_payload",
    "scrub_model_error_message",
    "scrub_model_error_payload",
]
