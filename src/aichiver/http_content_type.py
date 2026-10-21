from __future__ import annotations

import json
import re
from email.message import Message


CONTENT_TYPE_MAX_BYTES = 1_024
# Internal response metadata has its own budget; a maximal valid HTTP
# Content-Type still has room for Content-Encoding in the indexed codebook.
RESPONSE_CONTENT_TYPE_IDENTITY_MAX_BYTES = 2_048
REQUEST_CONTENT_TYPE_MAX_LENGTH = 255
_HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_RFC2231_PARAMETER_RE = re.compile(r"^.+\*(?:[0-9]+\*?)?$")
_PERSISTED_TOP_BOUNDARY_MARKER = "boundary"
_RESPONSE_ENCODING_MARKER = "content-encoding:"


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
    for raw_name in _raw_parameter_names(stripped):
        # ``Message.get_params`` applies RFC 2231 decoding before returning
        # its values.  In particular, it merges continuation fields and turns
        # extended values into tuples.  Serializing those decoded objects
        # would silently change the persisted header identity, so reject the
        # ambiguous syntax instead of pretending it is an ordinary parameter.
        if _RFC2231_PARAMETER_RE.fullmatch(raw_name):
            raise ValueError(
                "RFC 2231 extended or continuation Content-Type parameters "
                "are not supported"
            )

    normalized_parameters: list[tuple[str, str]] = []
    seen_names: set[str] = set()
    for raw_name, raw_value in parameters[1:]:
        name = str(raw_name).strip().lower()
        if not name or _HTTP_TOKEN_RE.fullmatch(name) is None:
            raise ValueError("Content-Type parameter name must be an HTTP token")
        if name in seen_names:
            if name == "boundary" and media_type.startswith("multipart/"):
                raise ValueError(
                    "multipart Content-Type must include exactly one boundary parameter"
                )
            raise ValueError(f"Content-Type contains duplicate parameter name: {name}")
        seen_names.add(name)
        value_text = "" if raw_value is None else str(raw_value).strip()
        normalized_parameters.append((name, value_text))
    normalized_parameters.sort(key=lambda item: item[0])
    normalized = [
        media_type,
        *(f"{name}={value_text}" for name, value_text in normalized_parameters),
    ]
    normalized_value = "; ".join(normalized)
    if len(normalized_value.encode("utf-8")) > CONTENT_TYPE_MAX_BYTES:
        raise ValueError(
            "Content-Type must be at most "
            f"{CONTENT_TYPE_MAX_BYTES} UTF-8 bytes after normalization"
        )
    return normalized_value


def _raw_parameter_segments(value: str) -> tuple[str, ...]:
    """Split Content-Type parameters without splitting quoted values."""

    segments: list[str] = []
    start = 0
    quoted = False
    escaped = False
    for index, character in enumerate(value):
        if quoted:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quoted = False
        elif character == '"':
            quoted = True
        elif character == ";":
            segments.append(value[start:index])
            start = index + 1
    segments.append(value[start:])
    return tuple(segments)


def _raw_parameter_names(value: str) -> tuple[str, ...]:
    """Return pre-RFC-2231 parameter names without decoding their values."""

    names: list[str] = []
    for segment in _raw_parameter_segments(value)[1:]:
        name, separator, _raw_value = segment.partition("=")
        if separator:
            names.append(name.strip().lower())
    return tuple(names)


def encode_persisted_content_type_identity(
    content_type_without_boundary: str,
) -> str:
    """Mark a parsed, normalized header after removing its valid source boundary."""
    marked = f"{content_type_without_boundary}; {_PERSISTED_TOP_BOUNDARY_MARKER}"
    if len(marked.encode("utf-8")) > CONTENT_TYPE_MAX_BYTES:
        raise ValueError(
            "Content-Type must be at most "
            f"{CONTENT_TYPE_MAX_BYTES} UTF-8 bytes after normalization"
        )
    return marked


def split_persisted_content_type_identity(value: object) -> tuple[str, bool]:
    """Return the boundaryless header name and top-level-boundary presence."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError("persisted Content-Type identity must not be empty")
    # Validate the original bytes-as-text before removing the internal marker;
    # otherwise CR/LF surrounding the marker could disappear during ``strip``
    # and turn an invalid external-looking value into a trusted identity.
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("Content-Type must not contain control characters")

    segments = _raw_parameter_segments(value.strip())
    ordinary_segments = [segments[0]]
    marker_count = 0
    for segment in segments[1:]:
        raw_name, separator, _raw_value = segment.partition("=")
        name = raw_name.strip().lower()
        if name != _PERSISTED_TOP_BOUNDARY_MARKER:
            ordinary_segments.append(segment)
            continue
        if separator:
            raise ValueError(
                "persisted Content-Type identity must not contain a boundary value"
            )
        marker_count += 1

    if marker_count > 1:
        raise ValueError(
            "persisted Content-Type identity must contain at most one boundary marker"
        )
    normalized = normalize_content_type_header(";".join(ordinary_segments))
    if normalized is None:
        raise ValueError("persisted Content-Type identity must not be empty")
    return normalized, marker_count == 1


def encode_response_content_type_identity(content_type: str, content_encoding: str | None) -> str:
    """Store entity metadata in the existing Content-Type codebook.

    Unlike request identities, response boundaries remain unchanged. The
    colon marks internal metadata that cannot collide with a valid external
    parameter name; JSON quoting preserves even malformed encoding values.
    """
    normalized = normalize_content_type_header(content_type)
    if normalized is None:
        raise ValueError("response Content-Type must not be empty")
    if content_encoding is None:
        return normalized
    identity = f"{normalized}; {_RESPONSE_ENCODING_MARKER}{json.dumps(content_encoding)}"
    _validate_response_identity(identity)
    return identity


def split_response_content_type_identity(value: str) -> tuple[str, str | None]:
    """Return an HTTP Content-Type and its separately declared content coding."""
    _validate_response_identity(value)
    segments = _raw_parameter_segments(value)
    ordinary = [segments[0]]
    encodings = []
    for segment in segments[1:]:
        stripped = segment.strip()
        if stripped.casefold().startswith(_RESPONSE_ENCODING_MARKER):
            encoding = json.loads(stripped[len(_RESPONSE_ENCODING_MARKER):])
            if not isinstance(encoding, str):
                raise ValueError("response content encoding metadata must be text")
            encodings.append(encoding)
        else:
            ordinary.append(segment)
    if len(encodings) > 1:
        raise ValueError("response Content-Type has duplicate encoding metadata")
    normalized = normalize_content_type_header(";".join(ordinary))
    if normalized is None:
        raise ValueError("response Content-Type must not be empty")
    return normalized, encodings[0] if encodings else None


def _validate_response_identity(value: str) -> None:
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("response Content-Type identity must not contain control characters")
    if len(value.encode("utf-8")) > RESPONSE_CONTENT_TYPE_IDENTITY_MAX_BYTES:
        raise ValueError(
            f"response Content-Type identity must be at most {RESPONSE_CONTENT_TYPE_IDENTITY_MAX_BYTES} UTF-8 bytes"
        )


def normalize_request_content_type_header(value: object) -> str | None:
    """Normalize a caller-controlled request Content-Type for persistence."""

    normalized = normalize_content_type_header(value)
    if normalized is not None and len(normalized) > REQUEST_CONTENT_TYPE_MAX_LENGTH:
        raise ValueError(
            "Content-Type must be at most "
            f"{REQUEST_CONTENT_TYPE_MAX_LENGTH} characters after normalization"
        )
    return normalized


def normalize_response_content_type_header(value: object) -> str | None:
    """Treat an invalid external response header as unknown, without guessing.

    Transport adapters retain the original value in FetchedResponse.headers.
    Caller-supplied request and replacement-content metadata remain strict.
    """
    try:
        return normalize_content_type_header(value)
    except ValueError:
        return None


__all__ = [
    "CONTENT_TYPE_MAX_BYTES",
    "REQUEST_CONTENT_TYPE_MAX_LENGTH",
    "RESPONSE_CONTENT_TYPE_IDENTITY_MAX_BYTES",
    "encode_persisted_content_type_identity",
    "encode_response_content_type_identity",
    "normalize_content_type_header",
    "normalize_request_content_type_header",
    "normalize_response_content_type_header",
    "split_persisted_content_type_identity",
    "split_response_content_type_identity",
]
