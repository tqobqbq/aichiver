from __future__ import annotations

from urllib.parse import urlparse


def extract_apex_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def extract_domain_parts(url: str) -> tuple[str | None, str | None]:
    host = (urlparse(url).hostname or "").strip().lower()
    if not host:
        return None, None
    parts = host.split(".")
    if len(parts) >= 2:
        apex = ".".join(parts[-2:])
        subdomain = host[: -(len(apex) + 1)] if host != apex else ""
        return apex, subdomain or None
    return host, None
