from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from email.message import Message

from webarchiver.http_content_type import normalize_request_content_type_header


DEFAULT_MULTIPART_BOUNDARY = (
    "----WebArchiver-7dfcb713a17e4c16b40b697a5558bb73d71003d2f5eebbe0"
)
_BOUNDARY_RE = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{1,70}$")
_FIXED_BOUNDARY_RE = re.compile(r"^[0-9A-Za-z'+\-._]{1,70}$")
_LINE_END_RE = re.compile(rb"\r\n|\r|\n")


@dataclass(frozen=True, slots=True)
class NormalizedRequestIdentity:
    content_type: str
    body: bytes


@dataclass(frozen=True, slots=True)
class _ParsedContentType:
    normalized: str
    media_type: str
    parameters: tuple[tuple[str, str], ...]
    boundary: str | None

    @property
    def is_multipart(self) -> bool:
        return self.media_type.startswith("multipart/")


def normalize_request_identity(
    content_type: str,
    body: bytes,
    *,
    fixed_boundary: str | None = None,
) -> NormalizedRequestIdentity:
    """Return the byte-exact persisted identity for an HTTP request body.

    Non-multipart bodies are unchanged. For multipart, ``fixed_boundary`` is
    required: delimiter lines are rewritten to that deployment-wide value and
    the random boundary parameter is removed from persisted Content-Type.
    """

    if not isinstance(body, bytes):
        raise TypeError("request body must be bytes")
    parsed = _parse_content_type(content_type)
    if not parsed.is_multipart:
        return NormalizedRequestIdentity(parsed.normalized, body)

    replacement = validate_multipart_boundary(fixed_boundary, fixed=True)
    source = parsed.boundary
    if source is None:
        raise ValueError(
            "multipart Content-Type must include exactly one boundary parameter"
        )
    normalized_body = _replace_multipart_delimiters(
        body,
        source_boundary=source,
        fixed_boundary=replacement,
    )
    return NormalizedRequestIdentity(
        _multipart_content_type_without_boundary(parsed),
        normalized_body,
    )


def generate_multipart_boundary() -> str:
    """Generate a high-entropy deployment boundary that needs no MIME quoting."""

    return f"----WebArchiver-{secrets.token_hex(24)}"


def normalize_request_content_type_identity(
    content_type: str,
    *,
    fixed_boundary: str | None = None,
) -> str:
    """Return the persisted request Content-Type identity without body bytes.

    Multipart input requires ``fixed_boundary`` even though the configured
    value is deliberately absent from the returned Content-Type identity.
    """

    parsed = _parse_content_type(content_type)
    if not parsed.is_multipart:
        return parsed.normalized
    validate_multipart_boundary(fixed_boundary, fixed=True)
    if parsed.boundary is None:
        raise ValueError(
            "multipart Content-Type must include exactly one boundary parameter"
        )
    return _multipart_content_type_without_boundary(parsed)


def validate_multipart_boundary(
    value: object,
    *,
    fixed: bool = False,
) -> str:
    """Validate an RFC 2046 boundary, or the stricter configured boundary."""

    if not isinstance(value, str) or not value:
        raise ValueError("multipart boundary must be a non-empty string")
    try:
        value.encode("ascii")
    except UnicodeEncodeError as exc:
        raise ValueError("multipart boundary must contain only ASCII characters") from exc
    pattern = _FIXED_BOUNDARY_RE if fixed else _BOUNDARY_RE
    if pattern.fullmatch(value) is None or value.endswith(" "):
        kind = "configured multipart boundary" if fixed else "multipart boundary"
        raise ValueError(f"{kind} contains invalid characters or exceeds 70 bytes")
    return value


def _parse_content_type(value: object) -> _ParsedContentType:
    normalized = normalize_request_content_type_header(value)
    if normalized is None:
        raise ValueError("request body content type must not be empty")

    message = Message()
    message["content-type"] = normalized
    raw_parameters = message.get_params(header="content-type", unquote=False)
    if not raw_parameters:
        raise ValueError("request body content type must not be empty")
    media_type = str(raw_parameters[0][0]).strip().lower()
    parameters = tuple(
        (str(name).strip().lower(), "" if raw is None else str(raw).strip())
        for name, raw in raw_parameters[1:]
    )
    boundary_parameters = [item for item in parameters if item[0] == "boundary"]
    boundary = None
    if boundary_parameters:
        if len(boundary_parameters) != 1:
            raise ValueError(
                "multipart Content-Type must include exactly one boundary parameter"
            )
        boundary = message.get_boundary()
        boundary = validate_multipart_boundary(boundary)
    return _ParsedContentType(
        normalized=normalized,
        media_type=media_type,
        parameters=parameters,
        boundary=boundary,
    )


def _multipart_content_type_without_boundary(parsed: _ParsedContentType) -> str:
    parameters = sorted(
        (name, value)
        for name, value in parsed.parameters
        if name != "boundary"
    )
    normalized = "; ".join(
        [parsed.media_type, *(f"{name}={value}" for name, value in parameters)]
    )
    if len(normalized) > 255:
        raise ValueError(
            "Content-Type must be at most 255 characters after normalization"
        )
    return normalized


def _replace_multipart_delimiters(
    body: bytes,
    *,
    source_boundary: str,
    fixed_boundary: str,
) -> bytes:
    source_prefix = b"--" + source_boundary.encode("ascii")
    fixed_prefix = b"--" + fixed_boundary.encode("ascii")
    output: list[bytes] = []
    delimiter_count = 0
    closing_seen = False

    for line, ending in _iter_lines(body):
        replacement = None if closing_seen else _delimiter_suffix(line, source_prefix)
        if replacement is not None:
            is_closing, suffix = replacement
            output.append(fixed_prefix + suffix + ending)
            delimiter_count += 1
            closing_seen = is_closing
        else:
            output.append(line + ending)

    if delimiter_count == 0 or not closing_seen:
        raise ValueError(
            "multipart body must contain a complete boundary-delimited MIME body"
        )
    return b"".join(output)


def _iter_lines(body: bytes):
    start = 0
    for match in _LINE_END_RE.finditer(body):
        yield body[start : match.start()], match.group()
        start = match.end()
    if start < len(body) or not body:
        yield body[start:], b""


def _delimiter_suffix(
    line: bytes,
    source_prefix: bytes,
) -> tuple[bool, bytes] | None:
    if not line.startswith(source_prefix):
        return None
    suffix = line[len(source_prefix) :]
    closing = suffix.startswith(b"--")
    padding = suffix[2:] if closing else suffix
    if padding.strip(b" \t"):
        return None
    return closing, suffix


__all__ = [
    "DEFAULT_MULTIPART_BOUNDARY",
    "NormalizedRequestIdentity",
    "generate_multipart_boundary",
    "normalize_request_content_type_identity",
    "normalize_request_identity",
    "validate_multipart_boundary",
]
