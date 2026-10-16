from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, Request
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.api.pagination import (
    CursorError,
    cursor_datetime,
    cursor_http_error,
    cursor_int,
    decode_cursor,
    encode_cursor,
)
from aichiver.crawl.learning.providers import (
    PageLabelChoice,
    ProviderDecisionError,
    human_page_label_decision,
)
from aichiver.crawl.learning.review import (
    PageEvidenceUnavailable,
)
from aichiver.crawl.learning.status import DurableLearningStatusService
from aichiver.api.failures import http_failure_detail
from aichiver.capture_identity import parse_capture_id_wire
from aichiver.config import get_settings
from aichiver.integer_limits import (
    SIGNED_INT32_MAX,
    SIGNED_INT32_MIN,
    SIGNED_INT64_MAX,
    SIGNED_INT64_MIN,
)
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.model.checkpoint import FamilyCheckpointStore

router = APIRouter(prefix="/api/topic-review", tags=["topic-review"])
durable_learning_status_service = DurableLearningStatusService()


class _ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class HumanLabelRequest(_ReviewRequest):
    url_id: int = Field(ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)
    observed_capture_id: Annotated[int, BeforeValidator(parse_capture_id_wire)] | None
    label: PageLabelChoice = Field(strict=False)

    @model_validator(mode="after")
    def require_capture(self) -> HumanLabelRequest:
        if self.label is not PageLabelChoice.ABSTAIN and self.observed_capture_id is None:
            raise ValueError("a persisted label requires observed_capture_id")
        return self


class PageLabelBatchRequest(_ReviewRequest):
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = None


class TermDecisionRequest(_ReviewRequest):
    decision: Literal["approve", "reject"]


def _vocabulary(request: Request) -> KeywordMatcherSnapshot | None:
    matcher = request.app.state.resources.keyword_matcher
    return None if matcher is None else matcher.snapshot()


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
    result = app_resources(request).topic_review.review_queue(
        db,
        vocabulary=_vocabulary(request),
        limit=limit,
        after=after,
        predictor=request.app.state.resources.learning,
    )
    next_key = result["next_cursor"]
    return {
        **result,
        "next_cursor": encode_cursor("topic-review-queue", next_key) if next_key is not None else None,
    }


@router.post("/labels")
def record_label(
    request: Request,
    payload: HumanLabelRequest,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        url_id = payload.url_id
        choice = payload.label
        if choice is PageLabelChoice.ABSTAIN:
            return {
                "persisted": False,
                "id": None,
                "url_id": url_id,
                "label": choice.value,
                "source": "human",
            }
        features = app_resources(request).topic_review.page_features(
            db, url_id=url_id, vocabulary=_vocabulary(request),
        )
        decision = human_page_label_decision(choice, features)
        row = app_resources(request).topic_review.record_page_label(
            db,
            url_id=url_id,
            decision=decision,
            features=features,
            expected_capture_id=payload.observed_capture_id,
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
    payload: PageLabelBatchRequest | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    provider = request.app.state.resources.topic_page_label_provider
    if provider is None:
        raise HTTPException(
            status_code=503,
            detail="page label provider is not configured",
        )
    payload = payload or PageLabelBatchRequest()
    try:
        cursor = payload.cursor
        after = (
            _review_cursor(decode_cursor(cursor, "topic-review-queue"))
            if cursor
            else None
        )
        result = app_resources(request).topic_review.label_pages_with_provider(
            db,
            provider=provider,
            vocabulary=_vocabulary(request),
            limit=payload.limit,
            after=after,
        )
        next_key = result["next_cursor"]
        return {
            **result,
            "next_cursor": (
                encode_cursor("topic-review-queue", next_key)
                if next_key is not None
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
        result = app_resources(request).topic_review.page_label_history(
            db,
            url_id=url_id,
            before=before,
            limit=limit,
        )
        review_item = (
            app_resources(request).topic_review.review_item(
                db,
                url_id=url_id,
                vocabulary=_vocabulary(request),
                predictor=request.app.state.resources.learning,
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
    next_key = result["next_cursor"]
    return {
        **result,
        "review_item": review_item,
        "next_cursor": encode_cursor("topic-label-history", next_key) if next_key is not None else None,
    }


@router.get("/term-candidates")
def term_candidates(
    request: Request,
    limit: int = Query(default=50, ge=1, le=1000),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return {
        "items": app_resources(request).topic_review.list_term_candidates(
            db, vocabulary=_vocabulary(request), limit=limit,
        )
    }


@router.get("/status")
def durable_learning_status(
    request: Request,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    return durable_learning_status_service.snapshot(
        db,
        checkpoints=FamilyCheckpointStore(
            Path(get_settings().learning_checkpoint_dir)
        ),
        learning=request.app.state.resources.learning,
    )


@router.post("/term-candidates/{candidate_id}/decision")
def decide_term_candidate(
    request: Request,
    candidate_id: Annotated[int, PathParam(ge=SIGNED_INT64_MIN, le=SIGNED_INT64_MAX)],
    payload: TermDecisionRequest,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    matcher = request.app.state.resources.keyword_matcher
    if matcher is None:
        raise HTTPException(
            status_code=503,
            detail="topic keyword vocabulary is unavailable",
        )
    try:
        row = app_resources(request).topic_review.record_term_candidate_decision(
            db,
            candidate_id=candidate_id,
            approved=payload.decision == "approve",
            matcher=matcher,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if row is None:
        raise HTTPException(status_code=404, detail="term candidate not found")
    return {"id": str(row.id), "term": row.term, "status": row.status.value}


def _review_cursor(key: dict[str, object]) -> tuple[int, int, int, int]:
    return (
        cursor_int(key, "topic_score"),
        cursor_int(key, "uncertainty"),
        cursor_int(key, "priority"),
        cursor_int(
            key,
            "url_id",
            minimum=SIGNED_INT32_MIN,
            maximum=SIGNED_INT32_MAX,
        ),
    )


def _history_cursor(key: dict[str, object]) -> tuple[datetime, int]:
    return cursor_datetime(key, "created_us"), cursor_int(
        key,
        "id",
        minimum=SIGNED_INT32_MIN,
        maximum=SIGNED_INT32_MAX,
    )
