from __future__ import annotations

import socket
from dataclasses import dataclass
from enum import StrEnum
from ipaddress import IPv4Address, IPv6Address, ip_address
from urllib.parse import urlsplit


class NetworkRouteAction(StrEnum):
    BLOCK = "block"
    PASS_THROUGH = "pass_through"
    ROUTE_AS_CRAWL = "route_as_crawl"


@dataclass(frozen=True, slots=True)
class NetworkRouteDecision:
    action: NetworkRouteAction
    reason: str


class NetworkTargetBlocked(ValueError):
    """A requested network target could not be proved to be public."""


@dataclass(frozen=True, slots=True)
class PublicHttpTarget:
    """One canonical host/port and the exact public addresses it resolved to.

    The address set is an input to the direct connection boundary.  It is not
    a transferable approval for a hostname: callers must obtain a fresh value
    for every new TCP connection (including every followed redirect).
    """

    scheme: str
    ascii_host: str
    port: int
    addresses: tuple[IPv4Address | IPv6Address, ...]


_ANALYTICS_HOST_PARTS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
)
_LOCAL_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "metadata.google.internal",
    }
)


def require_http_url_syntax(url: str) -> None:
    """Reject ambiguous HTTP(S) URLs and explicit non-public targets.

    This check performs no DNS I/O.  It is suitable before admission into a
    bounded network worker; the worker must still call
    :func:`require_public_http_url` immediately before connecting.
    """

    _parse_http_target(url)


def resolve_public_http_target(url: str) -> PublicHttpTarget:
    """Reject HTTP(S) URLs whose resolved host is not wholly public.

    Hostnames are resolved before transport and every returned address must be
    globally routable. Requiring *all* answers to be public prevents a mixed
    public/private DNS response from becoming a route into an internal network.
    Callers that follow redirects must invoke this for every outgoing request.

    This function alone is application-layer screening.  A direct transport
    closes the DNS-rebinding gap only when it connects to one of the returned
    numeric addresses and preserves ``ascii_host`` separately for HTTP Host,
    SNI, and certificate validation.  An HTTP or SOCKS proxy that receives the
    hostname can still resolve it independently and needs its own boundary.
    """

    scheme, ascii_host, port, literal = _parse_http_target(url)
    if literal is not None:
        addresses = (literal,)
    else:
        addresses = _resolve_host_addresses(ascii_host, port)
    if not addresses:
        raise NetworkTargetBlocked("dns_resolution_failed")
    if any(not _is_public_address(address) for address in addresses):
        raise NetworkTargetBlocked("non_public_target")
    return PublicHttpTarget(
        scheme=scheme,
        ascii_host=ascii_host,
        port=port,
        addresses=tuple(
            sorted(
                addresses,
                key=lambda address: (address.version, address.packed),
            )
        ),
    )


def require_public_http_url(url: str) -> None:
    """Reject a URL unless one fresh all-answers-public observation succeeds."""

    resolve_public_http_target(url)


def resolve_pinned_public_http_target(url: str) -> PublicHttpTarget:
    """Resolve at least one public address for an exact numeric connection pin.

    Mixed DNS answers remain unsafe for hostname-based transports, so
    :func:`resolve_public_http_target` still rejects them. A transport that
    replaces the target with one returned numeric address cannot connect to a
    discarded private answer; filtering is therefore both safe and necessary
    when local DNS adds unusable transition/private answers alongside a public
    address.
    """

    scheme, ascii_host, port, literal = _parse_http_target(url)
    addresses = (
        (literal,)
        if literal is not None
        else _resolve_host_addresses(ascii_host, port)
    )
    public = tuple(address for address in addresses if _is_public_address(address))
    if not public:
        raise NetworkTargetBlocked(
            "dns_resolution_failed" if not addresses else "non_public_target"
        )
    return PublicHttpTarget(
        scheme=scheme,
        ascii_host=ascii_host,
        port=port,
        addresses=tuple(
            sorted(public, key=lambda address: (address.version, address.packed))
        ),
    )


def _parse_http_target(
    url: str,
) -> tuple[str, str, int, IPv4Address | IPv6Address | None]:
    if (
        not isinstance(url, str)
        or not url
        or any(
            character == "\\"
            or character.isspace()
            or ord(character) < 0x20
            or 0x7F <= ord(character) <= 0x9F
            for character in url
        )
    ):
        raise NetworkTargetBlocked("invalid_url")
    try:
        parts = urlsplit(url)
        scheme = parts.scheme.casefold()
        host = parts.hostname
        port = parts.port
        has_userinfo = parts.username is not None or parts.password is not None
    except (TypeError, ValueError) as exc:
        raise NetworkTargetBlocked("invalid_url") from exc
    if scheme not in {"http", "https"} or not host or has_userinfo:
        raise NetworkTargetBlocked("invalid_url")

    normalized_host = host.rstrip(".").casefold()
    if (
        not normalized_host
        or normalized_host in _LOCAL_HOSTNAMES
        or normalized_host.endswith(".localhost")
    ):
        raise NetworkTargetBlocked("non_public_target")

    try:
        literal: IPv4Address | IPv6Address | None = ip_address(normalized_host)
    except ValueError:
        literal = None
    if literal is not None and not _is_public_address(literal):
        raise NetworkTargetBlocked("non_public_target")
    try:
        ascii_host = normalized_host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise NetworkTargetBlocked("invalid_url") from exc
    return scheme, ascii_host, port or (443 if scheme == "https" else 80), literal


def _resolve_host_addresses(host: str, port: int) -> tuple[IPv4Address | IPv6Address, ...]:
    try:
        answers = socket.getaddrinfo(
            host,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
        )
    except (OSError, UnicodeError) as exc:
        raise NetworkTargetBlocked("dns_resolution_failed") from exc

    addresses: set[IPv4Address | IPv6Address] = set()
    for family, _type, _protocol, _canonical_name, sockaddr in answers:
        if family not in {socket.AF_INET, socket.AF_INET6} or not sockaddr:
            continue
        try:
            addresses.add(ip_address(str(sockaddr[0]).split("%", 1)[0]))
        except ValueError as exc:
            raise NetworkTargetBlocked("dns_resolution_failed") from exc
    return tuple(addresses)


def _is_public_address(address: IPv4Address | IPv6Address) -> bool:
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return bool(
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_unspecified
    )


def decide_network_route(url: str, *, resource_type: str, method: str) -> NetworkRouteDecision:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        return NetworkRouteDecision(NetworkRouteAction.PASS_THROUGH, "non_http")
    host = parts.hostname or ""
    if _is_private_host(host):
        return NetworkRouteDecision(NetworkRouteAction.BLOCK, "private_network")
    if any(host == part or host.endswith(f".{part}") for part in _ANALYTICS_HOST_PARTS):
        return NetworkRouteDecision(NetworkRouteAction.PASS_THROUGH, "analytics")
    return NetworkRouteDecision(NetworkRouteAction.ROUTE_AS_CRAWL, "default_route_as_crawl")


def _is_private_host(host: str) -> bool:
    normalized = host.rstrip(".").casefold()
    if normalized in _LOCAL_HOSTNAMES or normalized.endswith(".localhost"):
        return True
    try:
        parsed = ip_address(normalized)
    except ValueError:
        return False
    return not _is_public_address(parsed)


__all__ = [
    "NetworkRouteAction",
    "NetworkRouteDecision",
    "NetworkTargetBlocked",
    "PublicHttpTarget",
    "decide_network_route",
    "require_http_url_syntax",
    "require_public_http_url",
    "resolve_pinned_public_http_target",
    "resolve_public_http_target",
]
