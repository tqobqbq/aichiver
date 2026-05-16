from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import search_service
from webarchiver.search.query import SearchFilters

router = APIRouter(prefix="/api/search", tags=["search"])
service = search_service

_ROUTE_FILTER_FIELDS = ("capture_kind", "url_contains", "url_id", "script_version")


@router.get("")
def search(
    query: str = Query(default="", alias="q"),
    capture_kind: str | None = None,
    url_contains: str | None = None,
    url_id: int | None = None,
    script_version: str | None = None,
    topic: str | None = None,
    deduplicate: bool = False,
    db: Session = Depends(db_session),
) -> dict[str, object]:
    filters = SearchFilters(
        capture_kind=capture_kind,
        url_contains=url_contains,
        url_id=url_id,
        script_version=script_version,
    )
    return {
        "query": query,
        "filters": _route_filter_echo(filters),
        "topic": topic,
        "deduplicate": deduplicate,
        "items": service.search_captures(
            db,
            query_text=query,
            filters=filters,
            topic=topic,
            deduplicate=deduplicate,
        ),
    }


def _route_filter_echo(filters: SearchFilters) -> dict[str, object]:
    return {
        field: value
        for field in _ROUTE_FILTER_FIELDS
        if (value := getattr(filters, field)) is not None
    }
