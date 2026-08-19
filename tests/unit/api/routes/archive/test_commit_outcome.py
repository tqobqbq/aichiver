from __future__ import annotations

from types import SimpleNamespace

from unittest.mock import MagicMock

from fastapi import FastAPI

from fastapi.testclient import TestClient

from sqlalchemy.orm import Session

from aichiver.composition.api_application import build_api_application

from aichiver.api.deps import db_session, global_execution_scope

from aichiver.api.routes.archive.routes import (
    archive_commit_outcome_unknown_response,
    router as archive_router,
    runtime_archive_service,
)

from aichiver.application.archive.service import (
    ArchiveCommitOutcomeUnknown,
    ArchiveService,
)

from aichiver.capture.persistence import (
    CaptureInsertResult,
    CaptureWriteIntent,
    CaptureWriteReceipt,
)

from aichiver.capture_identity import pack_capture_id


def _receipt() -> CaptureWriteReceipt:
    capture_id = pack_capture_id(17, 0, 42)
    return CaptureWriteReceipt(
        CaptureInsertResult(capture_id, 17, 42, 0),
        CaptureWriteIntent(
            capture_kind="get",
            url_id=2,
            response_artifact_id=3,
            content_type_code=4,
            http_status=200,
        ),
        "https://example.com/archive",
    )


def test_archive_route_returns_original_candidate_when_commit_is_indeterminate() -> (
    None
):
    receipt = _receipt()
    service = MagicMock(spec=ArchiveService)
    service.capture_url.side_effect = ArchiveCommitOutcomeUnknown(receipt)
    db = MagicMock(spec=Session)
    execution_scope = SimpleNamespace()
    dependency_exit: list[str] = []

    def session_dependency():
        try:
            yield db
        except BaseException:
            dependency_exit.append("exception")
            raise
        else:
            dependency_exit.append("success")

    app = FastAPI()
    app.add_exception_handler(
        ArchiveCommitOutcomeUnknown,
        archive_commit_outcome_unknown_response,
    )
    app.include_router(archive_router)
    app.dependency_overrides[db_session] = session_dependency
    app.dependency_overrides[global_execution_scope] = lambda: execution_scope
    app.dependency_overrides[runtime_archive_service] = lambda: service

    with TestClient(app) as client:
        response = client.post(
            "/api/archive/captures",
            json={"url": "https://example.com/archive"},
        )

    assert response.status_code == 202
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "status": "commit_indeterminate",
        "capture_kind": "get",
        "capture_id": str(receipt.result.capture_id),
        "url": "https://example.com/archive",
        "next_action": "reconcile original candidate; do not resubmit",
    }
    assert dependency_exit == ["exception"]
    service.capture_url.assert_called_once()
    db.commit.assert_not_called()
    db.rollback.assert_not_called()


def test_archive_route_documents_indeterminate_capture_id_as_string() -> None:
    schema = FastAPI()
    schema.include_router(archive_router)

    response_schema = schema.openapi()["paths"]["/api/archive/captures"]["post"][
        "responses"
    ]["202"]["content"]["application/json"]["schema"]

    assert response_schema["properties"]["capture_id"] == {
        "type": "string",
        "pattern": "^(?:0|[1-9][0-9]*)$",
    }
    assert response_schema["properties"]["status"] == {
        "type": "string",
        "const": "commit_indeterminate",
    }


def test_application_registers_archive_commit_outcome_handler() -> None:
    app = build_api_application()

    assert (
        app.exception_handlers[ArchiveCommitOutcomeUnknown]
        is archive_commit_outcome_unknown_response
    )
