from __future__ import annotations


def is_html_content_type(content_type: str | None) -> bool:
    """True when the response media type explicitly says HTML.

    This is the routing predicate for captured responses (parse/extract/train
    vs. bytes-only storage). A missing content type is NOT HTML here — callers
    that want a lenient fallback must decide that themselves.
    """
    media_type = (content_type or "").split(";", 1)[0].strip().casefold()
    return media_type in {"text/html", "application/xhtml+xml"}


def validate_http_status(value: object) -> int | None:
    """Return a persistable HTTP response status, or ``None``."""

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 100 <= value <= 599:
        raise ValueError("HTTP status must be an integer in 100..599 or None")
    return value
