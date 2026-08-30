from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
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
from aichiver.application.learning.label_authority import PageLabelSource
from aichiver.application.learning.providers import (
    PAGE_LABEL_PROMPT_VERSION,
    TERM_DECISION_PROMPT_VERSION,
    PageLabelRequest,
    ProviderDecisionError,
    ProviderProvenance,
    page_label_decision_from_payload,
    term_decision_from_payload,
    validate_page_label_decision,
)
from aichiver.application.learning.review import (
    PageEvidenceUnavailable,
    TopicReviewService,
)
from aichiver.application.learning.status import DurableLearningStatusService
from aichiver.application.platform.failure_payloads import http_failure_detail
from aichiver.capture_identity import parse_capture_id_wire

router = APIRouter(prefix="/api/topic-review", tags=["topic-review"])
topic_review_service = TopicReviewService()
durable_learning_status_service = DurableLearningStatusService()


def _required_int(value: object, *, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise HTTPException(
            status_code=400,
            detail=f"{field_name} must be an integer",
        )
    return value


@router.get("/queue")
def review_queue(
    request: Request,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        after = _review_cursor(decode_cursor(cursor, "topic-review-queue")) if cursor else None
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    result = topic_review_service.review_queue(
        db,
        limit=limit,
        after=after,
        predictor=getattr(
            request.app.state,
            "topic_page_model_predictor",
            None,
        ),
    )
    next_key = result.get("next_cursor")
    return {
        **result,
        "next_cursor": encode_cursor("topic-review-queue", next_key) if isinstance(next_key, dict) else None,
    }


@router.post("/labels")
def record_label(
    payload: dict[str, object],
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        body = _exact_payload(
            payload,
            fields={
                "url_id",
                "observed_capture_id",
                "label",
                "confidence",
                "reason_codes",
                "evidence",
            },
        )
        url_id = _required_int(body["url_id"], field_name="url_id")
        decision = page_label_decision_from_payload(
            {
                key: body[key]
                for key in body
                if key not in {"url_id", "observed_capture_id"}
            },
            provenance=ProviderProvenance(
                source=PageLabelSource.HUMAN,
                provider="operator-ui",
                model=None,
                prompt_version=PAGE_LABEL_PROMPT_VERSION,
            ),
        )
        if not decision.should_persist:
            return {
                "persisted": False,
                "id": None,
                "url_id": url_id,
                "label": decision.label.value,
                "source": decision.provenance.source.value,
            }
        expected_capture_id = parse_capture_id_wire(
            body["observed_capture_id"]
        )
        features = topic_review_service.page_features(db, url_id=url_id)
        label_request = PageLabelRequest(
            url_id=url_id,
            features=features,
            evidence_complete=True,
        )
        validate_page_label_decision(label_request, decision)
        row = topic_review_service.record_page_label(
            db,
            url_id=url_id,
            decision=decision,
            features=features,
            expected_capture_id=expected_capture_id,
        )
    except PageEvidenceUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ProviderDecisionError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "persisted": row is not None,
        "id": None if row is None else int(row.id),
        "url_id": url_id,
        "label": decision.label.value,
        "source": decision.provenance.source.value,
    }


@router.post("/llm-labels/batch")
def label_pages_with_llm(
    request: Request,
    payload: dict[str, object] | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    provider = getattr(request.app.state, "topic_page_label_provider", None)
    if provider is None:
        raise HTTPException(
            status_code=503,
            detail="page label provider is not configured",
        )
    body = _exact_payload(
        payload or {"limit": 25},
        fields={"limit"},
        optional_fields={"cursor"},
    )
    limit = _required_int(body["limit"], field_name="limit")
    try:
        cursor = body.get("cursor")
        if cursor is not None and not isinstance(cursor, str):
            raise HTTPException(status_code=400, detail="cursor must be text")
        after = (
            _review_cursor(decode_cursor(cursor, "topic-review-queue"))
            if cursor
            else None
        )
        result = topic_review_service.label_pages_with_provider(
            db,
            provider=provider,
            limit=limit,
            after=after,
        )
        next_key = result.get("next_cursor")
        return {
            **result,
            "next_cursor": (
                encode_cursor("topic-review-queue", next_key)
                if isinstance(next_key, dict)
                else None
            ),
        }
    except CursorError as exc:
        raise cursor_http_error(exc) from exc
    except ProviderDecisionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except PageEvidenceUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/labels/{url_id}/history")
def page_label_history(
    url_id: int,
    request: Request,
    cursor: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        before = _history_cursor(decode_cursor(cursor, "topic-label-history")) if cursor else None
        result = topic_review_service.page_label_history(
            db,
            url_id=url_id,
            before=before,
            limit=limit,
        )
        review_item = (
            topic_review_service.review_item(
                db,
                url_id=url_id,
                predictor=getattr(
                    request.app.state,
                    "topic_page_model_predictor",
                    None,
                ),
            )
            if before is None
            else None
        )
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
        "review_item": review_item,
        "next_cursor": encode_cursor("topic-label-history", next_key) if isinstance(next_key, dict) else None,
    }


@router.get("/term-candidates")
def term_candidates(limit: int = 50, db: Session = Depends(db_session)) -> dict[str, object]:
    return {"items": topic_review_service.list_term_candidates(db, limit=limit)}


@router.get("/status")
def durable_learning_status(
    request: Request,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    checkpoints = getattr(
        request.app.state,
        "learning_checkpoint_reader",
        None,
    )
    if checkpoints is None:
        raise HTTPException(
            status_code=503,
            detail="durable learning checkpoint reader is not configured",
        )
    return durable_learning_status_service.snapshot(
        db,
        checkpoints=checkpoints,
    )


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
        body = _exact_payload(
            payload,
            fields={"decision", "confidence", "reason_codes", "evidence"},
        )
        decision_request = topic_review_service.term_decision_request(
            db,
            candidate_id=candidate_id,
        )
        if decision_request is None:
            raise HTTPException(status_code=404, detail="term candidate not found")
        decision = term_decision_from_payload(
            body,
            provenance=ProviderProvenance(
                source=PageLabelSource.HUMAN,
                provider="operator-ui",
                model=None,
                prompt_version=TERM_DECISION_PROMPT_VERSION,
            ),
            request=decision_request,
        )
    except (ProviderDecisionError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        row = topic_review_service.record_term_candidate_decision(
            db,
            candidate_id=candidate_id,
            decision=decision,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="term candidate not found")
    row_status = row.status.value if hasattr(row.status, "value") else str(row.status)
    return {
        "id": row.id,
        "term": row.term,
        "decision": decision.decision.value,
        "status": row_status,
        "persisted": decision.should_persist,
        "source": decision.provenance.source.value,
    }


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


def _exact_payload(
    payload: object,
    *,
    fields: set[str],
    optional_fields: set[str] | None = None,
) -> dict[str, object]:
    if not isinstance(payload, dict) or any(type(key) is not str for key in payload):
        raise HTTPException(status_code=400, detail="payload must be an object")
    missing = sorted(fields - set(payload))
    unknown = sorted(set(payload) - fields - (optional_fields or set()))
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"payload is missing fields: {', '.join(missing)}",
        )
    if unknown:
        raise HTTPException(
            status_code=400,
            detail=f"payload has unknown fields: {', '.join(unknown)}",
        )
    return payload
