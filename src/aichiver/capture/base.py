from __future__ import annotations


def validate_http_status(value: object) -> int | None:
    """Return a persistable HTTP response status, or ``None``."""

    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 100 <= value <= 599:
        raise ValueError("HTTP status must be an integer in 100..599 or None")
    return value
