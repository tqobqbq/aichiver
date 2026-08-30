from __future__ import annotations

from urllib.parse import urlsplit

from fastapi import Request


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


def canonical_origin(value: str) -> str:
    """Validate and render an absolute HTTP origin in canonical wire form."""

    scheme, hostname, port = _bare_origin_key(value, allow_trailing_slash=True)
    default_port = 443 if scheme == "https" else 80
    host = f"[{hostname}]" if ":" in hostname else hostname
    suffix = f":{port}" if port != default_port else ""
    return f"{scheme}://{host}{suffix}"


def _url_origin_key(value: str) -> OriginKey:
    try:
        parts = urlsplit(value)
        return _origin_key(parts.scheme, parts.hostname, parts.port)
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
        return _origin_key(parts.scheme, parts.hostname, parts.port)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid HTTP origin") from exc


def _origin_key(scheme: str, hostname: str | None, port: int | None) -> OriginKey:
    normalized_scheme = scheme.casefold()
    if normalized_scheme not in {"http", "https"} or not hostname:
        raise ValueError("origin must use HTTP(S) and include a host")
    return (
        normalized_scheme,
        hostname.casefold(),
        port if port is not None else (443 if normalized_scheme == "https" else 80),
    )


__all__ = ["canonical_origin", "request_uses_origin", "same_origin"]
