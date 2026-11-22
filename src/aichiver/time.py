from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import overload

from aichiver.integer_limits import SIGNED_INT32_MAX


_UNIX_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SECONDS_PER_DAY = 86_400

PROJECT_EPOCH_UTC = datetime(2026, 8, 1, tzinfo=UTC)
PROJECT_SECOND_MAX = SIGNED_INT32_MAX
PROJECT_SECOND_HORIZON_UTC = PROJECT_EPOCH_UTC + timedelta(
    seconds=PROJECT_SECOND_MAX
)
PROJECT_EPOCH_UNIX_SECOND = int(PROJECT_EPOCH_UTC.timestamp())
PROJECT_HORIZON_UNIX_SECOND = PROJECT_EPOCH_UNIX_SECOND + PROJECT_SECOND_MAX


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


def encode_project_second(value: datetime) -> int:
    """Encode an aware instant as a UTC ProjectSecond, flooring fractions.

    The epoch is a durable format constant that callers cannot override.
    """

    delta = value - PROJECT_EPOCH_UTC
    return delta.days * _SECONDS_PER_DAY + delta.seconds


def encode_deadline_project_second(value: datetime) -> int:
    """Encode a deadline, rounding up so persistence never makes it earlier."""

    delta = value - PROJECT_EPOCH_UTC
    return delta.days * _SECONDS_PER_DAY + delta.seconds + bool(delta.microseconds)


def decode_project_second(value: int) -> datetime:
    """Decode one persisted ProjectSecond to an aware UTC datetime."""

    return PROJECT_EPOCH_UTC + timedelta(seconds=value)


__all__ = [
    "PROJECT_EPOCH_UTC",
    "PROJECT_EPOCH_UNIX_SECOND",
    "PROJECT_HORIZON_UNIX_SECOND",
    "PROJECT_SECOND_HORIZON_UTC",
    "PROJECT_SECOND_MAX",
    "decode_project_second",
    "encode_deadline_project_second",
    "encode_project_second",
    "unix_seconds",
]
