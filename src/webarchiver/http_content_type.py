from __future__ import annotations

import re
from email.message import Message


CONTENT_TYPE_MAX_BYTES = 1_024
REQUEST_CONTENT_TYPE_MAX_LENGTH = 255
_HTTP_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_RFC2231_PARAMETER_RE = re.compile(r"^.+\*(?:[0-9]+\*?)?$")
_PERSISTED_TOP_BOUNDARY_MARKER = "boundary"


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
    content_type_without_boundary: object,
    *,
    has_top_boundary: bool,
) -> str:
    """Encode boundary presence without persisting its deployment-local value.

    ``content_type_without_boundary`` must already represent the header after
    source-boundary removal.  A caller may not use a naked marker as a shortcut:
    only the explicit boolean can add the internal ``; boundary`` marker.  This
    keeps an untrusted empty or naked source parameter from becoming a valid
    archival boundary by accident.
    """

    if not isinstance(has_top_boundary, bool):
        raise TypeError("has_top_boundary must be a boolean")
    normalized, marker_present = _normalize_persisted_content_type_identity(
        content_type_without_boundary,
        allow_marker=False,
    )
    if normalized is None:
        raise ValueError("persisted Content-Type identity must not be empty")
    assert marker_present is False
    if not has_top_boundary:
        return normalized
    return _append_persisted_boundary_marker(normalized)


def normalize_persisted_content_type_identity(value: object) -> str | None:
    """Canonicalize a trusted codebook identity, preserving its bare marker.

    This parser is for internal persisted identities only.  External HTTP
    headers must continue through :func:`normalize_content_type_header`, where
    a naked or empty boundary is not treated as a usable source boundary.
    Boundary values are forbidden here so the codebook can never retain the
    configured project boundary (or any remote boundary value).
    """

    normalized, marker_present = _normalize_persisted_content_type_identity(
        value,
        allow_marker=True,
    )
    if normalized is None or not marker_present:
        return normalized
    return _append_persisted_boundary_marker(normalized)


def split_persisted_content_type_identity(value: object) -> tuple[str, bool]:
    """Return the boundaryless header name and top-level-boundary presence."""

    normalized, marker_present = _normalize_persisted_content_type_identity(
        value,
        allow_marker=True,
    )
    if normalized is None:
        raise ValueError("persisted Content-Type identity must not be empty")
    return normalized, marker_present


def _normalize_persisted_content_type_identity(
    value: object,
    *,
    allow_marker: bool,
) -> tuple[str | None, bool]:
    if not isinstance(value, str) or not value.strip():
        return None, False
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
    if marker_count and not allow_marker:
        raise ValueError(
            "boundary marker may only be added through the explicit presence flag"
        )

    normalized = normalize_content_type_header(";".join(ordinary_segments))
    return normalized, marker_count == 1


def _append_persisted_boundary_marker(normalized: str) -> str:
    marked = f"{normalized}; {_PERSISTED_TOP_BOUNDARY_MARKER}"
    if len(marked.encode("utf-8")) > CONTENT_TYPE_MAX_BYTES:
        raise ValueError(
            "Content-Type must be at most "
            f"{CONTENT_TYPE_MAX_BYTES} UTF-8 bytes after normalization"
        )
    return marked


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
    "CONTENT_TYPE_MAX_BYTES",
    "REQUEST_CONTENT_TYPE_MAX_LENGTH",
    "content_type_media_type",
    "encode_persisted_content_type_identity",
    "normalize_content_type_header",
    "normalize_persisted_content_type_identity",
    "normalize_request_content_type_header",
    "split_persisted_content_type_identity",
]
