"""Read-only views over explicitly archived captures."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.failures import raise_http_failure
from aichiver.archive.queries import execution_selection
from aichiver.artifact_locator import artifact_id_wire
from aichiver.capture_identity import (
    capture_finished_at,
    capture_id_wire,
    parse_capture_id_wire,
)
from aichiver.archive.replay.capture_lookup import ReplayGraphError
from aichiver.time import unix_seconds


router = APIRouter(prefix="/api/captures", tags=["captures"])


@router.get("/{capture_kind}/{capture_id}")
def get_capture(
    capture_kind: str,
    capture_id: str,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    if capture_kind not in {"get", "post"}:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="unsupported_capture_kind",
            next_action="fix_request",
        )
    try:
        parsed_capture_id = parse_capture_id_wire(capture_id)
        selection = execution_selection(
            db,
            capture_kind=capture_kind,
            capture_id=parsed_capture_id,
        )
    except ReplayGraphError:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
        )
    except ValueError:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_capture_id",
            next_action="fix_request",
        )
    if selection is None:
        raise_http_failure(
            404,
            error_kind="not_found",
            reason="capture_not_found",
            next_action="fix_request",
        )
    return _capture_payload(
        selection.capture,
        capture_kind,
        selection.url,
        selection.original_url,
    )


def _capture_payload(
    capture: object,
    kind: str,
    url: object,
    original_url: str,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": capture_id_wire(int(capture.id)),
        "kind": kind,
        "url_id": int(capture.url_id),
        "final_url": capture.final_url_override or original_url,
        "http_status": capture.http_status,
        "captured_at": unix_seconds(capture_finished_at(int(capture.id))),
        "content_type_code": capture.content_type_code,
        "error_kind": capture.error_kind,
        "error_message": capture.error_message,
    }
    if kind == "get":
        payload["artifact_id"] = None if capture.artifact_id is None else artifact_id_wire(int(capture.artifact_id))
        return payload
    post = capture
    payload["response_artifact_id"] = (None if post.response_artifact_id is None
                                       else artifact_id_wire(int(post.response_artifact_id)))
    payload["request_artifact_id"] = artifact_id_wire(
        int(post.request_artifact_id)
    )
    payload["request_content_type_code"] = url.request_content_type_code
    return payload


__all__ = ["router"]
