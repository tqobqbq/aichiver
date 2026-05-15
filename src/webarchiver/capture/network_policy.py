from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from ipaddress import ip_address
from urllib.parse import urlsplit


class NetworkRouteAction(StrEnum):
    BLOCK = "block"
    PASS_THROUGH = "pass_through"
    ROUTE_AS_CRAWL = "route_as_crawl"


@dataclass(frozen=True, slots=True)
class NetworkRouteDecision:
    action: NetworkRouteAction
    reason: str


_ANALYTICS_HOST_PARTS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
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
    if host in {"localhost", "metadata.google.internal"}:
        return True
    try:
        parsed = ip_address(host)
    except ValueError:
        return False
    return parsed.is_private or parsed.is_loopback or parsed.is_link_local
