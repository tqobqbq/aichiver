from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from aichiver.api.deps import db_session
from aichiver.api.routes.archive.routes import create_archive_capture
from aichiver.api.routes.captures import (
    _capture_payload,
    router as captures_router,
)
from aichiver.api.routes.domains import _domain_capture_item
from aichiver.api.routes.replay import router as replay_router
from aichiver.application.domains.models import DomainCaptureView
from aichiver.artifact_locator import pack_artifact_id
from aichiver.capture_identity import pack_capture_id
from aichiver.time import PROJECT_EPOCH_UTC, unix_seconds

CAPTURE_ID = pack_capture_id(2_097_152, 0, 1)
CAPTURE_ID_TEXT = "9007199254740993"
CAPTURE_SECOND = unix_seconds(PROJECT_EPOCH_UTC) + 2_097_152
ARTIFACT_ID = pack_artifact_id(8_192, 1)
ARTIFACT_ID_TEXT = "9007199254740993"


def test_capture_route_parameters_are_openapi_strings() -> None:
    app = _wire_app()
    schema = app.openapi()
    parameters = (("/api/captures/{capture_kind}/{capture_id}", "capture_id"),)

    for path, name in parameters:
        operation = schema["paths"][path]["get"]
        parameter = next(
            item for item in operation["parameters"] if item["name"] == name
        )
        assert parameter["schema"]["type"] == "string"


@pytest.mark.parametrize(
    "path",
    ("/api/captures/get/09007199254740993",),
)
def test_capture_route_parameters_reject_noncanonical_decimal_strings(
    path: str,
) -> None:
    with TestClient(_wire_app()) as client:
        response = client.get(path)

    assert response.status_code == 400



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
    capture_payload = _capture_payload(
        capture,
        "get",
        url,
        "https://example.com/page",
    )
    domain_payload = _domain_capture_item(
        DomainCaptureView(
            source="get",
            capture_id=CAPTURE_ID,
            final_url="https://example.com/page",
            http_status=200,
            capture_second=CAPTURE_SECOND,
        )
    )
    for payload in (capture_payload, domain_payload):
        assert payload["id"] == CAPTURE_ID_TEXT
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


def _wire_app() -> FastAPI:
    app = FastAPI()
    app.include_router(captures_router)
    app.include_router(replay_router)
    app.dependency_overrides[db_session] = lambda: SimpleNamespace()
    return app
