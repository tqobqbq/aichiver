from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from email.message import Message

from webarchiver.http_content_type import (
    CONTENT_TYPE_MAX_BYTES,
    encode_persisted_content_type_identity,
    normalize_content_type_header,
    normalize_request_content_type_header,
    split_persisted_content_type_identity,
)


DEFAULT_MULTIPART_BOUNDARY = (
    "----WebArchiver-7dfcb713a17e4c16b40b697a5558bb73d71003d2f5eebbe0"
)
_BOUNDARY_RE = re.compile(r"^[0-9A-Za-z'()+_,\-./:=? ]{1,70}$")
_FIXED_BOUNDARY_RE = re.compile(r"^[A-Za-z'+\-._][0-9A-Za-z'+\-._]{63}$")
_HEADER_FIELD_NAME_RE = re.compile(rb"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_LINE_END_RE = re.compile(rb"\r\n|\n")
_MAX_CANONICAL_BOUNDARIES = 1_000_000
_MAX_ACTIVE_MULTIPART_DEPTH = 128
_MAX_PART_HEADER_BYTES = 64 * 1_024


@dataclass(frozen=True, slots=True)
class NormalizedRequestIdentity:
    content_type: str
    body: bytes


NormalizedHttpBodyIdentity = NormalizedRequestIdentity


@dataclass(frozen=True, slots=True)
class _ParsedContentType:
    normalized: str
    media_type: str
    parameters: tuple[tuple[str, str], ...]
    boundary: str | None


def normalize_http_body_identity(
    content_type: str,
    body: bytes,
    *,
    fixed_boundary: str | None = None,
) -> NormalizedHttpBodyIdentity:
    """Return the persisted identity shared by request and response bodies.

    A valid top-level ``boundary`` parameter, on any media type, triggers the
    transformation: matching delimiter lines are rewritten to
    ``fixed_boundary`` and the parameter is removed from persisted
    Content-Type.  Without that parameter the body is unchanged and the header
    receives only the ordinary Content-Type canonicalization.  A truncated
    body, including one with no delimiter yet, is still a valid archival
    prefix.
    """

    if not isinstance(body, bytes):
        raise TypeError("HTTP body must be bytes")
    parsed = _parse_content_type(content_type, request=False)
    return _normalize_parsed_body_identity(
        parsed,
        body,
        fixed_boundary=fixed_boundary,
    )


def normalize_request_identity(
    content_type: str,
    body: bytes,
    *,
    fixed_boundary: str | None = None,
) -> NormalizedHttpBodyIdentity:
    """Request-bounded wrapper around :func:`normalize_http_body_identity`."""

    if not isinstance(body, bytes):
        raise TypeError("request body must be bytes")
    parsed = _parse_content_type(content_type, request=True)
    return _normalize_parsed_body_identity(
        parsed,
        body,
        fixed_boundary=fixed_boundary,
    )


def _normalize_parsed_body_identity(
    parsed: _ParsedContentType,
    body: bytes,
    *,
    fixed_boundary: str | None,
) -> NormalizedHttpBodyIdentity:
    source = parsed.boundary
    if source is None:
        return NormalizedHttpBodyIdentity(parsed.normalized, body)

    replacement = validate_multipart_boundary(fixed_boundary, fixed=True)
    # Wire input whose top-level token already equals the deployment token is
    # information-theoretically indistinguishable from a rendered canonical
    # body.  Re-scanning it would let a pre-existing ``--replacement`` payload
    # line become framing on the second pass and could then rewrite unrelated
    # payload headers.  Prefer stable canonical identity: a genuinely external
    # or adversarial body that chose this exact public token is therefore also
    # treated as already normalized, including any nested boundary values.
    if source == replacement:
        normalized_body = body
    else:
        normalized_body = _normalize_multipart_delimiters(
            body,
            source_boundary=source,
            fixed_boundary=replacement,
        )
    return NormalizedHttpBodyIdentity(
        encode_persisted_content_type_identity(
            _content_type_without_boundary(parsed),
            has_top_boundary=True,
        ),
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
    """Return the persisted request endpoint Content-Type identity.

    Any valid ``boundary`` parameter is removed, independent of media type, and
    recorded as one bare internal marker.  An already persisted marker is
    accepted idempotently because endpoint identity can be derived after body
    normalization.  Body-bearing wire input uses the stricter normalizers and
    therefore cannot turn a caller-supplied naked marker into a source token.
    """

    try:
        boundaryless, marker_present = split_persisted_content_type_identity(
            content_type
        )
    except ValueError:
        parsed = _parse_content_type(content_type, request=True)
    else:
        if marker_present:
            validate_multipart_boundary(fixed_boundary, fixed=True)
            return encode_persisted_content_type_identity(
                boundaryless,
                has_top_boundary=True,
            )
        parsed = _parse_content_type(boundaryless, request=True)

    if parsed.boundary is None:
        return parsed.normalized
    validate_multipart_boundary(fixed_boundary, fixed=True)
    return encode_persisted_content_type_identity(
        _content_type_without_boundary(parsed),
        has_top_boundary=True,
    )


def render_http_content_type(
    content_type: str,
    *,
    fixed_boundary: str | None = None,
) -> str:
    """Restore a deployment boundary only where the persisted marker exists.

    The internal bare ``boundary`` parameter records that capture received a
    real, non-empty top-level boundary without persisting either that random
    value or the deployment value.  Boundaryless multipart input has no marker
    and is therefore rendered byte/header-faithfully.  A valid already-rendered
    ``boundary=value`` is also accepted to keep this operation idempotent.
    """

    try:
        boundaryless, marker_present = split_persisted_content_type_identity(
            content_type
        )
    except ValueError:
        # A valid boundary=value header is an already-rendered identity.  The
        # ordinary external parser validates it before we replace its value.
        parsed = _parse_content_type(content_type, request=False)
    else:
        if not marker_present:
            return boundaryless
        replacement = validate_multipart_boundary(fixed_boundary, fixed=True)
        parsed = _parse_content_type(boundaryless, request=False)
        parameters = list(parsed.parameters)
        parameters.append(("boundary", f'"{replacement}"'))
        return _serialize_content_type(parsed.media_type, parameters)

    if parsed.boundary is None:
        return parsed.normalized
    replacement = validate_multipart_boundary(fixed_boundary, fixed=True)
    parameters = [
        (name, value) for name, value in parsed.parameters if name != "boundary"
    ]
    parameters.append(("boundary", f'"{replacement}"'))
    return _serialize_content_type(
        parsed.media_type,
        parameters,
    )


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
        if fixed:
            raise ValueError(
                f"{kind} must contain exactly 64 safe ASCII characters "
                "and must not start with a digit"
            )
        raise ValueError(f"{kind} contains invalid characters or exceeds 70 bytes")
    return value


def _parse_content_type(
    value: object,
    *,
    request: bool,
) -> _ParsedContentType:
    normalize_header = (
        normalize_request_content_type_header
        if request
        else normalize_content_type_header
    )
    normalized = normalize_header(value)
    if normalized is None:
        raise ValueError("HTTP body content type must not be empty")

    message = Message()
    message["content-type"] = normalized
    raw_parameters = message.get_params(header="content-type", unquote=False)
    if not raw_parameters:
        raise ValueError("HTTP body content type must not be empty")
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
                "Content-Type must include at most one boundary parameter"
            )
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
    return validate_multipart_boundary(boundary)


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
        try:
            canonical = str(index).encode("ascii") + self._fixed
            self._values[source_boundary] = canonical
        except MemoryError:
            return None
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
    if closing_index is not None:
        return closing_index, True, b"--" + padding
    return None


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
        parsed = _parse_content_type(
            unfolded.decode("ascii").strip(),
            request=False,
        )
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
    "DEFAULT_MULTIPART_BOUNDARY",
    "NormalizedHttpBodyIdentity",
    "NormalizedRequestIdentity",
    "generate_multipart_boundary",
    "normalize_http_body_identity",
    "normalize_request_content_type_identity",
    "normalize_request_identity",
    "render_http_content_type",
    "validate_multipart_boundary",
]
