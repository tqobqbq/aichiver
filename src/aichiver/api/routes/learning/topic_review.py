from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.api.pagination import (
    CursorError,
    cursor_datetime,
    cursor_http_error,
    cursor_int,
    decode_cursor,
    encode_cursor,
)
from aichiver.application.learning import active_learning as topic_active_learning
from aichiver.application.learning.review import TopicReviewService
from aichiver.application.platform.failure_payloads import http_failure_detail
from aichiver.db.enums import TopicPageLabel, TopicTermStatus

router = APIRouter(prefix="/api/topic-review", tags=["topic-review"])
topic_review_service = TopicReviewService()


def _required_int(value: object, *, field_name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"{field_name} must be an integer") from exc


@router.get("/queue")
def review_queue(
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        after = _review_cursor(decode_cursor(cursor, "topic-review-queue")) if cursor else None
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    result = topic_review_service.review_queue(db, limit=limit, after=after)
    next_key = result.get("next_cursor")
    return {
        **result,
        "next_cursor": encode_cursor("topic-review-queue", next_key) if isinstance(next_key, dict) else None,
    }


@router.get("/label-studio/tasks")
def label_studio_tasks(limit: int = 25, db: Session = Depends(db_session)) -> dict[str, object]:
    return topic_review_service.export_label_studio_tasks(db, limit=limit)


@router.post("/label-studio/annotations/import")
def import_label_studio_annotation(payload: dict[str, object], db: Session = Depends(db_session)) -> dict[str, object]:
    try:
        return topic_review_service.import_label_studio_annotation(db, task=payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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


@router.get("/labels/{url_id}/history")
def page_label_history(
    url_id: int,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        before = _history_cursor(decode_cursor(cursor, "topic-label-history")) if cursor else None
        result = topic_review_service.page_label_history(db, url_id=url_id, before=before, limit=limit)
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    except LookupError as exc:
        raise HTTPException(
            status_code=404,
            detail=http_failure_detail(
                error_kind="not_found",
                reason="topic_review_url_not_found",
                next_action="fix_request",
                extras={"message": str(exc)},
            ),
        ) from exc
    next_key = result.get("next_cursor")
    return {
        **result,
        "next_cursor": encode_cursor("topic-label-history", next_key) if isinstance(next_key, dict) else None,
    }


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
    try:
        return topic_review_service.mine_content_term_candidates(db, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/term-candidates/{candidate_id}/decision")
def decide_term_candidate(
    candidate_id: int,
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        status = TopicTermStatus(str(payload.get("status") or "").strip().lower())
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
    return topic_review_service.create_training_dataset_snapshot(db, limit=limit)


@router.get("/active-learning-candidates")
def active_learning_candidates(
    limit: int = 100,
    candidate_pool_limit: int = 1000,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return topic_active_learning.select_candidates(
            db,
            limit=limit,
            candidate_pool_limit=candidate_pool_limit,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _review_cursor(key: dict[str, object]) -> tuple[int, int, int, int]:
    return (
        cursor_int(key, "topic_score"),
        cursor_int(key, "uncertainty"),
        cursor_int(key, "priority"),
        cursor_int(
            key,
            "url_id",
            minimum=-(1 << 31),
            maximum=(1 << 31) - 1,
        ),
    )


def _history_cursor(key: dict[str, object]) -> tuple[datetime, int]:
    return cursor_datetime(key, "created_us"), cursor_int(
        key,
        "id",
        minimum=-(1 << 31),
        maximum=(1 << 31) - 1,
    )
