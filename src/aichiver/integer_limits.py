from __future__ import annotations

SIGNED_INT16_MIN = -(1 << 15)
SIGNED_INT16_MAX = (1 << 15) - 1
SIGNED_INT32_MIN = -(1 << 31)
SIGNED_INT32_MAX = (1 << 31) - 1
SIGNED_INT64_MIN = -(1 << 63)
SIGNED_INT64_MAX = (1 << 63) - 1


def _validate_signed_int(
    value: object,
    *,
    minimum: int,
    maximum: int,
    label: str,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise ValueError(f"{label} must be an integer in {minimum}..{maximum}")
    return value


def validate_signed_int32(value: object, *, label: str) -> int:
    """Return any value that PostgreSQL ``INTEGER`` can store."""

    return _validate_signed_int(
        value,
        minimum=SIGNED_INT32_MIN,
        maximum=SIGNED_INT32_MAX,
        label=label,
    )


def validate_nonzero_signed_int32(value: object, *, label: str) -> int:
    """Return a nonzero value that PostgreSQL ``INTEGER`` can store."""

    validated = validate_signed_int32(value, label=label)
    if validated == 0:
        raise ValueError(
            f"{label} must be a nonzero integer in "
            f"{SIGNED_INT32_MIN}..{SIGNED_INT32_MAX}"
        )
    return validated


def _validate_positive_signed_int(
    value: object,
    *,
    maximum: int,
    label: str,
) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= maximum
    ):
        raise ValueError(f"{label} must be an integer in 1..{maximum}")
    return value


def validate_positive_signed_int16(value: object, *, label: str) -> int:
    """Return a positive value that PostgreSQL ``SMALLINT`` can store."""

    return _validate_positive_signed_int(
        value,
        maximum=SIGNED_INT16_MAX,
        label=label,
    )


def validate_positive_signed_int32(value: object, *, label: str) -> int:
    """Return a positive value that PostgreSQL ``INTEGER`` can store."""

    return _validate_positive_signed_int(
        value,
        maximum=SIGNED_INT32_MAX,
        label=label,
    )


def validate_positive_signed_int64(value: object, *, label: str) -> int:
    """Return a positive value that PostgreSQL ``BIGINT`` can store."""

    return _validate_positive_signed_int(
        value,
        maximum=SIGNED_INT64_MAX,
        label=label,
    )


def saturating_increment_nonnegative_signed_int16(
    value: object,
    *,
    label: str,
) -> int:
    """Increment a nonnegative ``SMALLINT`` without allowing wraparound."""

    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= SIGNED_INT16_MAX
    ):
        raise ValueError(f"{label} must be an integer in 0..{SIGNED_INT16_MAX}")
    return min(value + 1, SIGNED_INT16_MAX)


def _validate_nonnegative_signed_int64(value: object, *, label: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= SIGNED_INT64_MAX
    ):
        raise ValueError(f"{label} operands must be integers in 0..{SIGNED_INT64_MAX}")
    return value


def checked_nonnegative_signed_int64_sum(
    left: object,
    right: object,
    *,
    label: str,
) -> int:
    """Add two nonnegative values without exceeding PostgreSQL ``BIGINT``."""

    left_value = _validate_nonnegative_signed_int64(left, label=label)
    right_value = _validate_nonnegative_signed_int64(right, label=label)
    if left_value > SIGNED_INT64_MAX - right_value:
        raise ValueError(f"{label} exceeds {SIGNED_INT64_MAX}")
    return left_value + right_value


__all__ = [
    "SIGNED_INT16_MIN",
    "SIGNED_INT16_MAX",
    "SIGNED_INT32_MIN",
    "SIGNED_INT32_MAX",
    "SIGNED_INT64_MIN",
    "SIGNED_INT64_MAX",
    "checked_nonnegative_signed_int64_sum",
    "saturating_increment_nonnegative_signed_int16",
    "validate_nonzero_signed_int32",
    "validate_positive_signed_int16",
    "validate_positive_signed_int32",
    "validate_positive_signed_int64",
    "validate_signed_int32",
]
