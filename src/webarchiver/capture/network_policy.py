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


def require_public_http_url(url: str) -> None:
    """Reject HTTP(S) URLs whose host is not wholly public.

    Hostnames are resolved before transport and every returned address must be
    globally routable. Requiring *all* answers to be public prevents a mixed
    public/private DNS response from becoming a route into an internal network.
    Callers that follow redirects must invoke this for every outgoing request.

    This is application-layer screening, not DNS/IP pinning: the transport (or
    a selected proxy) may resolve the hostname again. Deployments that must
    resist adversarial DNS rebinding still need an egress policy that denies
    non-public destinations at the connection boundary.
    """

    try:
        parts = urlsplit(str(url))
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
        literal = ip_address(normalized_host)
    except ValueError:
        try:
            ascii_host = normalized_host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise NetworkTargetBlocked("invalid_url") from exc
        addresses = _resolve_host_addresses(
            ascii_host,
            port or (443 if scheme == "https" else 80),
        )
        if not addresses:
            raise NetworkTargetBlocked("dns_resolution_failed")
    else:
        addresses = (literal,)

    if any(not _is_public_address(address) for address in addresses):
        raise NetworkTargetBlocked("non_public_target")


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
    _ = resource_type
    _ = method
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
