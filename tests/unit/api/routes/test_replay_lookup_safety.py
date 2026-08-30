from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aichiver.api.routes.captures import _capture_payload, get_capture
from aichiver.capture_identity import pack_capture_id
from aichiver.time import PROJECT_EPOCH_UTC, unix_seconds


def test_get_capture_rejects_unknown_kind_without_querying_post_captures() -> None:
    db = MagicMock()

    with pytest.raises(Exception) as exc_info:
        get_capture("delete", 7, db=db)

    assert getattr(exc_info.value, "status_code") == 400
    assert getattr(exc_info.value, "detail") == {
        "status": "error",
        "error_kind": "validation_error",
        "reason": "unsupported_capture_kind",
        "next_action": "fix_request",
    }
    db.query.assert_not_called()


def test_capture_payload_omits_unpersisted_completion_status() -> None:
    capture_id = pack_capture_id(2_097_152, 0, 1)
    capture = SimpleNamespace(
        id=capture_id,
        url_id=3,
        final_url_override=None,
        http_status=200,
        content_type_code=2,
        artifact_id=9,
    )
    url = SimpleNamespace()

    assert _capture_payload(capture, "get", url, "https://example.com/page") == {
        "id": "9007199254740993",
        "kind": "get",
        "url_id": 3,
        "final_url": "https://example.com/page",
        "http_status": 200,
        "captured_at": unix_seconds(PROJECT_EPOCH_UTC) + 2_097_152,
        "content_type_code": 2,
        "artifact_id": "9",
    }
