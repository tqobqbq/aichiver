from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import overload


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SECONDS_PER_DAY = 86_400
_MICROSECONDS_PER_SECOND = 1_000_000


def _since_epoch(value: datetime) -> timedelta:
    normalized = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return normalized.astimezone(UTC) - _EPOCH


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
    return _EPOCH + timedelta(seconds=seconds, microseconds=microseconds)
