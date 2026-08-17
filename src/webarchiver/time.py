from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import overload

from webarchiver.integer_limits import SIGNED_INT32_MAX


_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SECONDS_PER_DAY = 86_400
_MICROSECONDS_PER_SECOND = 1_000_000

PROJECT_EPOCH_UTC = datetime(2026, 8, 1, tzinfo=UTC)
PROJECT_SECOND_MAX = SIGNED_INT32_MAX
PROJECT_SECOND_HORIZON_UTC = PROJECT_EPOCH_UTC + timedelta(
    seconds=PROJECT_SECOND_MAX
)


def _since_epoch(value: datetime) -> timedelta:
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC) - _UNIX_EPOCH


@overload
def unix_seconds(value: datetime) -> int: ...


@overload
def unix_seconds(value: object) -> int | None: ...


def unix_seconds(value: object) -> int | None:
    if not isinstance(value, datetime):
        return None
    delta = _since_epoch(value)
    return delta.days * _SECONDS_PER_DAY + delta.seconds


def unix_microseconds(value: datetime) -> int:
    delta = _since_epoch(value)
    seconds = delta.days * _SECONDS_PER_DAY + delta.seconds
    return seconds * _MICROSECONDS_PER_SECOND + delta.microseconds


def datetime_from_unix_microseconds(value: int) -> datetime:
    seconds, microseconds = divmod(value, _MICROSECONDS_PER_SECOND)
    return _UNIX_EPOCH + timedelta(seconds=seconds, microseconds=microseconds)


def validate_project_second(value: object) -> int:
    """Return one valid persisted ProjectSecond integer.

    ``bool`` is rejected explicitly even though it subclasses ``int``.  This
    validator is the only integer entry point for ProjectSecond consumers;
    datetime values must go through :func:`encode_project_second` instead.
    """

    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError("project second must be an integer")
    if not 0 <= value <= PROJECT_SECOND_MAX:
        raise ValueError(
            f"project second must be in 0..{PROJECT_SECOND_MAX}, got {value}"
        )
    return value


def _project_delta(value: object) -> timedelta:
    if not isinstance(value, datetime):
        raise TypeError("project time must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("project time must be timezone-aware")
    return value.astimezone(UTC) - PROJECT_EPOCH_UTC


def _whole_project_seconds(delta: timedelta) -> int:
    """Floor a timedelta to whole seconds without binary floating point."""

    return delta.days * _SECONDS_PER_DAY + delta.seconds


def encode_project_second(value: datetime) -> int:
    """Encode an observed instant as a UTC ProjectSecond, flooring fractions.

    The epoch is a durable format constant.  Callers cannot supply or override
    it, and out-of-range instants fail instead of saturating or wrapping.
    """

    return validate_project_second(_whole_project_seconds(_project_delta(value)))


def encode_deadline_project_second(value: datetime) -> int:
    """Encode a deadline, rounding up so persistence never makes it earlier."""

    delta = _project_delta(value)
    if delta.days < 0:
        raise ValueError("project time precedes PROJECT_EPOCH_UTC")
    seconds = _whole_project_seconds(delta)
    if delta.microseconds:
        seconds += 1
    return validate_project_second(seconds)


def decode_project_second(value: int) -> datetime:
    """Decode one persisted ProjectSecond to an aware UTC datetime."""

    return PROJECT_EPOCH_UTC + timedelta(seconds=validate_project_second(value))


__all__ = [
    "PROJECT_EPOCH_UTC",
    "PROJECT_SECOND_HORIZON_UTC",
    "PROJECT_SECOND_MAX",
    "datetime_from_unix_microseconds",
    "decode_project_second",
    "encode_deadline_project_second",
    "encode_project_second",
    "unix_microseconds",
    "unix_seconds",
    "validate_project_second",
]
