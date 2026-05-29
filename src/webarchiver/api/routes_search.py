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
    "script_version",
    "language",
    "readability_status",
    "max_template_noise_ratio",
    "min_readability_score",
)


@router.get("")
def search(
    query: str = Query(default="", alias="q"),
    capture_kind: str | None = None,
    url_contains: str | None = None,
    url_id: int | None = None,
    script_version: str | None = None,
    language: str | None = None,
    readability_status: str | None = None,
    max_template_noise_ratio: float | None = None,
    min_readability_score: float | None = None,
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
        script_version=script_version,
        language=language,
        readability_status=readability_status,
        max_template_noise_ratio=max_template_noise_ratio,
        min_readability_score=min_readability_score,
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
            "mode": "full_text_terms",
        },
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
