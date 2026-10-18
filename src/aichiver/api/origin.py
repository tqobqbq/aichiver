from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

from fastapi import Request

from aichiver.url_identity import canonical_origin


type OriginKey = tuple[str, str, int]


def request_uses_origin(request: Request, configured_origin: str) -> bool:
    """Return whether one request URL belongs to the configured HTTP origin."""

    try:
        actual = _url_origin_key(str(request.url))
        configured = _bare_origin_key(configured_origin, allow_trailing_slash=True)
    except ValueError:
        return False
    return actual == configured


def same_origin(value: str, expected: str) -> bool:
    """Compare an Origin header value with one configured HTTP origin."""

    try:
        actual = _bare_origin_key(value, allow_trailing_slash=False)
        configured = _bare_origin_key(expected, allow_trailing_slash=True)
    except ValueError:
        return False
    return actual == configured


def _url_origin_key(value: str) -> OriginKey:
    try:
        parts = urlsplit(value)
        return _origin_key(canonical_origin(urlunsplit((parts.scheme, parts.netloc, "", "", ""))))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid HTTP origin") from exc


def _bare_origin_key(value: str, *, allow_trailing_slash: bool) -> OriginKey:
    try:
        parts = urlsplit(value)
        allowed_paths = {"", "/"} if allow_trailing_slash else {""}
        if (
            parts.path not in allowed_paths
            or parts.query
            or parts.fragment
            or parts.username is not None
            or parts.password is not None
        ):
            raise ValueError(
                "origin must not contain credentials, a path, query, or fragment"
            )
        return _origin_key(canonical_origin(value))
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid HTTP origin") from exc


def _origin_key(canonical: str) -> OriginKey:
    parts = urlsplit(canonical)
    port = parts.port if parts.port is not None else (443 if parts.scheme == "https" else 80)
    return parts.scheme, parts.hostname, port


__all__ = ["canonical_origin", "request_uses_origin", "same_origin"]
