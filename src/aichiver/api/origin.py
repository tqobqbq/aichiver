from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request

from aichiver.url_identity import canonical_origin


def request_uses_origin(request: Request, configured_origin: str) -> bool:
    """Return whether one request URL belongs to the configured HTTP origin."""
    try:
        parts = urlsplit(str(request.url))
        return canonical_origin(f"{parts.scheme}://{parts.netloc}") == canonical_origin(configured_origin)
    except ValueError:
        return False


def same_origin(value: str, expected: str) -> bool:
    """Compare a bare Origin header with one configured HTTP origin."""
    try:
        return urlsplit(value).path == "" and canonical_origin(value) == canonical_origin(expected)
    except ValueError:
        return False


__all__ = ["request_uses_origin", "same_origin"]
