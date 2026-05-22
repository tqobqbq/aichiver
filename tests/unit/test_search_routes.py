from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_search import (
    search,
    search_query_fanout_plan,
    search_routing_partition_plan,
    search_segment_merge_plan,
)
from webarchiver.search.indexing import (
    search_inverted_index_capacity_plan,
    search_query_fanout_capacity_plan,
    search_routing_partition_capacity_plan,
    search_segment_merge_capacity_plan,
)
from webarchiver.search.query import SearchFilters


def test_search_route_exists() -> None:
    assert callable(search)
    assert callable(search_query_fanout_plan)
    assert callable(search_routing_partition_plan)
    assert callable(search_segment_merge_plan)


def test_search_calls_service_without_workspace_id() -> None:
    db = MagicMock()
    expected = [{"capture_id": 1}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected) as mock_search:
        result = search("example", db=db)

    assert result == {
        "query": "example",
        "filters": {},
        "topic": None,
        "deduplicate": False,
        "items": expected,
    }
    mock_search.assert_called_once_with(
        db,
        query_text="example",
        filters=SearchFilters(),
        topic=None,
        deduplicate=False,
    )


def test_search_route_forwards_v2_filters_topic_and_deduplicate() -> None:
    db = MagicMock()
    expected = [{"capture_id": 2}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected) as mock_search:
        result = search(
            "solar",
            capture_kind="get",
            url_contains="example.com",
            url_id=42,
            script_version="example@v2",
            language="en-US",
            readability_status="probably_readable",
            max_template_noise_ratio=0.25,
            min_readability_score=100,
            topic="portable-solar",
            deduplicate=True,
            db=db,
        )

    assert result == {
        "query": "solar",
        "filters": {
            "capture_kind": "get",
            "url_contains": "example.com",
            "url_id": 42,
            "script_version": "example@v2",
            "language": "en-US",
            "readability_status": "probably_readable",
            "max_template_noise_ratio": 0.25,
            "min_readability_score": 100,
        },
        "topic": "portable-solar",
        "deduplicate": True,
        "items": expected,
    }
    mock_search.assert_called_once_with(
        db,
        query_text="solar",
        filters=SearchFilters(
            capture_kind="get",
            url_contains="example.com",
            url_id=42,
            script_version="example@v2",
            language="en-US",
            readability_status="probably_readable",
            max_template_noise_ratio=0.25,
            min_readability_score=100,
        ),
        topic="portable-solar",
        deduplicate=True,
    )


def test_search_route_can_include_archive_search_facets() -> None:
    db = MagicMock()
    items = [
        {"capture_id": 1, "capture_kind": "get", "http_status": 200, "matched_fields": ["final_url"], "language": "en-US"},
        {"capture_id": 2, "capture_kind": "post", "http_status": 404, "matched_fields": ["readable_text"], "language": "zh-Hans"},
    ]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=items) as mock_search:
        result = search("example", include_facets=True, db=db)

    assert result == {
        "query": "example",
        "filters": {},
        "topic": None,
        "deduplicate": False,
        "items": items,
        "facets": {
            "capture_kind": [
                {"value": "get", "count": 1},
                {"value": "post", "count": 1},
            ],
            "http_status": [
                {"value": "200", "count": 1},
                {"value": "404", "count": 1},
            ],
            "matched_fields": [
                {"value": "final_url", "count": 1},
                {"value": "readable_text", "count": 1},
            ],
            "search_source": [{"value": "fallback", "count": 2}],
            "language": [
                {"value": "en-US", "count": 1},
                {"value": "zh-Hans", "count": 1},
            ],
            "readability_status": [{"value": "unknown", "count": 2}],
        },
        "facets_metadata": {
            "source": "result_side_bounded_items",
            "item_count": 2,
            "aggregation_scope": "returned_items",
        },
    }
    mock_search.assert_called_once()


def test_search_route_can_include_query_filter_plan() -> None:
    db = MagicMock()
    expected = [{"capture_id": 3}]

    with patch("webarchiver.api.routes_search.service.search_captures", return_value=expected):
        result = search(
            "solar kit",
            capture_kind="get",
            language="en-US",
            readability_status="probably_readable",
            include_plan=True,
            topic="portable-solar",
            db=db,
        )

    assert result["items"] == expected
    assert result["search_plan"] == {
        "profile": "webarchiver-search-query-filter-plan-v1",
        "query": {
            "text": "solar kit",
            "mode": "full_text_terms",
        },
        "filters": {
            "source": "SearchFilters",
            "active": {
                "capture_kind": "get",
                "language": "en-US",
                "readability_status": "probably_readable",
            },
            "filters_affect_rank": False,
        },
        "ranking": {
            "source": "field_weights_plus_topic_bonus",
            "topic": "portable-solar",
        },
    }


def test_search_inverted_index_capacity_plan_sizes_billion_document_index() -> None:
    result = search_inverted_index_capacity_plan(
        expected_document_count=1_000_000_000,
        average_unique_terms_per_document=300,
        expected_unique_term_count=100_000_000,
        average_posting_bytes=12,
        average_term_dictionary_bytes=64,
        average_stored_preview_bytes=2048,
        average_doc_values_bytes=128,
        shard_count=1024,
    )

    assert result == {
        "profile": "lucene-tantivy-inspired-search-inverted-index-plan-v1",
        "source": "search.indexing.search_inverted_index_capacity_plan",
        "index_model": "inverted_index_plus_bounded_stored_fields_doc_values",
        "expected_document_count": 1_000_000_000,
        "expected_unique_term_count": 100_000_000,
        "average_unique_terms_per_document": 300,
        "estimated_posting_count": 300_000_000_000,
        "schema_boundaries": {
            "indexed_text_fields": ["url", "title", "readable_text", "structured_fields", "topic_relevance"],
            "stored_fields": ["capture_kind", "capture_id", "url_id", "title", "snippet_preview", "readability_signal"],
            "doc_values_fields": ["capture_kind", "http_status", "language", "readability_status", "captured_at", "topic_score"],
            "full_payload_source": "capture_artifacts_or_derived_corpus",
        },
        "postings": {
            "average_posting_bytes": 12,
            "estimated_bytes": 3_600_000_000_000,
            "estimated_tebibytes": 3.274,
            "per_shard_posting_count": 292_968_750,
            "per_shard_estimated_bytes": 3_515_625_000,
            "per_shard_estimated_gibibytes": 3.274,
        },
        "term_dictionary": {
            "average_term_dictionary_bytes": 64,
            "estimated_bytes": 6_400_000_000,
            "estimated_gibibytes": 5.96,
            "per_shard_unique_term_count": 97_657,
            "per_shard_estimated_bytes": 6_250_048,
            "per_shard_estimated_mibibytes": 5.961,
        },
        "stored_fields": {
            "average_stored_preview_bytes": 2048,
            "estimated_bytes": 2_048_000_000_000,
            "estimated_tebibytes": 1.863,
            "per_shard_document_count": 976_563,
            "per_shard_estimated_bytes": 2_000_001_024,
            "per_shard_estimated_gibibytes": 1.863,
            "bounded_preview_only": True,
        },
        "doc_values": {
            "average_doc_values_bytes": 128,
            "estimated_bytes": 128_000_000_000,
            "estimated_gibibytes": 119.209,
            "per_shard_estimated_bytes": 125_000_064,
            "per_shard_estimated_mibibytes": 119.209,
        },
        "sharding": {
            "shard_count": 1024,
            "partition_key": "document_id_hash_or_url_id_hash",
            "per_shard_document_count": 976_563,
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_search_backend",
            "not_lucene_index_writer",
            "not_full_bm25_statistics",
            "not_index_side_aggregation",
            "not_raw_artifact_store",
        ],
    }


def test_search_index_capacity_plan_route_returns_diagnostic() -> None:
    client = TestClient(create_app())

    response = client.get(
        "/api/search/index-capacity-plan"
        "?expected_document_count=1000000000"
        "&average_unique_terms_per_document=300"
        "&expected_unique_term_count=100000000"
        "&average_posting_bytes=12"
        "&average_term_dictionary_bytes=64"
        "&average_stored_preview_bytes=2048"
        "&average_doc_values_bytes=128"
        "&shard_count=1024"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["profile"] == "lucene-tantivy-inspired-search-inverted-index-plan-v1"
    assert payload["postings"]["estimated_tebibytes"] == 3.274
    assert payload["stored_fields"]["bounded_preview_only"] is True
    assert payload["limitations"] == [
        "capacity_plan_only",
        "not_runtime_search_backend",
        "not_lucene_index_writer",
        "not_full_bm25_statistics",
        "not_index_side_aggregation",
        "not_raw_artifact_store",
    ]


def test_search_index_capacity_plan_route_rejects_invalid_counts() -> None:
    client = TestClient(create_app())

    response = client.get("/api/search/index-capacity-plan?expected_document_count=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "expected_document_count must be >= 1"}


def test_search_segment_merge_capacity_plan_estimates_segment_fanout_without_runtime_writer() -> None:
    result = search_segment_merge_capacity_plan(
        expected_document_count=1_000_000_000,
        flush_segment_document_count=100_000,
        max_merged_segment_document_count=10_000_000,
        merge_factor=10,
        shard_count=1024,
    )

    assert result == {
        "profile": "lucene-tantivy-inspired-search-segment-merge-plan-v1",
        "source": "search.indexing.search_segment_merge_capacity_plan",
        "segment_model": "immutable_segments_with_background_merges",
        "expected_document_count": 1_000_000_000,
        "flush_policy": {
            "flush_segment_document_count": 100_000,
            "initial_segment_count": 10_000,
            "per_shard_initial_segment_count": 10,
        },
        "merge_policy": {
            "merge_factor": 10,
            "max_merged_segment_document_count": 10_000_000,
            "estimated_merge_levels": 2,
        },
        "target_segments": {
            "target_segment_count": 100,
            "per_shard_target_segment_count": 1,
            "segments_to_merge": 9_900,
            "per_shard_segments_to_merge": 9,
        },
        "sharding": {
            "shard_count": 1024,
            "per_shard_document_count": 976_563,
        },
        "merge_pressure": {
            "segment_fanout_ratio": 100.0,
            "per_shard_segment_fanout_ratio": 10.0,
            "pressure": "moderate",
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_search_backend",
            "not_lucene_index_writer",
            "not_tantivy_index_writer",
            "not_merge_scheduler",
            "not_raw_artifact_store",
        ],
    }


def test_search_segment_merge_plan_route_returns_diagnostic() -> None:
    client = TestClient(create_app())

    response = client.get(
        "/api/search/segment-merge-plan"
        "?expected_document_count=1000000000"
        "&flush_segment_document_count=100000"
        "&max_merged_segment_document_count=10000000"
        "&merge_factor=10"
        "&shard_count=1024"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["profile"] == "lucene-tantivy-inspired-search-segment-merge-plan-v1"
    assert payload["target_segments"]["segments_to_merge"] == 9_900
    assert payload["merge_pressure"]["pressure"] == "moderate"


def test_search_segment_merge_plan_route_rejects_invalid_counts() -> None:
    client = TestClient(create_app())

    response = client.get("/api/search/segment-merge-plan?flush_segment_document_count=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "flush_segment_document_count must be >= 1"}


def test_search_query_fanout_capacity_plan_estimates_top_k_merge_without_runtime_backend() -> None:
    result = search_query_fanout_capacity_plan(
        shard_count=1024,
        searched_shard_count=128,
        requested_top_k=20,
        per_shard_candidate_multiplier=4,
        average_candidate_bytes=96,
        average_query_terms=4,
        average_postings_per_term_per_shard=50_000,
    )

    assert result == {
        "profile": "lucene-tantivy-inspired-search-query-fanout-plan-v1",
        "source": "search.indexing.search_query_fanout_capacity_plan",
        "query_model": "scatter_gather_shard_top_k_merge",
        "sharding": {
            "shard_count": 1024,
            "searched_shard_count": 128,
            "searched_shard_fraction": 0.125,
            "routing_hint": "topic_or_time_partition_can_reduce_fanout",
        },
        "top_k": {
            "requested_top_k": 20,
            "per_shard_candidate_multiplier": 4,
            "per_shard_candidate_count": 80,
            "coordinator_candidate_count": 10_240,
            "average_candidate_bytes": 96,
            "coordinator_heap_bytes": 983_040,
            "coordinator_heap_mibibytes": 0.938,
        },
        "postings_scan": {
            "average_query_terms": 4,
            "average_postings_per_term_per_shard": 50_000,
            "estimated_postings_examined": 25_600_000,
        },
        "execution_boundaries": {
            "ranking": "bm25_plus_field_weights_plus_topic_bonus",
            "filters": "doc_values_or_fast_fields_before_top_k_when_available",
            "payload_fetch": "selected_top_k_only",
            "facets": "bounded_result_side_or_index_side_aggregation_future",
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_search_backend",
            "not_distributed_query_executor",
            "not_full_bm25_statistics",
            "not_index_side_aggregation",
            "not_payload_fetch_plan",
        ],
    }


def test_search_query_fanout_plan_route_returns_diagnostic() -> None:
    client = TestClient(create_app())

    response = client.get(
        "/api/search/query-fanout-plan"
        "?shard_count=1024"
        "&searched_shard_count=128"
        "&requested_top_k=20"
        "&per_shard_candidate_multiplier=4"
        "&average_candidate_bytes=96"
        "&average_query_terms=4"
        "&average_postings_per_term_per_shard=50000"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["profile"] == "lucene-tantivy-inspired-search-query-fanout-plan-v1"
    assert payload["top_k"]["coordinator_candidate_count"] == 10_240
    assert payload["postings_scan"]["estimated_postings_examined"] == 25_600_000
    assert payload["raw_payload_persisted"] is False


def test_search_query_fanout_plan_route_rejects_invalid_counts() -> None:
    client = TestClient(create_app())

    response = client.get("/api/search/query-fanout-plan?searched_shard_count=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "searched_shard_count must be >= 1"}


def test_search_routing_partition_capacity_plan_estimates_filter_pruning_without_executor() -> None:
    result = search_routing_partition_capacity_plan(
        shard_count=1024,
        topic_partition_count=256,
        selected_topic_partition_count=4,
        time_partition_count=365,
        selected_time_partition_count=7,
        language_partition_count=32,
        selected_language_partition_count=1,
        average_shards_per_partition=4,
    )

    assert result == {
        "profile": "vespa-opensearch-inspired-search-routing-partition-plan-v1",
        "source": "search.indexing.search_routing_partition_capacity_plan",
        "routing_model": "metadata_partition_pruning_before_scatter_gather",
        "sharding": {
            "shard_count": 1024,
            "average_shards_per_partition": 4,
            "baseline_searched_shard_count": 1024,
            "estimated_searched_shard_count": 112,
            "estimated_searched_shard_fraction": 0.109375,
            "estimated_shard_reduction_fraction": 0.890625,
        },
        "partition_filters": {
            "topic": {
                "partition_count": 256,
                "selected_partition_count": 4,
                "selected_fraction": 0.015625,
            },
            "time": {
                "partition_count": 365,
                "selected_partition_count": 7,
                "selected_fraction": 0.019178,
            },
            "language": {
                "partition_count": 32,
                "selected_partition_count": 1,
                "selected_fraction": 0.03125,
            },
        },
        "routing_keys": ["topic_partition", "capture_time_bucket", "language"],
        "execution_boundaries": {
            "routing_phase": "metadata_only_partition_pruning",
            "ranking_phase": "scatter_gather_selected_shards_only",
            "payload_fetch": "selected_top_k_only",
        },
        "raw_payload_persisted": False,
        "limitations": [
            "capacity_plan_only",
            "not_runtime_search_backend",
            "not_distributed_query_executor",
            "not_cluster_routing_table",
            "not_index_side_aggregation",
            "not_payload_fetch_plan",
            "raw_urls_not_returned",
        ],
    }


def test_search_routing_partition_plan_route_returns_diagnostic() -> None:
    client = TestClient(create_app())

    response = client.get(
        "/api/search/routing-partition-plan"
        "?shard_count=1024"
        "&topic_partition_count=256"
        "&selected_topic_partition_count=4"
        "&time_partition_count=365"
        "&selected_time_partition_count=7"
        "&language_partition_count=32"
        "&selected_language_partition_count=1"
        "&average_shards_per_partition=4"
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["profile"] == "vespa-opensearch-inspired-search-routing-partition-plan-v1"
    assert payload["sharding"]["estimated_searched_shard_count"] == 112
    assert payload["partition_filters"]["topic"]["selected_fraction"] == 0.015625
    assert payload["raw_payload_persisted"] is False


def test_search_routing_partition_plan_route_rejects_invalid_counts() -> None:
    client = TestClient(create_app())

    response = client.get("/api/search/routing-partition-plan?selected_topic_partition_count=0")

    assert response.status_code == 400
    assert response.json() == {"detail": "selected_topic_partition_count must be >= 1"}
