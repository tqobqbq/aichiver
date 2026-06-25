from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import search_service
from webarchiver.search.query import SearchFilters

router = APIRouter(prefix="/api/search", tags=["search"])
service = search_service

_ROUTE_FILTER_FIELDS = (
    "capture_kind",
    "url_contains",
    "url_id",
)


@router.get("")
def search(
    query: str = Query(default="", alias="q"),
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
    items = service.search_captures(
        db,
        query_text=query,
        filters=filters,
        topic=topic,
        deduplicate=deduplicate,
    )
    result: dict[str, object] = {
        "query": query,
        "search_mode": "metadata_only",
        "filters": _route_filter_echo(filters),
        "topic": topic,
        "deduplicate": deduplicate,
        "items": items,
    }
    if include_facets:
        result["facets"] = service.summarize_search_facets(items)
        result["facets_metadata"] = {
            "source": "result_side_bounded_items",
            "item_count": len(items),
            "aggregation_scope": "returned_items",
        }
    if include_plan:
        result["search_plan"] = _route_search_plan(query=query, filters=filters, topic=topic)
    return result


def _route_filter_echo(filters: SearchFilters) -> dict[str, object]:
    return {
        field: value
        for field in _ROUTE_FILTER_FIELDS
        if (value := getattr(filters, field)) is not None
    }


def _route_search_plan(*, query: str, filters: SearchFilters, topic: str | None) -> dict[str, object]:
    return {
        "profile": "webarchiver-search-query-filter-plan-v1",
        "query": {
            "text": query,
            "mode": "metadata_terms",
            "searched_fields": ["url", "final_url", "http_status", "status", "error_kind", "capture_kind"],
        },
        "limitations": ["content_body_search_disabled", "no_persisted_search_document_index"],
        "filters": {
            "source": "SearchFilters",
            "active": _route_filter_echo(filters),
            "filters_affect_rank": False,
        },
        "ranking": {
            "source": "field_weights_plus_topic_bonus",
            "topic": topic,
        },
    }
