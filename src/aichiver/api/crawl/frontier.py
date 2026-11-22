from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.api.failures import raise_http_failure
from aichiver.crawl.frontier import operator
from aichiver.crawl.frontier.operator import FrontierItemNotFound
from aichiver.db.list_search import SearchMode

router = APIRouter(prefix="/api/frontier", tags=["frontier"])


class SuppressRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    reason: str = Field(min_length=1, max_length=120)


@router.get("/summary")
def frontier_summary(
    request: Request,
    refresh: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    """Serve shared display counts beside the sweep round, live lanes and discovery decisions."""

    resources = app_resources(request)
    counts = resources.display_counts.read(db, refresh=refresh)
    return {
        "counts": counts.to_payload(), "sweep": operator.frontier_sweep(db),
        "runner": resources.frontier_runner.status(),
        "decisions": resources.learning.frontier_decision_counts(),
    }


@router.get("/page")
def frontier_page(
    db: Session = Depends(db_session),
    before_url_id: int | None = None,
    limit: int = Query(default=100, ge=1, le=1000),
    offset: int = Query(default=0, ge=0, le=2147483647),
    q: str = Query(default="", max_length=4096),
    match: SearchMode = "exact",
) -> dict[str, object]:
    return operator.frontier_page(db, before_url_id=before_url_id, limit=limit, offset=offset, q=q.strip(), match=match)


@router.post("/{frontier_id}/retry")
def retry_frontier(
    frontier_id: int, request: Request, db: Session = Depends(db_session)
) -> dict[str, object]:
    resources = app_resources(request)
    try:
        operator.retry_frontier(db, frontier_id)
    except FrontierItemNotFound as exc:
        _raise_frontier_not_found(exc)
    return {"url_id": frontier_id, "queued": resources.frontier_runner.prioritize(frontier_id)}


@router.post("/{frontier_id}/suppress")
def suppress_frontier(
    frontier_id: int,
    payload: SuppressRequest,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    try:
        return operator.suppress_frontier(db, frontier_id, reason=payload.reason)
    except FrontierItemNotFound as exc:
        _raise_frontier_not_found(exc)


def _raise_frontier_not_found(exc: FrontierItemNotFound) -> None:
    raise_http_failure(
        404,
        error_kind="not_found",
        reason="frontier_item_not_found",
        next_action="fix_request",
        exc=exc,
    )
