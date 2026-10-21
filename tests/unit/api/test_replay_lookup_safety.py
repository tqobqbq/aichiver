from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aichiver.api.captures import _capture_payload, get_capture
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
        error_kind=None,
        error_message=None,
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
        "error_kind": None,
        "error_message": None,
    }


def test_failed_capture_payload_preserves_absent_artifact_and_error() -> None:
    capture = SimpleNamespace(
        id=pack_capture_id(2_097_152, 0, 2), url_id=3,
        final_url_override=None, http_status=None, content_type_code=2,
        artifact_id=None, error_kind="network_error", error_message="connection refused",
    )
    payload = _capture_payload(capture, "get", SimpleNamespace(), "https://example.com/page")
    assert payload["artifact_id"] is None
    assert payload["http_status"] is None
    assert payload["error_kind"] == "network_error"
    assert payload["error_message"] == "connection refused"
