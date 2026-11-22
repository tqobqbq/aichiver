from __future__ import annotations

import re
from dataclasses import dataclass
from email.message import Message

from aichiver.http_content_type import (
    CONTENT_TYPE_MAX_BYTES,
    encode_persisted_content_type_identity,
    normalize_content_type_header,
)


# Canonical POST request bodies carry this boundary instead of the sender's
# random one, so equal requests share one identity. It needs no MIME quoting.
MULTIPART_BOUNDARY = (
    "----Aichiver-v1-7dfcb713a17e4c16b40b697a5558bb73d71003d2f5eebbe0"
)
_BOUNDARY_RE = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{1,70}$")
_HEADER_FIELD_NAME_RE = re.compile(rb"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_LINE_END_RE = re.compile(rb"\r\n|\n")
_MAX_CANONICAL_BOUNDARIES = 1_000_000
_MAX_ACTIVE_MULTIPART_DEPTH = 128
_MAX_PART_HEADER_BYTES = 64 * 1_024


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


def normalize_request_identity(
    content_type: str,
    body: bytes,
) -> NormalizedRequestIdentity:
    """Return the canonical POST request body and Content-Type identity.

    A valid top-level ``boundary`` parameter, on any media type, triggers the
    transformation: matching delimiter lines are rewritten to
    ``MULTIPART_BOUNDARY`` and its value is replaced by a persisted marker.
    Without that parameter, body bytes are unchanged. Truncated bodies remain
    valid prefixes. Capture metadata limits are enforced by FetchRequest and
    FetchedResponse; replay can supply a longer source boundary for the same
    canonical identity.
    """
    if not isinstance(body, bytes):
        raise TypeError("request body must be bytes")
    parsed = _parse_content_type(content_type)
    source = parsed.boundary
    if source is None:
        return NormalizedRequestIdentity(parsed.normalized, body)

    replacement = MULTIPART_BOUNDARY
    # Treat this token as already canonical. Re-scanning could turn a payload
    # line matching the canonical delimiter into framing on the second pass
    # and rewrite unrelated headers. This also preserves external input that
    # deliberately chose the public canonical token.
    if source == replacement:
        normalized_body = body
    else:
        normalized_body = _normalize_multipart_delimiters(
            body,
            source_boundary=source,
            fixed_boundary=replacement,
        )
    return NormalizedRequestIdentity(
        encode_persisted_content_type_identity(
            _content_type_without_boundary(parsed),
        ),
        normalized_body,
    )


def _validate_multipart_boundary(value: str) -> str:
    """Validate one received RFC 2046 boundary."""

    if not value:
        raise ValueError("multipart boundary must be a non-empty string")
    if _BOUNDARY_RE.fullmatch(value) is None or value.endswith(" "):
        raise ValueError("multipart boundary contains invalid characters or exceeds 70 bytes")
    return value


def _parse_content_type(value: object) -> _ParsedContentType:
    normalized = normalize_content_type_header(value)
    if normalized is None:
        raise ValueError("HTTP body content type must not be empty")
    message = Message()
    message["content-type"] = normalized
    raw_parameters = message.get_params(header="content-type", unquote=False)
    media_type = str(raw_parameters[0][0]).strip().lower()
    parameters = tuple(
        (str(name).strip().lower(), "" if raw is None else str(raw).strip())
        for name, raw in raw_parameters[1:]
    )
    boundary = None
    if any(name == "boundary" for name, _value in parameters):
        boundary = _source_boundary_parameter(value)
    return _ParsedContentType(
        normalized=normalized,
        media_type=media_type,
        parameters=parameters,
        boundary=boundary,
    )


def _content_type_without_boundary(parsed: _ParsedContentType) -> str:
    parameters = sorted(
        (name, value)
        for name, value in parsed.parameters
        if name != "boundary"
    )
    return _serialize_content_type(
        parsed.media_type,
        parameters,
    )


def _source_boundary_parameter(value: object) -> str:
    """Decode one source boundary without relaxing unquoted wire syntax."""

    if not isinstance(value, str):
        raise ValueError("multipart boundary must be a non-empty string")
    raw = value.strip().encode("utf-8")
    found = _boundary_parameter_value_span(raw, 0)
    if found is None:
        raise ValueError("multipart boundary must be a non-empty string")
    start, end, quoted = found
    encoded = raw[start:end]
    if quoted:
        decoded = bytearray()
        index = 0
        while index < len(encoded):
            character = encoded[index]
            if character == 0x5C:  # quoted-pair backslash
                index += 1
                if index >= len(encoded):
                    raise ValueError(
                        "quoted multipart boundary must not end with a backslash"
                    )
                character = encoded[index]
            decoded.append(character)
            index += 1
        encoded = bytes(decoded)
    try:
        boundary = encoded.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError(
            "multipart boundary must contain only ASCII characters"
        ) from exc
    return _validate_multipart_boundary(boundary)


def _serialize_content_type(
    media_type: str,
    parameters: list[tuple[str, str]] | tuple[tuple[str, str], ...],
) -> str:
    normalized = "; ".join(
        [
            media_type,
            *(
                f"{name}={value}"
                for name, value in sorted(parameters, key=lambda item: item[0])
            ),
        ]
    )
    if len(normalized.encode("utf-8")) > CONTENT_TYPE_MAX_BYTES:
        raise ValueError(
            "Content-Type must be at most "
            f"{CONTENT_TYPE_MAX_BYTES} UTF-8 bytes after normalization"
        )
    return normalized


class _CanonicalBoundaryMap:
    """Per-message source-token to canonical-token mapping."""

    __slots__ = ("_fixed", "_values")

    def __init__(self, source_boundary: bytes, fixed_boundary: bytes) -> None:
        self._fixed = fixed_boundary
        self._values: dict[bytes, bytes] = {source_boundary: fixed_boundary}

    def existing(self, source_boundary: bytes) -> bytes:
        return self._values[source_boundary]

    def get_or_create(self, source_boundary: bytes) -> bytes | None:
        existing = self._values.get(source_boundary)
        if existing is not None:
            return existing

        # The wire format has room for indices 0..999999.  At that hard limit
        # the affected subtree remains byte-exact and opaque instead of making
        # the capture fail.
        index = len(self._values)
        if index >= _MAX_CANONICAL_BOUNDARIES:
            return None
        canonical = str(index).encode("ascii") + self._fixed
        self._values[source_boundary] = canonical
        return canonical


def _normalize_multipart_delimiters(
    body: bytes,
    *,
    source_boundary: str,
    fixed_boundary: str,
) -> bytes:
    """Recursively canonicalize delimiter syntax using a line state machine.

    Only a delimiter-confirmed part header block can introduce a child
    boundary.  Malformed, over-deep, over-large, or truncated regions are kept
    rather than rejecting the capture.  If a child reuses an active ancestor
    token, the shallowest active entity wins; this retains the source MIME's
    inherent ambiguity deterministically.
    """

    source_token = source_boundary.encode("ascii")
    mapping = _CanonicalBoundaryMap(
        source_token,
        fixed_boundary.encode("ascii"),
    )
    active: list[bytes] = [source_token]
    active_first_index: dict[bytes, int] = {source_token: 0}
    output = bytearray()
    header_lines: list[tuple[bytes, bytes]] | None = None
    header_size = 0

    for line, ending in _iter_lines(body):
        if header_lines is not None:
            # A delimiter before the header/body empty line makes the pending
            # header malformed.  Preserve the prefix, then still normalize the
            # framing delimiter instead of stranding a random source token.
            if line and _active_delimiter(line, active_first_index) is not None:
                _extend_lines(output, header_lines)
                header_lines = None
                header_size = 0
            else:
                header_lines.append((line, ending))
                header_size += len(line) + len(ending)
                if line == b"":
                    normalized_headers, child = _normalize_part_header_block(
                        header_lines,
                        mapping=mapping,
                        can_descend=len(active) < _MAX_ACTIVE_MULTIPART_DEPTH,
                    )
                    output.extend(normalized_headers)
                    if child is not None:
                        active_first_index.setdefault(child, len(active))
                        active.append(child)
                    header_lines = None
                    header_size = 0
                elif header_size > _MAX_PART_HEADER_BYTES:
                    _extend_lines(output, header_lines)
                    header_lines = None
                    header_size = 0
                continue

        matched = _active_delimiter(line, active_first_index)
        if matched is None:
            output.extend(line)
            output.extend(ending)
            continue

        active_index, is_closing, suffix = matched
        source_token = active[active_index]
        output.extend(b"--")
        output.extend(mapping.existing(source_token))
        output.extend(suffix)
        output.extend(ending)

        # A matching ancestor delimiter abandons any unterminated descendants.
        retained_count = active_index if is_closing else active_index + 1
        _truncate_active_boundaries(
            active,
            active_first_index,
            retained_count,
        )
        if not is_closing:
            header_lines = []
            header_size = 0

    if header_lines is not None:
        # The stream ended inside a part header block.  Without its terminating
        # empty line it is not a confirmed header, so retain it byte-for-byte.
        _extend_lines(output, header_lines)

    return bytes(output)


def _active_delimiter(
    line: bytes,
    active_first_index: dict[bytes, int],
) -> tuple[int, bool, bytes] | None:
    if not line.startswith(b"--"):
        return None

    core_end = len(line)
    while core_end > 2 and line[core_end - 1] in (0x20, 0x09):
        core_end -= 1
    core_length = core_end - 2

    # Active source tokens are at most 70 bytes.  Check lengths before slicing
    # so a large payload line beginning with ``--`` does not create another
    # large temporary bytes object merely to miss the lookup table.
    opening_index = None
    if 1 <= core_length <= 70:
        opening_index = active_first_index.get(line[2:core_end])
    closing_index = None
    if (
        3 <= core_length <= 72
        and line[core_end - 2 : core_end] == b"--"
    ):
        closing_index = active_first_index.get(line[2 : core_end - 2])

    if opening_index is None and closing_index is None:
        return None
    padding = line[core_end:]

    # A token may itself end in ``--``: the same physical line can then be an
    # opening delimiter for that token or a closing delimiter for its prefix.
    # Preserve the prior shallowest-active-entity rule for this source-level
    # ambiguity instead of letting lookup order choose the interpretation.
    if closing_index is not None and (
        opening_index is None or closing_index < opening_index
    ):
        return closing_index, True, b"--" + padding
    if opening_index is not None:
        return opening_index, False, padding


def _truncate_active_boundaries(
    active: list[bytes],
    active_first_index: dict[bytes, int],
    retained_count: int,
) -> None:
    removed = active[retained_count:]
    del active[retained_count:]
    for token in removed:
        if active_first_index.get(token, -1) >= retained_count:
            active_first_index.pop(token, None)


def _extend_lines(
    output: bytearray,
    lines: list[tuple[bytes, bytes]],
) -> None:
    for value, ending in lines:
        output.extend(value)
        output.extend(ending)


def _normalize_part_header_block(
    lines: list[tuple[bytes, bytes]],
    *,
    mapping: _CanonicalBoundaryMap,
    can_descend: bool,
) -> tuple[bytes, bytes | None]:
    raw = b"".join(value + ending for value, ending in lines)
    if not can_descend:
        return raw, None

    found = _nested_boundary_value_span(lines[:-1])
    if found is None:
        return raw, None
    source, start, end = found
    canonical = mapping.get_or_create(source)
    if canonical is None:
        return raw, None
    return raw[:start] + canonical + raw[end:], source


def _nested_boundary_value_span(
    lines: list[tuple[bytes, bytes]],
) -> tuple[bytes, int, int] | None:
    """Find one valid Content-Type boundary value in a confirmed header."""

    fields: list[tuple[int, int, list[bytes]]] = []
    current_start: int | None = None
    current_end = 0
    current_lines: list[bytes] = []
    offset = 0

    for value, ending in lines:
        raw_length = len(value) + len(ending)
        if value.startswith((b" ", b"\t")):
            if current_start is None:
                return None
            current_lines.append(value)
            current_end = offset + raw_length
        else:
            if current_start is not None:
                fields.append((current_start, current_end, current_lines))
            name, separator, _field_value = value.partition(b":")
            if not separator or _HEADER_FIELD_NAME_RE.fullmatch(name) is None:
                return None
            current_start = offset
            current_end = offset + raw_length
            current_lines = [value]
        offset += raw_length

    if current_start is not None:
        fields.append((current_start, current_end, current_lines))

    content_type_fields = [
        field
        for field in fields
        if field[2][0].partition(b":")[0].lower() == b"content-type"
    ]
    if len(content_type_fields) != 1:
        return None

    field_start, field_end, physical_lines = content_type_fields[0]
    first_value = physical_lines[0].partition(b":")[2]
    unfolded = b" ".join(
        [
            first_value,
            *(value.lstrip(b" \t") for value in physical_lines[1:]),
        ]
    ).replace(b"\t", b" ")
    try:
        parsed = _parse_content_type(unfolded.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return None
    if parsed.boundary is None:
        return None

    field_raw = b"".join(
        value + ending
        for value, ending in lines
    )[field_start:field_end]
    value_start = physical_lines[0].find(b":") + 1
    span = _boundary_parameter_value_span(field_raw, value_start)
    if span is None:
        return None
    start, end, _quoted = span
    return parsed.boundary.encode("ascii"), field_start + start, field_start + end


def _boundary_parameter_value_span(
    value: bytes,
    start: int,
) -> tuple[int, int, bool] | None:
    """Locate the raw value bytes without interpreting payload-like text."""

    quoted = False
    escaped = False
    index = start
    while index < len(value):
        character = value[index]
        if quoted:
            if escaped:
                escaped = False
            elif character == 0x5C:  # backslash
                escaped = True
            elif character == 0x22:  # double quote
                quoted = False
        elif character == 0x22:
            quoted = True
        elif character == 0x3B:  # semicolon
            span = _parameter_value_after_semicolon(value, index + 1)
            if span is not None:
                return span
        index += 1
    return None


def _parameter_value_after_semicolon(
    value: bytes,
    start: int,
) -> tuple[int, int, bool] | None:
    index = _skip_mime_whitespace(value, start)
    name_start = index
    while index < len(value) and _is_header_token_byte(value[index]):
        index += 1
    if value[name_start:index].lower() != b"boundary":
        return None
    index = _skip_mime_whitespace(value, index)
    if index >= len(value) or value[index] != 0x3D:  # equals
        return None
    index = _skip_mime_whitespace(value, index + 1)
    if index >= len(value):
        return None

    if value[index] == 0x22:
        value_start = index + 1
        index = value_start
        escaped = False
        while index < len(value):
            character = value[index]
            if escaped:
                escaped = False
            elif character == 0x5C:
                escaped = True
            elif character == 0x22:
                return value_start, index, True
            index += 1
        return None

    value_start = index
    while index < len(value) and value[index] not in b"; \t\r\n":
        index += 1
    if index == value_start:
        return None
    return value_start, index, False


def _skip_mime_whitespace(value: bytes, start: int) -> int:
    while start < len(value) and value[start] in b" \t\r\n":
        start += 1
    return start


def _is_header_token_byte(value: int) -> bool:
    return (
        0x30 <= value <= 0x39
        or 0x41 <= value <= 0x5A
        or 0x61 <= value <= 0x7A
        or value in b"!#$%&'*+-.^_`|~"
    )


def _iter_lines(body: bytes):
    start = 0
    for match in _LINE_END_RE.finditer(body):
        yield body[start : match.start()], match.group()
        start = match.end()
    if start < len(body) or not body:
        yield body[start:], b""


__all__ = [
    "MULTIPART_BOUNDARY",
    "NormalizedRequestIdentity",
    "normalize_request_identity",
]
