from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.failures import raise_http_failure
from aichiver.application.review.human_labels import (
    HumanLabelError,
    human_label_service,
)
from aichiver.capture_identity import parse_capture_id_wire
from aichiver.replay.capture_lookup import ReplayGraphError


router = APIRouter(prefix="/api/human-labels", tags=["human-labels"])


@router.get("/specs")
def label_specs() -> dict[str, object]:
    return human_label_service.specs()


@router.get("/queue")
def label_queue(
    kind: str,
    subject_kind: str,
    after_id: str | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return human_label_service.queue(
            db,
            kind=kind,
            subject_kind=subject_kind,
            after_id=(
                _subject_id_from_query(subject_kind, after_id)
                if after_id is not None
                else None
            ),
            limit=limit,
        )
    except ReplayGraphError as exc:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
            exc=exc,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HumanLabelError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("")
def append_label(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    evidence = payload.get("evidence")
    if evidence is not None and not isinstance(evidence, dict):
        raise HTTPException(status_code=400, detail="evidence must be an object")
    try:
        subject_kind = str(payload.get("subject_kind") or "")
        subject_id = _subject_id_from_json(subject_kind, payload.get("subject_id"))
        return human_label_service.append(
            db,
            kind=str(payload.get("kind") or ""),
            subject_kind=subject_kind,
            subject_id=subject_id,
            label=str(payload.get("label") or ""),
            note=str(payload.get("note") or "") or None,
            reviewer=str(payload.get("reviewer") or "operator"),
            evidence=evidence,
        )
    except ReplayGraphError as exc:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
            exc=exc,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HumanLabelError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _subject_id_from_json(subject_kind: str, value: object) -> int:
    if subject_kind in {"get_capture", "post_capture"}:
        try:
            return parse_capture_id_wire(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise HumanLabelError(
                "Capture subject_id must be a canonical non-negative decimal string"
            ) from exc
    if isinstance(value, bool) or not isinstance(value, int):
        raise HumanLabelError("subject_id must be an integer")
    return value


def _subject_id_from_query(subject_kind: str, value: str) -> int:
    if subject_kind in {"get_capture", "post_capture"}:
        try:
            return parse_capture_id_wire(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise HumanLabelError(
                "Capture subject_id must be a canonical non-negative decimal string"
            ) from exc
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise HumanLabelError("subject_id must be a canonical integer") from exc
    if str(parsed) != value:
        raise HumanLabelError("subject_id must be a canonical integer")
    return parsed


@router.get("/history")
def label_history(
    kind: str,
    subject_kind: str,
    subject_id: str,
    before_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return human_label_service.history(
            db,
            kind=kind,
            subject_kind=subject_kind,
            subject_id=_subject_id_from_query(subject_kind, subject_id),
            before_id=before_id,
            limit=limit,
        )
    except ReplayGraphError as exc:
        raise_http_failure(
            503,
            error_kind="storage_error",
            reason="capture_graph_invalid",
            next_action="inspect_logs",
            exc=exc,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HumanLabelError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
