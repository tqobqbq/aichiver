from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import topic_review_service
from webarchiver.db.enums import TopicPageLabel, TopicTermApprovalStatus

router = APIRouter(prefix="/api/topic-review", tags=["topic-review"])


def _required_int(value: object, *, field_name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"{field_name} must be an integer") from exc


@router.get("/queue")
def review_queue(limit: int = 25, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_review_service.review_queue(db, limit=limit)}


@router.post("/labels")
def record_label(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        label = TopicPageLabel(str(payload.get("label") or "").strip().lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid label") from exc
    row = topic_review_service.record_page_label(
        db,
        url_id=_required_int(payload.get("url_id"), field_name="url_id"),
        label=label,
        reviewer=str(payload.get("reviewer")).strip() or None if payload.get("reviewer") is not None else None,
        evidence=payload.get("evidence") if isinstance(payload.get("evidence"), dict) else None,
    )
    return {"id": row.id, "url_id": row.url_id, "label": row.label.value}


@router.get("/term-candidates")
def term_candidates(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_review_service.list_term_candidates(db, limit=limit)}


@router.post("/term-candidates/mine")
def mine_term_candidates(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    limit = _required_int(body.get("limit", 50), field_name="limit")
    return {"items": topic_review_service.mine_term_candidates(db, limit=limit)}


@router.post("/term-candidates/{candidate_id}/decision")
def decide_term_candidate(
    candidate_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        status = TopicTermApprovalStatus(str(payload.get("status") or "").strip().lower())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid status") from exc
    row = topic_review_service.record_term_candidate_decision(
        db,
        candidate_id=candidate_id,
        status=status,
        reviewer=str(payload.get("reviewer")).strip() or None if payload.get("reviewer") is not None else None,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="term candidate not found")
    row_status = row.status.value if hasattr(row.status, "value") else str(row.status)
    return {"id": row.id, "term": row.term, "status": row_status}


@router.post("/training-examples/export")
def export_training_examples(payload: dict[str, object] | None = None, db: Session = Depends(db_session)) -> dict[str, object]:
    body = payload or {}
    limit = _required_int(body.get("limit", 100), field_name="limit")
    return {"items": topic_review_service.export_training_examples(db, limit=limit)}


@router.post("/training-examples/snapshot")
def snapshot_training_examples(
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload or {}
    limit = _required_int(body.get("limit", 100), field_name="limit")
    raw_scorer_version = body.get("scorer_version")
    scorer_version = str(raw_scorer_version).strip() if raw_scorer_version is not None else None
    return topic_review_service.create_training_dataset_snapshot(
        db,
        limit=limit,
        scorer_version=scorer_version,
    )
