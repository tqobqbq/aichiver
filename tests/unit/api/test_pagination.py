import base64
import json

import pytest

from aichiver.api.pagination import (
    CursorError,
    decode_cursor,
    encode_cursor,
)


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


@pytest.mark.parametrize("character", ["界", "🌐", "\x01"])
def test_cursor_accepts_full_archive_filter_length(character):
    filters = {"capture_kind": "all", "q": character * 4096, "match": "contains"}
    position = {"kind": "get", "id": 2**63 - 1}
    cursor = encode_cursor("captures", position, filters=filters)
    assert decode_cursor(cursor, "captures", filters=filters) == position
