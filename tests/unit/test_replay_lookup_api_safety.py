from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from webarchiver.api.routes_captures import _capture_payload, get_capture
from webarchiver.application.capture_replay_interpretation import _dependency_qa
from webarchiver.db.models import GetCapture, GetUrl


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
    capture = SimpleNamespace(
        id=7,
        url_id=3,
        final_url_override=None,
        http_status=200,
        finished_at=None,
        content_type_code=2,
        artifact_id=9,
    )
    url = SimpleNamespace(original_url="https://example.com/page")

    assert _capture_payload(capture, "get", url) == {
        "id": 7,
        "kind": "get",
        "url_id": 3,
        "final_url": "https://example.com/page",
        "http_status": 200,
        "captured_at": None,
        "content_type_code": 2,
        "artifact_id": 9,
    }


def test_dependency_qa_uses_get_replay_canonical_http_identity() -> None:
    get_query = MagicMock()
    get_query.join.return_value.filter.return_value.all.return_value = [
        (
            "HTTPS://CDN.EXAMPLE.COM:443/assets/app.js",
            "https://origin.example.com/assets/app.js",
        ),
        (None, "https://cdn.example.com:8443/assets/logo.png"),
    ]
    db = MagicMock()
    db.query.return_value = get_query

    result = _dependency_qa(
        db,
        [
            {
                "artifact_id": 9,
                "index": {
                    "dependencies": [
                        {
                            "resolved_url": "https://cdn.example.com/assets/app.js",
                            "source": "html_attr:src",
                        },
                        {
                            "resolved_url": "https://cdn.example.com/assets/logo.png",
                            "source": "html_attr:src",
                        },
                        {
                            "resolved_url": "https://post-only.example.com/result.json",
                            "source": "html_attr:src",
                        },
                    ]
                },
            }
        ],
    )

    assert result["archived_dependency_count"] == 1
    assert result["missing_dependency_count"] == 2
    assert [
        dependency["resolved_url"]
        for dependency in result["missing_dependencies"]
    ] == [
        "https://cdn.example.com/assets/logo.png",
        "https://post-only.example.com/result.json",
    ]
    db.query.assert_called_once_with(
        GetCapture.final_url_override,
        GetUrl.original_url,
    )
