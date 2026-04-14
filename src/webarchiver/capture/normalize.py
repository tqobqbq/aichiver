from __future__ import annotations

from urllib.parse import urldefrag, urlsplit, urlunsplit


def normalize_url(url: str) -> str:
    clean, _fragment = urldefrag(url.strip())
    parts = urlsplit(clean)
    netloc = parts.netloc.lower()
    scheme = parts.scheme.lower() or "https"
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))
