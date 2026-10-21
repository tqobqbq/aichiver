from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, quote, unquote_to_bytes, urlsplit, urlunsplit
from uuid import UUID

import idna
import xxhash
import tldextract

from aichiver.config import get_settings


_HTTP_SCHEMES = {"http", "https"}
_DEFAULT_PORT_BY_SCHEME = {"http": 80, "https": 443}
_NON_DEFAULT_PORT_PATH_PREFIX = "@port="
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
        default_port = _DEFAULT_PORT_BY_SCHEME[parts.scheme.lower()]
        if parts.port != default_port:
            netloc = f"{netloc}:{parts.port}"
    path = _wire_component(_normalize_special_url_path(parts.path or "/"))
    query = _wire_component(parts.query)
    return urlunsplit((parts.scheme.lower(), netloc, path, query, ""))


def persisted_url_identity(value: str) -> tuple[str, str, str]:
    """Return ``(scheme, hostname, persisted request target)`` for ``value``.

    The request-target identity includes the query string.  A non-default
    origin port is encoded in a prefix outside the path-abempty namespace, so
    it cannot collide with a path on the scheme's default port.
    """

    canonical = canonical_wire_url(value)
    parts = urlsplit(canonical)
    hostname = parts.hostname
    return parts.scheme.lower(), hostname, _identity_path(parts)


def path_digest(path: str) -> UUID:
    """Return the full XXH3-128 digest in PostgreSQL's native UUID container.

    UUID is solely a fixed-width 16-byte container. Version and variant bits
    are deliberately not rewritten.
    """

    if not isinstance(path, str):
        raise TypeError("URL identity path must be text")
    return UUID(bytes=xxhash.xxh3_128_digest(path.encode("utf-8")))


def reconstruct_persisted_url(
    *,
    apex_hostname: str,
    subdomain: str | None,
    is_https: bool,
    path: str,
) -> str:
    """Reconstruct one canonical URL from its persisted identity columns.

    Stored components are required to already be canonical.  This makes the
    helper an exact inverse of persistence and fails closed on corrupt or
    ambiguous rows instead of silently inventing a different URL.
    """

    if not isinstance(apex_hostname, str) or not apex_hostname:
        raise ValueError("persisted apex hostname must be non-empty text")
    if subdomain is not None and (
        not isinstance(subdomain, str) or not subdomain
    ):
        raise ValueError("persisted subdomain must be non-empty text or None")
    if not isinstance(is_https, bool):
        raise TypeError("persisted is_https must be bool")
    if not isinstance(path, str):
        raise TypeError("persisted URL path must be text")

    if ":" in apex_hostname and subdomain is not None:
        raise ValueError("persisted IPv6 hostname cannot have a subdomain")
    hostname = apex_hostname if subdomain is None else f"{subdomain}.{apex_hostname}"
    if _canonical_host(hostname) != hostname:
        raise ValueError("persisted hostname components are not canonical")

    scheme = "https" if is_https else "http"
    request_target, port = _decode_identity_path(path, scheme=scheme)
    netloc = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None:
        netloc = f"{netloc}:{port}"
    path_part, separator, query = request_target.partition("?")
    candidate = urlunsplit(
        (scheme, netloc, path_part, query if separator else "", "")
    )
    canonical = canonical_wire_url(candidate)
    parts = urlsplit(canonical)
    if (parts.scheme, parts.hostname, _identity_path(parts)) != (scheme, hostname, path):
        raise ValueError("persisted URL components do not form a canonical identity")
    return canonical


def replay_url(origin: str, timestamp: int, original_url: str) -> str:
    """Build a replay link using an origin already normalized at configuration."""
    if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
        raise ValueError("timestamp must be a non-negative Unix-seconds integer")
    parts = urlsplit(original_url)
    fragment = parts.fragment
    original = canonical_wire_url(urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, "")))
    rendered = f"{origin}/render/{timestamp}/{original}"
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
    if not isinstance(value, str) or not value:
        raise ValueError("original URL must be a non-empty absolute URL")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("original URL must not contain control characters")
    if value != value.strip():
        raise ValueError("original URL must be a non-empty absolute URL")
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


def canonical_origin(value: str) -> str:
    """Normalize one HTTP origin with the same host rules as stored URLs."""
    try:
        parts = urlsplit(value)
        if parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise ValueError("origin must not contain a path, query, or fragment")
        return canonical_wire_url(value).rstrip("/")
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid HTTP origin") from exc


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
    # A single DNS root marker is semantically redundant and is folded away.
    # Every other empty label is ambiguous and rejected.  This invariant is
    # what makes apex + subdomain reconstruction lossless without persisting a
    # separate trailing-dot flag.
    if decoded.endswith("."):
        decoded = decoded[:-1]
    if not decoded or any(not label for label in decoded.split(".")):
        raise ValueError("original URL contains an empty hostname label")
    try:
        return ".".join(
            idna.encode(label, uts46=True, std3_rules=True).decode("ascii").lower()
            for label in decoded.split(".")
        )
    except idna.IDNAError as exc:
        raise ValueError("original URL contains an invalid IDNA hostname") from exc


def _wire_component(value: str) -> str:
    return quote(value, safe="/?:@-._~!$&'()*+,;=%[]")


def _wire_fragment(value: str) -> str:
    return quote(value, safe="/?:@-._~!$&'()*+,;=%[]#")


def _identity_path(parts: SplitResult) -> str:
    path = parts.path or "/"
    request_target = f"{path}?{parts.query}" if parts.query else path
    port = parts.port
    if port is None or port == _DEFAULT_PORT_BY_SCHEME[parts.scheme.lower()]:
        return request_target
    return f"{_NON_DEFAULT_PORT_PATH_PREFIX}{port}:{request_target}"


def _decode_identity_path(path: str, *, scheme: str) -> tuple[str, int | None]:
    request_target = path
    port: int | None = None
    if path.startswith(_NON_DEFAULT_PORT_PATH_PREFIX):
        encoded_port, separator, request_target = path[
            len(_NON_DEFAULT_PORT_PATH_PREFIX) :
        ].partition(":")
        if (
            not separator
            or not encoded_port.isascii()
            or not encoded_port.isdecimal()
            or (len(encoded_port) > 1 and encoded_port.startswith("0"))
        ):
            raise ValueError("persisted URL contains an invalid port sentinel")
        port = int(encoded_port)
        if not 1 <= port <= 65535 or port == _DEFAULT_PORT_BY_SCHEME[scheme]:
            raise ValueError("persisted URL contains an invalid non-default port")
    if not request_target.startswith("/") or "#" in request_target:
        raise ValueError("persisted URL request target is invalid")
    _validate_percent_escapes(request_target)
    return request_target, port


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


def _validate_percent_escapes(value: str) -> None:
    index = value.find("%")
    while index >= 0:
        if _PERCENT_ESCAPE.match(value, index) is None:
            raise ValueError("original URL contains an invalid percent escape")
        index = value.find("%", index + 3)


_PSL_EXTRACTOR = None


def _configured_psl_snapshot_path() -> str:
    return str(get_settings().public_suffix_list_path or "").strip()


def _public_suffix_extractor():
    global _PSL_EXTRACTOR
    if _PSL_EXTRACTOR is not None:
        return _PSL_EXTRACTOR

    settings = get_settings()
    snapshot_path = _configured_psl_snapshot_path()
    snapshot_available = (
        bool(snapshot_path) and Path(snapshot_path).expanduser().is_file()
    )
    if snapshot_available:
        suffix_urls = (Path(snapshot_path).expanduser().resolve().as_uri(),)
    elif snapshot_path or settings.tldextract_offline:
        suffix_urls = ()
    else:
        suffix_urls = ("https://publicsuffix.org/list/public_suffix_list.dat",)
    _PSL_EXTRACTOR = tldextract.TLDExtract(
        include_psl_private_domains=True,
        suffix_list_urls=suffix_urls,
        fallback_to_snapshot=not snapshot_available,
    )
    return _PSL_EXTRACTOR


def extract_apex_domain(url: str) -> str:
    """Return the registered (public-suffix-aware) apex domain for ``url``.

    For HTTP(S) URLs with a hostname covered by the Mozilla Public Suffix List,
    this returns the eTLD+1 (e.g. ``forum.example.co.uk`` -> ``example.co.uk``,
    ``bar.github.io`` -> ``bar.github.io``). For IP addresses, ``localhost``,
    or hostnames not in the PSL, it falls back to the bare hostname so that
    frontier grouping still groups requests sensibly.
    """

    apex, _subdomain = _psl_components(url)
    if apex:
        return apex
    return _bare_hostname(url)


def registrable_apex(hostname: str) -> str | None:
    """The public-suffix apex of a bare hostname; None for IPs, ``localhost``, unlisted or invalid hosts."""

    if not hostname or any(character in hostname for character in "/:?#@%\\ \t"):
        return None
    try:
        url = canonical_wire_url(f"https://{hostname}/")
    except ValueError:
        return None
    apex, _subdomain = _psl_components(url)
    return apex or None


def extract_domain_parts(url: str) -> tuple[str | None, str | None]:
    """Return ``(apex_domain, subdomain_or_none)`` for ``url``.

    The apex uses public-suffix-aware extraction; the subdomain is the prefix
    of the FQDN that lies above the apex (for example ``forum.example.co.uk``
    yields ``("example.co.uk", "forum")``).
    """

    host = _bare_hostname(url)
    if not host:
        return None, None
    apex, subdomain = _psl_components(url)
    if not apex:
        return host, None
    return apex, subdomain or None


def _psl_components(url: str) -> tuple[str, str | None]:
    result = _public_suffix_extractor()(_normalize_for_psl(url))
    return (
        (result.top_domain_under_public_suffix or "").lower(),
        (result.subdomain or "").lower() or None,
    )


def _normalize_for_psl(url: str) -> str:
    candidate = (url or "").strip()
    if not candidate or "://" in candidate:
        return candidate
    return "//" + candidate


def _bare_hostname(url: str) -> str:
    if not url:
        return ""
    candidate = url.strip()
    if not candidate:
        return ""
    # Only treat inputs with an explicit scheme or protocol-relative prefix as
    # URLs; arbitrary strings should not be coerced into hostnames.
    if "://" in candidate or candidate.startswith("//"):
        host = urlsplit(candidate).hostname
        return (host or "").strip().lower()
    return ""


@dataclass(frozen=True, slots=True)
class UrlIdentity:
    """The persisted identity columns of one canonical HTTP(S) URL."""

    canonical_url: str
    apex_hostname: str
    subdomain: str | None
    is_https: bool
    path: str
    digest: UUID

    @property
    def hostname(self) -> str:
        if self.subdomain is None:
            return self.apex_hostname
        return f"{self.subdomain}.{self.apex_hostname}"

    @property
    def lock_order(self) -> tuple[str, str, str]:
        """Follow the apex -> full-domain -> URL identity lock hierarchy."""

        return self.apex_hostname, self.hostname, self.canonical_url


def url_identity(url: str) -> UrlIdentity:
    """Canonicalize ``url`` and project it onto the columns that identify it."""

    canonical = canonical_wire_url(url)
    parts = urlsplit(canonical)
    path = _identity_path(parts)
    apex, subdomain = extract_domain_parts(canonical)
    if not apex:
        raise ValueError("canonical URL has no persistable domain identity")
    return UrlIdentity(
        canonical_url=canonical,
        apex_hostname=apex,
        subdomain=subdomain,
        is_https=parts.scheme == "https",
        path=path,
        digest=path_digest(path),
    )
