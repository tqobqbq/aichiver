from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from webarchiver.api.deps import db_session
from webarchiver.api.routes_archive import create_archive_capture
from webarchiver.api.routes_captures import (
    _capture_payload,
    router as captures_router,
)
from webarchiver.api.routes_domains import _domain_capture_item
from webarchiver.api.routes_executions import (
    _capture_item as _execution_capture_item,
    router as executions_router,
)
from webarchiver.api.routes_frontier import _capture_identity_fields_wire
from webarchiver.api.routes_human_labels import router as human_labels_router
from webarchiver.api.routes_replay import router as replay_router
from webarchiver.api.routes_tables import _filter_expression
from webarchiver.application.capture_manifest import _capture_manifest
from webarchiver.application.human_labels import HumanLabelService
from webarchiver.artifact_locator import pack_artifact_id
from webarchiver.capture_identity import pack_capture_id
from webarchiver.db.models import GetCapture
from webarchiver.replay.capture_lookup import ReplaySelection
from webarchiver.replay.memento import timemap_entry
from webarchiver.time import PROJECT_EPOCH_UTC, unix_seconds


CAPTURE_ID = pack_capture_id(2_097_152, 0, 1)
CAPTURE_ID_TEXT = "9007199254740993"
CAPTURE_SECOND = unix_seconds(PROJECT_EPOCH_UTC) + 2_097_152
ARTIFACT_ID = pack_artifact_id(8_192, 1)
ARTIFACT_ID_TEXT = "9007199254740993"


def test_capture_route_parameters_are_openapi_strings() -> None:
    app = _wire_app()
    schema = app.openapi()
    parameters = (
        ("/api/captures/{capture_kind}/{capture_id}", "capture_id"),
        ("/api/executions/trace/{capture_kind}/{capture_id}", "capture_id"),
        (
            "/api/replay/{capture_kind}/{capture_id}/readiness-profile",
            "capture_id",
        ),
        ("/api/human-labels/history", "subject_id"),
    )

    for path, name in parameters:
        operation = schema["paths"][path]["get"]
        parameter = next(item for item in operation["parameters"] if item["name"] == name)
        assert parameter["schema"]["type"] == "string"


@pytest.mark.parametrize(
    "path",
    (
        "/api/captures/get/09007199254740993",
        "/api/executions/trace/get/+9007199254740993",
        "/api/replay/get/9007199254740993.0/readiness-profile",
        (
            "/api/human-labels/history?kind=capture_quality"
            "&subject_kind=get_capture&subject_id=9007199254740993.0"
        ),
    ),
)
def test_capture_route_parameters_reject_noncanonical_decimal_strings(path: str) -> None:
    with TestClient(_wire_app()) as client:
        response = client.get(path)

    assert response.status_code == 400


def test_generic_capture_table_filter_strictly_parses_decimal_string() -> None:
    expression = _filter_expression(
        GetCapture.__table__.c.id,
        "eq",
        CAPTURE_ID_TEXT,
        table_name="get_captures",
    )

    assert expression.right.value == CAPTURE_ID
    with pytest.raises(HTTPException) as exc_info:
        _filter_expression(
            GetCapture.__table__.c.id,
            "eq",
            f"0{CAPTURE_ID_TEXT}",
            table_name="get_captures",
        )
    assert exc_info.value.status_code == 400


def test_capture_serializers_preserve_bigint_and_keep_other_scalars_numeric() -> None:
    capture = SimpleNamespace(
        id=CAPTURE_ID,
        url_id=7,
        final_url_override=None,
        http_status=200,
        content_type_code=3,
        artifact_id=ARTIFACT_ID,
    )
    url = SimpleNamespace(
        is_https=True,
        path="/page",
        request_content_type_code=5,
    )
    selection = ReplaySelection(
        kind="get",
        capture=capture,
        url=url,
        artifact=SimpleNamespace(),
        original_url="https://example.com/page",
        capture_second=CAPTURE_SECOND,
        response_content_type="text/html",
    )

    capture_payload = _capture_payload(
        capture,
        "get",
        url,
        "https://example.com/page",
    )
    domain_payload = _domain_capture_item(
        "get",
        SimpleNamespace(
            capture=capture,
            capture_second=CAPTURE_SECOND,
            original_url="https://example.com/page",
        ),
    )
    execution_payload = _execution_capture_item(selection)
    manifest_payload = _capture_manifest(
        capture,
        capture_kind="get",
        original_url="https://example.com/page",
        request_content_type_code=None,
    )
    label_payload = HumanLabelService._subject(
        "get_capture",
        selection,
    )
    timemap_payload = timemap_entry(
        capture_id=CAPTURE_ID,
        capture_second=CAPTURE_SECOND,
        original_url="https://example.com/page",
    )

    for payload in (
        capture_payload,
        domain_payload,
        execution_payload,
        manifest_payload,
        label_payload,
    ):
        assert payload["id"] == CAPTURE_ID_TEXT
    assert timemap_payload["capture_id"] == CAPTURE_ID_TEXT
    assert capture_payload["url_id"] == 7
    assert type(capture_payload["url_id"]) is int
    assert capture_payload["artifact_id"] == ARTIFACT_ID_TEXT
    assert domain_payload["captured_at"] == CAPTURE_SECOND
    assert type(domain_payload["captured_at"]) is int


def test_archive_create_response_uses_lossless_id_strings_and_unix_second() -> None:
    finished_at = datetime(2026, 9, 1, 12, 34, 56, 999_999, tzinfo=UTC)
    service = MagicMock()
    service.capture_url.return_value = {
        "url": "https://example.com/page",
        "capture_kind": "get",
        "capture_id": CAPTURE_ID,
        "url_id": 7,
        "artifact_id": ARTIFACT_ID,
        "request_artifact_id": ARTIFACT_ID,
        "response_artifact_id": ARTIFACT_ID,
        "finished_at": finished_at,
    }
    db = MagicMock()
    execution_scope = SimpleNamespace()

    payload = create_archive_capture(
        {"url": "https://example.com/page"},
        db=db,
        execution_scope=execution_scope,
        service=service,
    )

    service.capture_url.assert_called_once_with(
        db,
        "https://example.com/page",
        proxy_url=None,
        request_method="get",
        request_body="",
        request_content_type=None,
        execution_scope=execution_scope,
    )
    assert payload == {
        "capture_kind": "get",
        "capture_id": CAPTURE_ID_TEXT,
        "url_id": 7,
        "artifact_id": ARTIFACT_ID_TEXT,
        "request_artifact_id": ARTIFACT_ID_TEXT,
        "response_artifact_id": ARTIFACT_ID_TEXT,
        "finished_at": unix_seconds(finished_at),
    }
    db.commit.assert_not_called()
    db.rollback.assert_not_called()


def test_frontier_nested_capture_id_fields_are_decimal_strings() -> None:
    finished_at = datetime(2026, 9, 1, tzinfo=UTC)
    frontier = _capture_identity_fields_wire(
        {
            "capture_id": CAPTURE_ID,
            "url_id": 7,
            "finished_at": finished_at,
            "nested": (
                {
                    "last_capture_id": CAPTURE_ID,
                    "from_capture_id": CAPTURE_ID,
                    "to_capture_id": CAPTURE_ID,
                },
            ),
        }
    )

    assert frontier == {
        "capture_id": CAPTURE_ID_TEXT,
        "url_id": 7,
        "finished_at": unix_seconds(finished_at),
        "nested": [
            {
                "last_capture_id": CAPTURE_ID_TEXT,
                "from_capture_id": CAPTURE_ID_TEXT,
                "to_capture_id": CAPTURE_ID_TEXT,
            }
        ],
    }


def _wire_app() -> FastAPI:
    app = FastAPI()
    app.include_router(captures_router)
    app.include_router(executions_router)
    app.include_router(human_labels_router)
    app.include_router(replay_router)
    app.dependency_overrides[db_session] = lambda: SimpleNamespace()
    return app
