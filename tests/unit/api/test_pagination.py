import base64
import json
from datetime import UTC, datetime

import pytest

from aichiver.api.pagination import (
    CursorError,
    cursor_datetime,
    decode_cursor,
    encode_cursor,
)
from aichiver.time import unix_microseconds


def test_opaque_datetime_cursor_round_trips_pre_epoch_instants() -> None:
    value = datetime(1969, 12, 31, 23, 59, 59, 500_000, tzinfo=UTC)

    encoded = unix_microseconds(value)

    assert encoded == -500_000
    assert cursor_datetime({"at": encoded}, "at") == value


def _payload(cursor: str) -> dict[str, object]:
    raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
    decoded = json.loads(raw)
    assert isinstance(decoded, dict)
    return decoded


def test_cursor_embeds_exact_canonical_filters_without_a_digest() -> None:
    cursor = encode_cursor(
        "items",
        {"id": 9},
        filters={"status": "active", "count": 2, "nested": {"b": 1}},
    )

    payload = _payload(cursor)
    assert payload["filters"] == {
        "count": 2,
        "nested": {"b": 1},
        "status": "active",
    }
    assert decode_cursor(
        cursor,
        "items",
        filters={"nested": {"b": 1}, "count": 2, "status": "active"},
    ) == {"id": 9}


def test_cursor_rejects_changed_filter_values() -> None:
    cursor = encode_cursor("items", {"id": 9}, filters={"status": "active"})

    with pytest.raises(CursorError, match="current filters"):
        decode_cursor(cursor, "items", filters={"status": "paused"})
