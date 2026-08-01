from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.application.human_labels import HumanLabelError, human_label_service


router = APIRouter(prefix="/api/human-labels", tags=["human-labels"])


@router.get("/specs")
def label_specs() -> dict[str, object]:
    return human_label_service.specs()


@router.get("/queue")
def label_queue(
    kind: str,
    subject_kind: str,
    after_id: int | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return human_label_service.queue(
            db,
            kind=kind,
            subject_kind=subject_kind,
            after_id=after_id,
            limit=limit,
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
        subject_id = payload.get("subject_id")
        if not isinstance(subject_id, int) or isinstance(subject_id, bool):
            raise HumanLabelError("subject_id must be an integer")
        return human_label_service.append(
            db,
            kind=str(payload.get("kind") or ""),
            subject_kind=str(payload.get("subject_kind") or ""),
            subject_id=subject_id,
            label=str(payload.get("label") or ""),
            note=str(payload.get("note") or "") or None,
            reviewer=str(payload.get("reviewer") or "operator"),
            evidence=evidence,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HumanLabelError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/history")
def label_history(
    kind: str,
    subject_kind: str,
    subject_id: int,
    before_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return human_label_service.history(
            db,
            kind=kind,
            subject_kind=subject_kind,
            subject_id=subject_id,
            before_id=before_id,
            limit=limit,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except HumanLabelError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
