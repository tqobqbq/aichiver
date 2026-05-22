from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from webarchiver.api.deps import db_session
from webarchiver.api.runtime import search_service
from webarchiver.search.indexing import (
    search_inverted_index_capacity_plan,
    search_query_fanout_capacity_plan,
    search_routing_partition_capacity_plan,
    search_segment_merge_capacity_plan,
)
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


@router.get("/index-capacity-plan")
def index_capacity_plan(
    expected_document_count: int = 1_000_000_000,
    average_unique_terms_per_document: int = 300,
    expected_unique_term_count: int = 100_000_000,
    average_posting_bytes: int = 12,
    average_term_dictionary_bytes: int = 64,
    average_stored_preview_bytes: int = 2048,
    average_doc_values_bytes: int = 128,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return search_inverted_index_capacity_plan(
            expected_document_count=expected_document_count,
            average_unique_terms_per_document=average_unique_terms_per_document,
            expected_unique_term_count=expected_unique_term_count,
            average_posting_bytes=average_posting_bytes,
            average_term_dictionary_bytes=average_term_dictionary_bytes,
            average_stored_preview_bytes=average_stored_preview_bytes,
            average_doc_values_bytes=average_doc_values_bytes,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/segment-merge-plan")
def search_segment_merge_plan(
    expected_document_count: int = 1_000_000_000,
    flush_segment_document_count: int = 100_000,
    max_merged_segment_document_count: int = 10_000_000,
    merge_factor: int = 10,
    shard_count: int = 1024,
) -> dict[str, object]:
    try:
        return search_segment_merge_capacity_plan(
            expected_document_count=expected_document_count,
            flush_segment_document_count=flush_segment_document_count,
            max_merged_segment_document_count=max_merged_segment_document_count,
            merge_factor=merge_factor,
            shard_count=shard_count,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/query-fanout-plan")
def search_query_fanout_plan(
    shard_count: int = 1024,
    searched_shard_count: int = 1024,
    requested_top_k: int = 20,
    per_shard_candidate_multiplier: int = 4,
    average_candidate_bytes: int = 96,
    average_query_terms: int = 4,
    average_postings_per_term_per_shard: int = 50_000,
) -> dict[str, object]:
    try:
        return search_query_fanout_capacity_plan(
            shard_count=shard_count,
            searched_shard_count=searched_shard_count,
            requested_top_k=requested_top_k,
            per_shard_candidate_multiplier=per_shard_candidate_multiplier,
            average_candidate_bytes=average_candidate_bytes,
            average_query_terms=average_query_terms,
            average_postings_per_term_per_shard=average_postings_per_term_per_shard,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/routing-partition-plan")
def search_routing_partition_plan(
    shard_count: int = 1024,
    topic_partition_count: int = 256,
    selected_topic_partition_count: int = 16,
    time_partition_count: int = 365,
    selected_time_partition_count: int = 30,
    language_partition_count: int = 32,
    selected_language_partition_count: int = 4,
    average_shards_per_partition: int = 4,
) -> dict[str, object]:
    try:
        return search_routing_partition_capacity_plan(
            shard_count=shard_count,
            topic_partition_count=topic_partition_count,
            selected_topic_partition_count=selected_topic_partition_count,
            time_partition_count=time_partition_count,
            selected_time_partition_count=selected_time_partition_count,
            language_partition_count=language_partition_count,
            selected_language_partition_count=selected_language_partition_count,
            average_shards_per_partition=average_shards_per_partition,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
