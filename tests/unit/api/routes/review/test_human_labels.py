from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from fastapi import HTTPException

from aichiver.api.routes.review import human_labels as routes_human_labels

from aichiver.api.routes.review.human_labels import (
    _subject_id_from_json,
    _subject_id_from_query,
)

from aichiver.application.review.human_labels import HumanLabelError

from aichiver.capture_identity import pack_capture_id

from aichiver.replay.capture_lookup import ReplayGraphError


def test_capture_label_inputs_parse_lossless_decimal_strings_only() -> None:
    capture_id = pack_capture_id(2_097_152, 0, 1)

    assert _subject_id_from_json("get_capture", "9007199254740993") == capture_id
    assert _subject_id_from_query("post_capture", "9007199254740993") == capture_id
    with pytest.raises(HumanLabelError, match="decimal string"):
        _subject_id_from_json("get_capture", capture_id)


def test_capture_queue_rejects_unsupported_cursor_slot_as_400() -> None:
    foreign_slot_id = pack_capture_id(100, 1, 1)

    with pytest.raises(HTTPException) as exc_info:
        routes_human_labels.label_queue(
            kind="capture_quality",
            subject_kind="get_capture",
            after_id=str(foreign_slot_id),
            limit=20,
            db=MagicMock(),
        )

    assert exc_info.value.status_code == 400
    assert "after_id is invalid" in str(exc_info.value.detail)


@pytest.mark.parametrize(
    ("service_method", "invoke"),
    [
        (
            "queue",
            lambda capture_id, db: routes_human_labels.label_queue(
                kind="capture_quality",
                subject_kind="get_capture",
                after_id=None,
                limit=20,
                db=db,
            ),
        ),
        (
            "append",
            lambda capture_id, db: routes_human_labels.append_label(
                {
                    "kind": "capture_quality",
                    "subject_kind": "get_capture",
                    "subject_id": str(capture_id),
                    "label": "good",
                },
                db=db,
            ),
        ),
        (
            "history",
            lambda capture_id, db: routes_human_labels.label_history(
                kind="capture_quality",
                subject_kind="get_capture",
                subject_id=str(capture_id),
                before_id=None,
                limit=50,
                db=db,
            ),
        ),
    ],
)
def test_human_label_capture_graph_failures_map_to_503(
    monkeypatch: pytest.MonkeyPatch,
    service_method: str,
    invoke,
) -> None:
    capture_id = pack_capture_id(100, 0, 1)
    monkeypatch.setattr(
        routes_human_labels.human_label_service,
        service_method,
        MagicMock(side_effect=ReplayGraphError("incomplete Capture graph")),
    )

    with pytest.raises(HTTPException) as exc_info:
        invoke(capture_id, MagicMock())

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["reason"] == "capture_graph_invalid"
