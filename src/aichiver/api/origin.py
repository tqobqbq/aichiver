from __future__ import annotations

from urllib.parse import urlsplit

from aichiver.url_identity import canonical_origin


def same_origin(value: str, expected: str) -> bool:
    """Compare a bare Origin header with one configured HTTP origin."""
    try:
        return urlsplit(value).path == "" and canonical_origin(value) == canonical_origin(expected)
    except ValueError:
        return False


__all__ = ["same_origin"]
