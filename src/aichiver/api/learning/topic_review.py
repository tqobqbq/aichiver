from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.api.pagination import cursor_int, decode_cursor, encode_cursor
from aichiver.crawl.learning.keyword_matcher import TopicKeywordMatcherRuntime
from aichiver.crawl.learning.providers import PageLabelChoice, ProviderDecisionError
from aichiver.crawl.learning.review import ManualBatchRunning, PageEvidenceUnavailable
from aichiver.crawl.learning.status import learning_status_snapshot
from aichiver.api.failures import http_failure_detail
from aichiver.capture_identity import parse_capture_id_wire
from aichiver.db.enums import PageDiscoveryLabel
from aichiver.integer_limits import SIGNED_INT32_MAX, SIGNED_INT32_MIN
from aichiver.keyword_matcher import KeywordMatcherSnapshot

router = APIRouter(prefix="/api/topic-review", tags=["topic-review"])


class _ReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class HumanLabelRequest(_ReviewRequest):
    url_id: int = Field(ge=SIGNED_INT32_MIN, le=SIGNED_INT32_MAX)
    observed_capture_id: Annotated[int, BeforeValidator(parse_capture_id_wire)]
    label: PageLabelChoice = Field(strict=False)
    discovery: PageDiscoveryLabel = Field(default=PageDiscoveryLabel.UNKNOWN, strict=False)


class PageLabelBatchRequest(_ReviewRequest):
    limit: int = Field(default=25, ge=1, le=100)
    cursor: str | None = None


class TermDecisionRequest(_ReviewRequest):
    term: str = Field(min_length=1, max_length=255)
    decision: Literal["pin", "veto", "clear"]


def _vocabulary(matcher: TopicKeywordMatcherRuntime | None) -> KeywordMatcherSnapshot | None:
    return None if matcher is None else matcher.snapshot()


def _require_matcher(matcher: TopicKeywordMatcherRuntime | None) -> TopicKeywordMatcherRuntime:
    if matcher is None:
        raise HTTPException(status_code=503, detail="topic keyword vocabulary is unavailable")
    return matcher


@router.get("/queue")
def review_queue(
    request: Request,
    cursor: str | None = None,
    limit: int = Query(default=25, ge=1, le=100),
    predictions: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    resources = app_resources(request)
    after = _review_cursor(decode_cursor(cursor, "topic-review-queue")) if cursor else None
    scoring = {
        "predictor": resources.learning,
        "vocabulary": _vocabulary(resources.keyword_matcher),
    } if predictions else {}
    result = resources.topic_review.review_queue(db, limit=limit, after=after, **scoring)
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
) -> dict[str, object] | None:
    resources = app_resources(request)
    try:
        return resources.topic_review.record_human_label(
            db,
            url_id=payload.url_id,
            capture_id=payload.observed_capture_id,
            label=payload.label,
            discovery=payload.discovery,
            vocabulary=_vocabulary(resources.keyword_matcher),
        )
    except PageEvidenceUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/llm-labels/batch")
def label_pages_with_llm(
    request: Request,
    payload: PageLabelBatchRequest | None = None,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    resources = app_resources(request)
    provider = resources.topic_page_label_provider
    if provider is None:
        raise HTTPException(status_code=503, detail="page label provider is not configured")
    payload = payload or PageLabelBatchRequest()
    after = _review_cursor(decode_cursor(payload.cursor, "topic-review-queue")) if payload.cursor else None
    try:
        result = resources.topic_review.label_pages_with_provider(
            db,
            provider=provider,
            vocabulary=_vocabulary(resources.keyword_matcher),
            limit=payload.limit,
            after=after,
        )
    except ManualBatchRunning as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProviderDecisionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    next_key = result["next_cursor"]
    return {
        **result,
        "next_cursor": encode_cursor("topic-review-queue", next_key) if next_key is not None else None,
    }


@router.get("/llm-labels/usage")
def label_usage(
    request: Request,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=1000),
) -> dict:
    provider = app_resources(request).topic_page_label_provider
    if provider is None:
        return {"items": [], "next_offset": offset}
    try:
        return provider.usage_events(offset=offset, limit=limit)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(status_code=400, detail="invalid usage log offset") from exc


@router.get("/labels/{url_id}")
def current_page_label(
    url_id: int,
    request: Request,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    resources = app_resources(request)
    try:
        return resources.topic_review.current_page_label(
            db, url_id=url_id, vocabulary=_vocabulary(resources.keyword_matcher),
            predictor=resources.learning,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=http_failure_detail(
            error_kind="not_found", reason="topic_review_url_not_found", next_action="fix_request",
            extras={"message": str(exc)},
        )) from exc


@router.get("/term-candidates")
def term_candidates(
    request: Request,
    limit: int = Query(default=50, ge=1, le=1000),
) -> dict[str, object]:
    matcher = _require_matcher(app_resources(request).keyword_matcher)
    return matcher.candidates(limit=limit)


@router.get("/status")
def durable_learning_status(
    request: Request,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    resources = app_resources(request)
    return learning_status_snapshot(db, learning=resources.learning)


@router.post("/term-candidates/decision")
def decide_term_candidate(
    request: Request,
    payload: TermDecisionRequest,
) -> dict[str, object]:
    matcher = _require_matcher(app_resources(request).keyword_matcher)
    try:
        return matcher.review(payload.term, payload.decision)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _review_cursor(key: dict[str, object]) -> tuple[int, int]:
    return (
        cursor_int(key, "score"),
        cursor_int(key, "url_id", minimum=SIGNED_INT32_MIN, maximum=SIGNED_INT32_MAX),
    )
