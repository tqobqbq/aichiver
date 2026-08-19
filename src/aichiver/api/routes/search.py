from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from aichiver.api.deps import db_session
from aichiver.replay.capture_lookup import ReplayGraphError
from aichiver.search import service
from aichiver.search.query import SearchFilters

router = APIRouter(prefix="/api/search", tags=["search"])


@router.get("")
def search(
    query: str = Query(..., min_length=1, max_length=1_000),
    *,
    capture_kind: str | None = None,
    url_contains: str | None = None,
    url_id: int | None = None,
    topic: str | None = None,
    deduplicate: bool = False,
    include_facets: bool = False,
    include_plan: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    filters = SearchFilters(
        capture_kind=capture_kind,
        url_contains=url_contains,
        url_id=url_id,
    )
    try:
        items = service.search_captures(
            db,
            query_text=query,
            filters=filters,
            topic=topic,
            deduplicate=deduplicate,
        )
    except ReplayGraphError as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "reason": "capture_graph_invalid",
                "message": str(exc),
            },
        ) from exc

    filter_payload = {
        name: value
        for name, value in (
            ("capture_kind", capture_kind),
            ("url_contains", url_contains),
            ("url_id", url_id),
        )
        if value is not None
    }
    payload: dict[str, object] = {
        "query": query,
        "search_mode": "metadata_only",
        "filters": filter_payload,
        "topic": topic,
        "deduplicate": deduplicate,
        "items": items,
    }
    if include_facets:
        payload["facets"] = service.summarize_search_facets(items)
        payload["facets_metadata"] = {
            "source": "result_side_bounded_items",
            "item_count": len(items),
            "aggregation_scope": "returned_items",
        }
    if include_plan:
        payload["search_plan"] = {
            "query": {"mode": "metadata_terms"},
            "limitations": ["content_body_search_disabled"],
        }
    return payload


__all__ = ["router", "search"]
