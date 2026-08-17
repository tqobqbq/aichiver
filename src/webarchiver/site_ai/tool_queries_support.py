from __future__ import annotations


def _bounded_int(value: object, *, default: int, maximum: int, minimum: int = 0) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(parsed, minimum), maximum)


def _required_int(value: object, name: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= (1 << 63) - 1
    ):
        raise ValueError(
            f"{name} must be an integer in 0..{(1 << 63) - 1}"
        )
    return value

