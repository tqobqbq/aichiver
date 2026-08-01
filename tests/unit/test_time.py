from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from webarchiver.api.keyset import cursor_datetime, datetime_cursor_value
from webarchiver.time import (
    datetime_from_unix_microseconds,
    unix_microseconds,
    unix_seconds,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(1969, 12, 31, 23, 59, 59, 1, tzinfo=UTC), -1),
        (datetime(1969, 12, 31, 23, 59, 59, 999_999, tzinfo=UTC), -1),
        (datetime(1970, 1, 1, tzinfo=UTC), 0),
        (datetime(1970, 1, 1, 0, 0, 0, 999_999, tzinfo=UTC), 0),
        (datetime(1970, 1, 1, 0, 0, 1, tzinfo=UTC), 1),
    ],
)
def test_unix_seconds_floors_exact_epoch_seconds(value: datetime, expected: int) -> None:
    assert unix_seconds(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (datetime(1969, 12, 31, 23, 59, 59, 1, tzinfo=UTC), -999_999),
        (datetime(1969, 12, 31, 23, 59, 59, 999_999, tzinfo=UTC), -1),
        (datetime(1970, 1, 1, tzinfo=UTC), 0),
        (datetime(1970, 1, 1, 0, 0, 0, 1, tzinfo=UTC), 1),
        (datetime(1970, 1, 1, 0, 0, 1, 234_567, tzinfo=UTC), 1_234_567),
    ],
)
def test_unix_microseconds_is_exact_and_invertible(value: datetime, expected: int) -> None:
    assert unix_microseconds(value) == expected
    assert datetime_from_unix_microseconds(expected) == value


def test_epoch_conversion_normalizes_offsets_and_treats_naive_values_as_utc() -> None:
    offset = timezone(timedelta(hours=8))
    local = datetime(1970, 1, 1, 8, 0, 0, 123_456, tzinfo=offset)
    naive_utc = datetime(1970, 1, 1, 0, 0, 0, 123_456)

    assert unix_seconds(local) == unix_seconds(naive_utc) == 0
    assert unix_microseconds(local) == unix_microseconds(naive_utc) == 123_456


def test_opaque_datetime_cursor_round_trips_pre_epoch_instants() -> None:
    value = datetime(1969, 12, 31, 23, 59, 59, 500_000, tzinfo=UTC)

    encoded = datetime_cursor_value(value)

    assert encoded == -500_000
    assert cursor_datetime({"at": encoded}, "at") == value
