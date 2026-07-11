from __future__ import annotations

from collections.abc import Mapping


IDEMPOTENCY_KEY_MAX_LENGTH = 512


def normalize_idempotency_key(value: object) -> str | None:
    """Validate an opaque Idempotency-Key without changing its identity."""

    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("Idempotency-Key must be a string")
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise ValueError("Idempotency-Key must not contain control characters")
    normalized = value.strip()
    if not normalized:
        return None
    if len(normalized) > IDEMPOTENCY_KEY_MAX_LENGTH:
        raise ValueError(
            f"Idempotency-Key must be at most {IDEMPOTENCY_KEY_MAX_LENGTH} characters"
        )
    return normalized


def idempotency_key_from_headers(headers: object) -> str | None:
    if headers is None:
        return None
    if not isinstance(headers, Mapping):
        raise TypeError("headers must be a mapping")

    values = [
        normalize_idempotency_key(value)
        for name, value in headers.items()
        if str(name).casefold() == "idempotency-key"
    ]
    distinct = {value for value in values if value is not None}
    if len(distinct) > 1:
        raise ValueError("conflicting Idempotency-Key headers")
    return next(iter(distinct), None)


def merge_idempotency_key_header(
    headers: object,
    idempotency_key: object,
) -> dict[str, object]:
    normalized_key = normalize_idempotency_key(idempotency_key)
    if headers is None:
        merged: dict[str, object] = {}
    elif isinstance(headers, Mapping):
        merged = {str(name): value for name, value in headers.items()}
    else:
        raise TypeError("headers must be a mapping")

    header_key = idempotency_key_from_headers(merged)
    if (
        normalized_key is not None
        and header_key is not None
        and normalized_key != header_key
    ):
        raise ValueError("Idempotency-Key conflicts with persisted request identity")

    effective_key = normalized_key or header_key
    if effective_key is None:
        return merged

    without_key = {
        name: value
        for name, value in merged.items()
        if name.casefold() != "idempotency-key"
    }
    without_key["Idempotency-Key"] = effective_key
    return without_key


__all__ = [
    "IDEMPOTENCY_KEY_MAX_LENGTH",
    "idempotency_key_from_headers",
    "merge_idempotency_key_header",
    "normalize_idempotency_key",
]
