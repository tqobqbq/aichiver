from __future__ import annotations

from types import SimpleNamespace

from unittest.mock import MagicMock

import pytest

from aichiver.application.review import human_labels as human_labels_module

from aichiver.application.review.human_labels import HumanLabelError, HumanLabelService

from aichiver.capture_identity import pack_capture_id

from aichiver.replay.capture_lookup import ReplaySelection

from aichiver.time import PROJECT_EPOCH_UTC, unix_seconds


def test_capture_review_subject_omits_unpersisted_completion_status() -> None:
    capture_id = pack_capture_id(100, 0, 1)
    capture = SimpleNamespace(
        id=capture_id,
        url_id=3,
        final_url_override=None,
        http_status=200,
    )
    selection = ReplaySelection(
        kind="get",
        capture=capture,
        url=SimpleNamespace(),
        artifact=SimpleNamespace(),
        original_url="https://example.com/page",
        capture_second=unix_seconds(PROJECT_EPOCH_UTC) + 100,
        response_content_type="text/html",
    )

    assert HumanLabelService._subject(
        "get_capture",
        selection,
    ) == {
        "id": str(capture_id),
        "url": "https://example.com/page",
        "http_status": 200,
        "finished_at": unix_seconds(PROJECT_EPOCH_UTC) + 100,
    }


def test_capture_queue_uses_one_verified_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first_id = pack_capture_id(100, 0, 1)
    second_id = pack_capture_id(101, 0, 1)
    labeled_query = MagicMock()
    labeled_query.filter.return_value = labeled_query
    candidate_query = MagicMock()
    candidate_query.options.return_value = candidate_query
    candidate_query.filter.return_value = candidate_query
    candidate_query.order_by.return_value = candidate_query
    candidate_query.limit.return_value = candidate_query
    candidate_query.all.return_value = [
        SimpleNamespace(id=first_id),
        SimpleNamespace(id=second_id),
    ]
    db = MagicMock()
    db.query.side_effect = [labeled_query, candidate_query]
    selections = [
        ReplaySelection(
            kind="get",
            capture=SimpleNamespace(
                id=capture_id,
                final_url_override=None,
                http_status=200,
            ),
            url=SimpleNamespace(),
            artifact=SimpleNamespace(),
            original_url=f"https://example.com/{index}",
            capture_second=unix_seconds(PROJECT_EPOCH_UTC) + 100 + index,
            response_content_type="text/html",
        )
        for index, capture_id in enumerate((first_id, second_id))
    ]
    loader = MagicMock(return_value=selections)
    monkeypatch.setattr(human_labels_module, "capture_selections", loader)

    result = HumanLabelService().queue(
        db,
        kind="capture_quality",
        subject_kind="get_capture",
        after_id=None,
        limit=1,
    )

    assert [item["id"] for item in result["items"]] == [str(first_id)]
    assert result["has_more"] is True
    assert result["next_cursor"] == str(first_id)
    loader.assert_called_once_with(
        db,
        capture_kind="get",
        capture_ids=[first_id, second_id],
    )


def test_capture_subject_with_unsupported_slot_is_a_validation_error() -> None:
    foreign_slot_id = pack_capture_id(100, 1, 1)

    with pytest.raises(HumanLabelError, match="subject_id is invalid"):
        HumanLabelService().append(
            MagicMock(),
            kind="capture_quality",
            subject_kind="get_capture",
            subject_id=foreign_slot_id,
            label="good",
            note=None,
            reviewer=None,
            evidence=None,
        )
