from __future__ import annotations

import re
from email.message import Message


REQUEST_CONTENT_TYPE_MAX_LENGTH = 255
_HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")


def normalize_content_type_header(value: object) -> str | None:
    """Canonicalize Content-Type syntax without changing parameter values.

    Media types and parameter names are case-insensitive, while parameter values
    such as multipart boundaries can be case-sensitive and must be preserved.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("Content-Type must not contain control characters")

    stripped = value.strip()
    raw_media_type = stripped.split(";", 1)[0].strip()
    media_parts = raw_media_type.split("/")
    if (
        len(media_parts) != 2
        or not all(_HTTP_TOKEN_RE.fullmatch(part) for part in media_parts)
    ):
        raise ValueError("Content-Type media type must use type/subtype tokens")

    message = Message()
    message["content-type"] = stripped
    parameters = message.get_params(header="content-type", unquote=False)
    if not parameters:
        return None

    media_type = str(parameters[0][0]).strip().lower()
    if not media_type:
        return None
    normalized = [media_type]
    for raw_name, raw_value in parameters[1:]:
        name = str(raw_name).strip().lower()
        if not name or _HTTP_TOKEN_RE.fullmatch(name) is None:
            raise ValueError("Content-Type parameter name must be an HTTP token")
        value_text = "" if raw_value is None else str(raw_value).strip()
        normalized.append(f"{name}={value_text}")
    return "; ".join(normalized)


def normalize_request_content_type_header(value: object) -> str | None:
    """Normalize a caller-controlled request Content-Type for persistence."""

    normalized = normalize_content_type_header(value)
    if normalized is not None and len(normalized) > REQUEST_CONTENT_TYPE_MAX_LENGTH:
        raise ValueError(
            "Content-Type must be at most "
            f"{REQUEST_CONTENT_TYPE_MAX_LENGTH} characters after normalization"
        )
    return normalized


def content_type_media_type(value: object) -> str | None:
    normalized = normalize_content_type_header(value)
    if normalized is None:
        return None
    return normalized.split(";", 1)[0]


__all__ = [
    "REQUEST_CONTENT_TYPE_MAX_LENGTH",
    "content_type_media_type",
    "normalize_content_type_header",
    "normalize_request_content_type_header",
]
