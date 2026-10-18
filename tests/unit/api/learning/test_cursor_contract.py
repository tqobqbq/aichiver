import pytest

from aichiver.api.pagination import CursorError
from aichiver.api.learning.topic_review import _review_cursor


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


def test_topic_review_cursor_rejects_id_outside_signed_int32() -> None:
    key = {
        "topic_score": 1,
        "uncertainty": 2,
        "priority": 3,
        "url_id": 1 << 31,
    }

    with pytest.raises(CursorError):
        _review_cursor(key)
