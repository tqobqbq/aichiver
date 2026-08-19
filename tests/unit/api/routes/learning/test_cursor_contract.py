from datetime import UTC, datetime

import pytest

from aichiver.api.pagination import CursorError
from aichiver.api.routes.learning.topic_review import _history_cursor, _review_cursor


def test_topic_review_cursors_accept_full_signed_int32_identities() -> None:
    minimum = -(1 << 31)

    assert _review_cursor(
        {
            "topic_score": 1,
            "uncertainty": 2,
            "priority": 3,
            "url_id": minimum,
        }
    ) == (1, 2, 3, minimum)
    assert _history_cursor({"created_us": 0, "id": minimum}) == (
        datetime(1970, 1, 1, tzinfo=UTC),
        minimum,
    )


@pytest.mark.parametrize("field", ("url_id", "id"))
def test_topic_review_cursors_reject_ids_outside_signed_int32(field: str) -> None:
    key = {
        "topic_score": 1,
        "uncertainty": 2,
        "priority": 3,
        "url_id": 1,
        "created_us": 0,
        "id": 1,
        field: 1 << 31,
    }

    with pytest.raises(CursorError):
        (_review_cursor if field == "url_id" else _history_cursor)(key)
