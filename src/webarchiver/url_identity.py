from __future__ import annotations

import ipaddress
import re
from urllib.parse import SplitResult, quote, unquote_to_bytes, urlsplit, urlunsplit

import idna


_HTTP_SCHEMES = {"http", "https"}
_PERCENT_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")
_FORBIDDEN_DOMAIN_CHARACTERS = frozenset("\x00\t\n\r #%/:<>?@[\\]^|")


def canonical_wire_url(value: str) -> str:
    """Return the browser-facing HTTP URL identity used for storage and replay.

    Host labels use their IDNA A-label representation. Existing ASCII request
    target syntax, including percent escapes and query ordering, is retained;
    only non-ASCII path/query characters are UTF-8 percent encoded.
    """

    parts = _validated_url(value)
    host = _canonical_host(parts.hostname or "")
    netloc = f"[{host}]" if ":" in host else host
    if parts.port is not None:
        default_port = 80 if parts.scheme.lower() == "http" else 443
        if parts.port != default_port:
            netloc = f"{netloc}:{parts.port}"
    path = _wire_component(_normalize_special_url_path(parts.path or "/"))
    query = _wire_component(parts.query)
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))


def equivalent_persisted_urls(value: str) -> tuple[str, ...]:
    """Return the bounded canonical/legacy representations accepted on reads."""

    canonical = canonical_wire_url(value)
    parts = urlsplit(canonical)
    hosts = [parts.hostname or ""]
    unicode_host = _unicode_host(hosts[0])
    if unicode_host != hosts[0]:
        hosts.append(unicode_host)
    path_values = [parts.path or "/"]
    legacy_path = _decode_non_ascii_percent_octets(path_values[0])
    if legacy_path != path_values[0]:
        path_values.append(legacy_path)
    query_values = [parts.query]
    legacy_query = _decode_non_ascii_percent_octets(parts.query)
    if legacy_query != parts.query:
        query_values.append(legacy_query)

    candidates: list[str] = []
    for host in hosts:
        netloc = f"[{host}]" if ":" in host else host
        if parts.port is not None:
            default_port = 80 if parts.scheme == "http" else 443
            if parts.port != default_port:
                netloc = f"{netloc}:{parts.port}"
        for path in path_values:
            for query in query_values:
                candidate = urlunsplit((parts.scheme, netloc, path, query, ""))
                if candidate not in candidates:
                    candidates.append(candidate)
    return tuple(candidates)


def replay_url(origin: str, timestamp: int, original_url: str) -> str:
    if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
        raise ValueError("timestamp must be a non-negative Unix-seconds integer")
    base = _validated_origin(origin)
    parts = urlsplit(original_url)
    fragment = parts.fragment
    original = canonical_wire_url(urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, "")))
    rendered = f"{base}/render/{timestamp}/{original}"
    return f"{rendered}#{_wire_fragment(fragment)}" if fragment else rendered


def parse_unix_second(value: str) -> int:
    if not value or not value.isascii() or not value.isdecimal():
        raise ValueError("timestamp must be a non-negative Unix-seconds integer")
    if len(value) > 1 and value.startswith("0"):
        raise ValueError("timestamp must use canonical decimal notation")
    return int(value)


def embedded_original_url(raw_path: bytes, query_string: bytes, *, timestamp_text: str) -> str:
    prefix = f"/render/{timestamp_text}/".encode("ascii")
    if not raw_path.startswith(prefix):
        raise ValueError("invalid replay request path")
    raw_original = raw_path[len(prefix) :]
    try:
        original = raw_original.decode("ascii")
        query = query_string.decode("ascii")
    except UnicodeDecodeError as exc:
        raise ValueError("replay URL must use UTF-8 percent encoding") from exc
    if query:
        original = f"{original}?{query}"
    return canonical_wire_url(original)


def _validated_url(value: str) -> SplitResult:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("original URL must be a non-empty absolute URL")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("original URL must not contain control characters")
    if "\\" in value:
        raise ValueError("original URL must not contain backslashes")
    _validate_percent_escapes(value)
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError as exc:
        raise ValueError("original URL contains an invalid hostname or port") from exc
    if parts.scheme.lower() not in _HTTP_SCHEMES:
        raise ValueError("original URL must use absolute http or https")
    if not parts.hostname:
        raise ValueError("original URL must include a hostname")
    if parts.username is not None or parts.password is not None:
        raise ValueError("original URL userinfo is not supported")
    _ = port
    return parts


def _validated_origin(value: str) -> str:
    parts = _validated_url(value)
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ValueError("replay origin must not contain a path, query, or fragment")
    return canonical_wire_url(value).rstrip("/")


def _canonical_host(host: str) -> str:
    if ":" in host:
        if "%" in host:
            raise ValueError("original URL contains an invalid IPv6 hostname")
        try:
            return ipaddress.IPv6Address(host).compressed
        except ipaddress.AddressValueError as exc:
            raise ValueError("original URL contains an invalid IPv6 hostname") from exc
    try:
        decoded = unquote_to_bytes(host).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("original URL contains an invalid percent-encoded hostname") from exc
    if any(character in _FORBIDDEN_DOMAIN_CHARACTERS for character in decoded):
        raise ValueError("original URL contains a forbidden hostname character")
    try:
        return ".".join(
            idna.encode(label, uts46=True, std3_rules=True).decode("ascii").lower() if label else ""
            for label in decoded.split(".")
        )
    except idna.IDNAError as exc:
        raise ValueError("original URL contains an invalid IDNA hostname") from exc


def _unicode_host(host: str) -> str:
    if ":" in host:
        return host.lower()
    try:
        return ".".join(idna.decode(label).lower() if label else "" for label in host.split("."))
    except idna.IDNAError:
        return host


def _wire_component(value: str) -> str:
    return quote(value, safe="/?:@-._~!$&'()*+,;=%[]")


def _wire_fragment(value: str) -> str:
    return quote(value, safe="/?:@-._~!$&'()*+,;=%[]#")


def _normalize_special_url_path(path: str) -> str:
    """Apply the WHATWG special-URL dot-segment rules without decoding escapes."""

    output: list[str] = []
    segments = path.split("/")
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        folded = segment.casefold()
        if folded in {".", "%2e"}:
            if last:
                output.append("")
            continue
        if folded in {"..", ".%2e", "%2e.", "%2e%2e"}:
            if len(output) > 1:
                output.pop()
            if last:
                output.append("")
            continue
        output.append(segment)
    normalized = "/".join(output)
    return normalized if normalized.startswith("/") else f"/{normalized}"


def _decode_non_ascii_percent_octets(value: str) -> str:
    output: list[str] = []
    index = 0
    while index < len(value):
        if value[index] != "%" or index + 2 >= len(value):
            output.append(value[index])
            index += 1
            continue
        octets = bytearray()
        cursor = index
        while cursor + 2 < len(value) and value[cursor] == "%":
            try:
                octet = int(value[cursor + 1 : cursor + 3], 16)
            except ValueError:
                break
            if octet < 0x80:
                break
            octets.append(octet)
            cursor += 3
        if not octets:
            output.append(value[index : index + 3])
            index += 3
            continue
        try:
            decoded = bytes(octets).decode("utf-8")
        except UnicodeDecodeError:
            output.append(value[index:cursor])
        else:
            output.append(decoded if all(ord(character) >= 128 for character in decoded) else value[index:cursor])
        index = cursor
    return "".join(output)


def _validate_percent_escapes(value: str) -> None:
    index = value.find("%")
    while index >= 0:
        if _PERCENT_ESCAPE.match(value, index) is None:
            raise ValueError("original URL contains an invalid percent escape")
        index = value.find("%", index + 3)


__all__ = [
    "canonical_wire_url",
    "embedded_original_url",
    "equivalent_persisted_urls",
    "parse_unix_second",
    "replay_url",
]
