"""Shared named proxy routes for authoring probes and package HTTP calls."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

_DIRECT_PROXY_POOL = '{"routes":[]}'
_PROXY_ROUTE_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")


def parse_proxy_pool(raw: str) -> dict[str, str]:
    text = str(raw or "").strip() or _DIRECT_PROXY_POOL
    if len(text.encode("utf-8")) > 64 * 1024:
        raise ValueError("authoring proxy pool configuration is too large")
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("authoring proxy pool configuration must be JSON") from exc
    if not isinstance(payload, dict) or set(payload) != {"routes"}:
        raise ValueError("authoring proxy pool configuration is malformed")
    routes = payload.get("routes")
    if not isinstance(routes, list) or len(routes) > 32:
        raise ValueError("authoring proxy pool routes are malformed")
    normalized: list[dict[str, str]] = []
    names: set[str] = set()
    for route in routes:
        if not isinstance(route, dict) or set(route) != {"name", "url"}:
            raise ValueError("authoring proxy pool route is malformed")
        name = route.get("name")
        url = route.get("url")
        if (
            type(name) is not str
            or _PROXY_ROUTE_NAME.fullmatch(name) is None
            or name == "direct"
            or name in names
            or type(url) is not str
            or not url
            or url != url.strip()
            or any(
                ord(character) < 0x20 or ord(character) == 0x7F
                for character in url
            )
        ):
            raise ValueError("authoring proxy pool route is malformed")
        # Keep malformed authority forms on the bounded configuration error
        # path.  ``urlsplit`` raises ``ValueError`` for e.g. an unmatched
        # IPv6 bracket; leaking that implementation exception makes preflight
        # diagnostics noisy and inconsistent with the proxy-pool tool.
        try:
            parsed = urlsplit(url)
        except ValueError as exc:
            raise ValueError("authoring proxy pool route URL is invalid") from exc
        if (
            parsed.scheme not in {"http", "https", "socks5", "socks5h"}
            or not parsed.hostname
            or parsed.query
            or parsed.fragment
            or parsed.path not in {"", "/"}
        ):
            raise ValueError("authoring proxy pool route URL is invalid")
        try:
            parsed.port
        except ValueError as exc:
            raise ValueError("authoring proxy pool route URL is invalid") from exc
        normalized.append({"name": name, "url": url})
        names.add(name)
    return {route["name"]: route["url"] for route in normalized}


__all__ = ["parse_proxy_pool"]
