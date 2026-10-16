from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Request
from sqlalchemy.orm import Session

from aichiver.api.deps import app_resources, db_session
from aichiver.api.failures import raise_http_failure
from aichiver.crawl.frontier import operator
from aichiver.crawl.frontier.operator import FrontierItemNotFound

router = APIRouter(prefix="/api/frontier", tags=["frontier"])

@router.get("/summary")
def frontier_summary(
    request: Request,
    refresh: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    """Serve shared display counts beside the live durable sweep round."""

    counts = app_resources(request).display_counts.read(db, refresh=refresh)
    return {"counts": counts.to_payload(), "sweep": operator.frontier_sweep(db)}


@router.get("/page")
def frontier_page(
    db: Session = Depends(db_session),
    after_url_id: int | None = None,
    limit: int = 100,
) -> dict[str, object]:
    if limit < 1 or limit > 1000:
        raise_http_failure(
            400,
            error_kind="validation_error",
            reason="invalid_frontier_page_request",
            next_action="fix_request",
        )
    return operator.frontier_page(db, after_url_id=after_url_id, limit=limit)


@router.post("/{frontier_id}/retry")
def retry_frontier(
    frontier_id: int, request: Request, db: Session = Depends(db_session)
) -> dict[str, object]:
    resources = app_resources(request)
    try:
        result = operator.retry_frontier(db, frontier_id)
    except FrontierItemNotFound as exc:
        _raise_frontier_not_found(exc)
    resources.frontier_runner.enqueue_fast(frontier_id)
    return result


@router.post("/{frontier_id}/suppress")
def suppress_frontier(
    frontier_id: int,
    payload: dict[str, object] | None = Body(default=None),
    db: Session = Depends(db_session),
) -> dict[str, object]:
    body = payload if isinstance(payload, dict) else {}
    try:
        return operator.suppress_frontier(
            db,
            frontier_id,
            reason=str(body.get("reason") or "operator-suppressed"),
        )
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
