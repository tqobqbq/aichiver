from datetime import UTC, datetime

from aichiver.api.pagination import cursor_datetime, datetime_cursor_value


def test_opaque_datetime_cursor_round_trips_pre_epoch_instants() -> None:
    value = datetime(1969, 12, 31, 23, 59, 59, 500_000, tzinfo=UTC)

    encoded = datetime_cursor_value(value)

    assert encoded == -500_000
    assert cursor_datetime({"at": encoded}, "at") == value
