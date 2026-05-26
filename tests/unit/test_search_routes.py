from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from webarchiver.api.app import create_app
from webarchiver.api.routes_search import (
    search,
    search_coverage_repair_enqueue_sweep,
    search_query_fanout_plan,
    search_routing_partition_plan,
    search_segment_merge_plan,
    search_worker_lease_acquire,
    search_worker_lease_expire_stale,
    search_worker_lease_liveness_profile,
    search_worker_lease_release,
    search_worker_lease_renew,
    search_worker_fleet_target_claim_next,
    search_worker_fleet_target_complete,
    search_worker_fleet_target_profile,
    search_worker_fleet_target_record,
    search_worker_fleet_target_reclaim,
    search_work_item_claim_next,
    search_work_item_heartbeat,
    search_work_item_liveness_alert_profile,
    search_work_item_liveness_profile,
    search_work_item_prometheus_alert_rules,
    search_work_item_prometheus_metrics,
    search_work_item_process_claimed,
    search_work_item_reclaim,
    search_work_item_renew,
    search_work_item_alert_notification_queue_profile,
    search_work_item_worker_fleet_recommendation_profile,
    search_work_item_worker_fleet_recommendation_record,
    search_work_item_runbook_profile,
    search_work_item_slo_profile,
    search_work_item_worker_fleet_profile,
    search_work_queue_alert_profile,
    search_work_queue_lag_profile,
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
    assert callable(search_coverage_repair_enqueue_sweep)
    assert callable(search_query_fanout_plan)
    assert callable(search_routing_partition_plan)
    assert callable(search_segment_merge_plan)
    assert callable(search_worker_lease_acquire)
    assert callable(search_worker_lease_expire_stale)
    assert callable(search_worker_lease_liveness_profile)
    assert callable(search_worker_lease_release)
    assert callable(search_worker_lease_renew)
    assert callable(search_worker_fleet_target_claim_next)
    assert callable(search_worker_fleet_target_complete)
    assert callable(search_worker_fleet_target_profile)
    assert callable(search_worker_fleet_target_record)
    assert callable(search_worker_fleet_target_reclaim)
    assert callable(search_work_item_claim_next)
    assert callable(search_work_item_heartbeat)
    assert callable(search_work_item_liveness_alert_profile)
    assert callable(search_work_item_liveness_profile)
    assert callable(search_work_item_prometheus_alert_rules)
    assert callable(search_work_item_prometheus_metrics)
    assert callable(search_work_item_process_claimed)
    assert callable(search_work_item_reclaim)
    assert callable(search_work_item_renew)
    assert callable(search_work_item_alert_notification_queue_profile)
    assert callable(search_work_item_worker_fleet_recommendation_profile)
    assert callable(search_work_item_worker_fleet_recommendation_record)
    assert callable(search_work_item_runbook_profile)
    assert callable(search_work_item_slo_profile)
    assert callable(search_work_item_worker_fleet_profile)
    assert callable(search_work_queue_alert_profile)
    assert callable(search_work_queue_lag_profile)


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


def test_search_work_queue_lag_profile_route_delegates_limit() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-queue-lag-profile-v1"}

    with patch("webarchiver.api.routes_search.search_index_work_queue_lag_profile", return_value=payload) as profile:
        result = search_work_queue_lag_profile(limit=25, db=db)

    assert result == payload
    profile.assert_called_once_with(db, limit=25)


def test_search_work_queue_lag_profile_route_rejects_invalid_limit() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_search.search_index_work_queue_lag_profile",
        side_effect=ValueError("limit must be between 1 and 1000"),
    ):
        try:
            search_work_queue_lag_profile(limit=0, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert "limit must be between 1 and 1000" in str(getattr(exc, "detail"))
        else:
            raise AssertionError("expected HTTPException")


def test_search_work_queue_alert_profile_route_delegates_thresholds() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-queue-alert-profile-v1"}

    with patch("webarchiver.api.routes_search.search_index_work_queue_alert_profile", return_value=payload) as profile:
        result = search_work_queue_alert_profile(
            limit=25,
            pending_due_warning_threshold=2,
            pending_due_critical_threshold=10,
            oldest_due_age_warning_seconds=60,
            oldest_due_age_critical_seconds=600,
            retry_pending_warning_threshold=3,
            retry_pending_critical_threshold=30,
            claimed_expired_warning_threshold=1,
            claimed_expired_critical_threshold=5,
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(
        db,
        limit=25,
        pending_due_warning_threshold=2,
        pending_due_critical_threshold=10,
        oldest_due_age_warning_seconds=60,
        oldest_due_age_critical_seconds=600,
        retry_pending_warning_threshold=3,
        retry_pending_critical_threshold=30,
        claimed_expired_warning_threshold=1,
        claimed_expired_critical_threshold=5,
    )


def test_search_work_queue_alert_profile_route_rejects_invalid_thresholds() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_search.search_index_work_queue_alert_profile",
        side_effect=ValueError("pending_due_warning_threshold must be <= pending_due_critical_threshold"),
    ):
        try:
            search_work_queue_alert_profile(
                pending_due_warning_threshold=10,
                pending_due_critical_threshold=1,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert "pending_due_warning_threshold" in str(getattr(exc, "detail"))
        else:
            raise AssertionError("expected HTTPException")


def test_search_coverage_repair_enqueue_sweep_route_commits_result() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-coverage-repair-enqueue-sweep-v1"}

    with patch(
        "webarchiver.api.routes_search.enqueue_missing_capture_search_index_work_items",
        return_value=payload,
    ) as sweep:
        result = search_coverage_repair_enqueue_sweep(
            limit=25,
            source="coverage_repair_sweeper",
            max_attempts=5,
            db=db,
        )

    assert result == payload
    sweep.assert_called_once_with(db, limit=25, source="coverage_repair_sweeper", max_attempts=5)
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_work_item_reclaim_route_commits_result() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-expired-claim-reclaim-v1"}

    with patch(
        "webarchiver.api.routes_search.reclaim_expired_search_index_work_items",
        return_value=payload,
    ) as reclaim:
        result = search_work_item_reclaim(limit=25, retry_delay_seconds=60, db=db)

    assert result == payload
    reclaim.assert_called_once_with(db, limit=25, retry_delay_seconds=60)
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_work_item_claim_next_route_commits_result() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-claim-next-v1", "claim_next_result": "claimed"}

    with patch(
        "webarchiver.api.routes_search.claim_next_search_index_work_item",
        return_value=payload,
    ) as claim_next:
        result = search_work_item_claim_next(
            worker_id="search-index-worker-a",
            visibility_timeout_seconds=120,
            db=db,
        )

    assert result == payload
    claim_next.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        visibility_timeout_seconds=120,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_work_item_heartbeat_route_commits_result() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-heartbeat-v1", "heartbeat_result": "recorded"}

    with patch(
        "webarchiver.api.routes_search.heartbeat_search_index_work_item",
        return_value=payload,
    ) as heartbeat:
        result = search_work_item_heartbeat(
            work_item_id=5,
            worker_id="search-index-worker-a",
            claim_token="search-claim-token-1",
            worker_stage="reading_payload",
            db=db,
        )

    assert result == payload
    heartbeat.assert_called_once_with(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token="search-claim-token-1",
        worker_stage="reading_payload",
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_work_item_renew_route_commits_result() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-claim-renewal-v1", "renewal_result": "renewed"}

    with patch(
        "webarchiver.api.routes_search.renew_search_index_work_item_claim",
        return_value=payload,
    ) as renew:
        result = search_work_item_renew(
            work_item_id=5,
            worker_id="search-index-worker-a",
            claim_token="search-claim-token-1",
            visibility_timeout_seconds=180,
            db=db,
        )

    assert result == payload
    renew.assert_called_once_with(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token="search-claim-token-1",
        visibility_timeout_seconds=180,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_work_item_process_claimed_route_commits_result() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-process-claimed-v1", "process_result": "completed"}

    with patch(
        "webarchiver.api.routes_search.process_claimed_search_index_work_item",
        return_value=payload,
    ) as process_claimed:
        result = search_work_item_process_claimed(
            work_item_id=5,
            worker_id="search-index-worker-a",
            claim_token="search-claim-token-1",
            retry_delay_seconds=60,
            db=db,
        )

    assert result == payload
    process_claimed.assert_called_once_with(
        db,
        work_item_id=5,
        worker_id="search-index-worker-a",
        claim_token="search-claim-token-1",
        retry_delay_seconds=60,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_work_item_liveness_profile_route_delegates_limit() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-liveness-profile-v1"}

    with patch(
        "webarchiver.api.routes_search.search_index_work_item_liveness_profile",
        return_value=payload,
    ) as profile:
        result = search_work_item_liveness_profile(
            limit=25,
            expiring_soon_seconds=90,
            heartbeat_stale_after_seconds=120,
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
    )


def test_search_worker_lease_acquire_route_commits_hash_only_response() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-worker-lease-acquire-v1", "raw_worker_id_returned": False}

    with patch(
        "webarchiver.api.routes_search.acquire_search_index_worker_lease",
        return_value=payload,
    ) as acquire:
        result = search_worker_lease_acquire(
            worker_id="search-index-worker-a",
            worker_group="primary",
            lease_duration_seconds=30,
            heartbeat_interval_seconds=10,
            db=db,
        )

    assert result == payload
    acquire.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_duration_seconds=30,
        heartbeat_interval_seconds=10,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_worker_lease_renew_route_commits_matching_generation() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-worker-lease-renewal-v1", "lease_result": "renewed"}

    with patch(
        "webarchiver.api.routes_search.renew_search_index_worker_lease",
        return_value=payload,
    ) as renew:
        result = search_worker_lease_renew(
            worker_id="search-index-worker-a",
            worker_group="primary",
            lease_generation=4,
            db=db,
        )

    assert result == payload
    renew.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=4,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_worker_lease_release_route_commits_matching_generation() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-worker-lease-release-v1", "lease_result": "released"}

    with patch(
        "webarchiver.api.routes_search.release_search_index_worker_lease",
        return_value=payload,
    ) as release:
        result = search_worker_lease_release(
            worker_id="search-index-worker-a",
            worker_group="primary",
            lease_generation=4,
            db=db,
        )

    assert result == payload
    release.assert_called_once_with(
        db,
        worker_id="search-index-worker-a",
        worker_group="primary",
        lease_generation=4,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_worker_lease_expire_stale_route_commits_bounded_sweep() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-worker-lease-expire-stale-v1", "expired_worker_lease_count": 2}

    with patch(
        "webarchiver.api.routes_search.expire_stale_search_index_worker_leases",
        return_value=payload,
    ) as expire:
        result = search_worker_lease_expire_stale(limit=25, worker_group="primary", db=db)

    assert result == payload
    expire.assert_called_once_with(db, limit=25, worker_group="primary")
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_worker_lease_liveness_profile_route_delegates_filter() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-worker-lease-liveness-profile-v1"}

    with patch(
        "webarchiver.api.routes_search.search_index_worker_lease_liveness_profile",
        return_value=payload,
    ) as profile:
        result = search_worker_lease_liveness_profile(limit=25, worker_group="primary", db=db)

    assert result == payload
    profile.assert_called_once_with(db, limit=25, worker_group="primary")


def test_search_work_item_worker_fleet_profile_route_delegates_readiness_parameters() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-worker-fleet-profile-v1"}

    with patch(
        "webarchiver.api.routes_search.search_index_work_item_worker_fleet_profile",
        return_value=payload,
    ) as profile:
        result = search_work_item_worker_fleet_profile(
            limit=25,
            expiring_soon_seconds=90,
            heartbeat_stale_after_seconds=120,
            target_ready_backlog_per_worker=10,
            max_recommended_worker_count=200,
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
        target_ready_backlog_per_worker=10,
        max_recommended_worker_count=200,
    )


def test_search_work_item_worker_fleet_recommendation_record_route_commits() -> None:
    db = MagicMock()
    payload = {
        "profile": "search-index-work-item-worker-fleet-recommendation-record-v1",
        "recommendation_result": "recorded",
    }

    with patch(
        "webarchiver.api.routes_search.record_search_index_work_item_worker_fleet_recommendation",
        return_value=payload,
    ) as record:
        result = search_work_item_worker_fleet_recommendation_record(
            worker_group="primary",
            limit=25,
            expiring_soon_seconds=90,
            heartbeat_stale_after_seconds=120,
            target_ready_backlog_per_worker=10,
            max_recommended_worker_count=200,
            force_record=True,
            db=db,
        )

    assert result == payload
    record.assert_called_once_with(
        db,
        worker_group="primary",
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
        target_ready_backlog_per_worker=10,
        max_recommended_worker_count=200,
        force_record=True,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_work_item_worker_fleet_recommendation_profile_route_delegates_parameters() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-worker-fleet-recommendation-ledger-profile-v1"}

    with patch(
        "webarchiver.api.routes_search.search_index_worker_fleet_recommendation_profile",
        return_value=payload,
    ) as profile:
        result = search_work_item_worker_fleet_recommendation_profile(
            limit=25,
            worker_group="primary",
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(db, limit=25, worker_group="primary")


def test_search_worker_fleet_target_record_route_commits() -> None:
    db = MagicMock()
    payload = {
        "profile": "search-index-worker-fleet-target-record-v1",
        "target_result": "recorded",
    }

    with patch(
        "webarchiver.api.routes_search.record_search_index_worker_fleet_target",
        return_value=payload,
    ) as record:
        result = search_worker_fleet_target_record(
            worker_group="primary",
            recommendation_limit=25,
            current_worker_count=2,
            min_worker_count=1,
            max_worker_count=10,
            force_record=True,
            db=db,
        )

    assert result == payload
    record.assert_called_once_with(
        db,
        worker_group="primary",
        recommendation_limit=25,
        current_worker_count=2,
        min_worker_count=1,
        max_worker_count=10,
        force_record=True,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_worker_fleet_target_profile_route_delegates_parameters() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-worker-fleet-target-profile-v1"}

    with patch(
        "webarchiver.api.routes_search.search_index_worker_fleet_target_profile",
        return_value=payload,
    ) as profile:
        result = search_worker_fleet_target_profile(
            limit=25,
            worker_group="primary",
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(db, limit=25, worker_group="primary")


def test_search_worker_fleet_target_claim_next_route_commits() -> None:
    db = MagicMock()
    payload = {
        "profile": "search-index-worker-fleet-target-claim-next-v1",
        "claim_result": "claimed",
    }

    with patch(
        "webarchiver.api.routes_search.claim_next_search_index_worker_fleet_target",
        return_value=payload,
    ) as claim:
        result = search_worker_fleet_target_claim_next(
            orchestrator_id="orchestrator-a",
            worker_group="primary",
            visibility_timeout_seconds=120,
            db=db,
        )

    assert result == payload
    claim.assert_called_once_with(
        db,
        orchestrator_id="orchestrator-a",
        worker_group="primary",
        visibility_timeout_seconds=120,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_worker_fleet_target_complete_route_commits() -> None:
    db = MagicMock()
    payload = {
        "profile": "search-index-worker-fleet-target-completion-v1",
        "completion_result": "completed",
    }

    with patch(
        "webarchiver.api.routes_search.complete_search_index_worker_fleet_target",
        return_value=payload,
    ) as complete:
        result = search_worker_fleet_target_complete(
            target_id=41,
            orchestrator_id="orchestrator-a",
            claim_token="claim-token",
            completion_status="applied",
            observed_worker_count=6,
            error_kind=None,
            db=db,
        )

    assert result == payload
    complete.assert_called_once_with(
        db,
        target_id=41,
        orchestrator_id="orchestrator-a",
        claim_token="claim-token",
        completion_status="applied",
        observed_worker_count=6,
        error_kind=None,
    )
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_worker_fleet_target_reclaim_route_commits() -> None:
    db = MagicMock()
    payload = {
        "profile": "search-index-worker-fleet-target-expired-claim-reclaim-v1",
        "reclaim_result": "reclaimed",
    }

    with patch(
        "webarchiver.api.routes_search.reclaim_expired_search_index_worker_fleet_targets",
        return_value=payload,
    ) as reclaim:
        result = search_worker_fleet_target_reclaim(
            limit=25,
            worker_group="primary",
            db=db,
        )

    assert result == payload
    reclaim.assert_called_once_with(db, limit=25, worker_group="primary")
    db.commit.assert_called_once_with()
    db.rollback.assert_not_called()


def test_search_work_item_worker_fleet_profile_route_rejects_invalid_target() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_search.search_index_work_item_worker_fleet_profile",
        side_effect=ValueError("target_ready_backlog_per_worker must be between 1 and 1000000"),
    ):
        try:
            search_work_item_worker_fleet_profile(
                target_ready_backlog_per_worker=0,
                db=db,
            )
        except Exception as exc:
            assert getattr(exc, "status_code", None) == 400
            assert "target_ready_backlog_per_worker" in getattr(exc, "detail", "")
        else:
            raise AssertionError("expected HTTPException")


def test_search_work_item_liveness_alert_profile_route_delegates_thresholds() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-liveness-alert-profile-v1"}

    with patch(
        "webarchiver.api.routes_search.search_index_work_item_liveness_alert_profile",
        return_value=payload,
    ) as profile:
        result = search_work_item_liveness_alert_profile(
            limit=25,
            expiring_soon_seconds=90,
            heartbeat_stale_after_seconds=120,
            expiring_soon_warning_threshold=2,
            expiring_soon_critical_threshold=20,
            expired_lease_warning_threshold=1,
            expired_lease_critical_threshold=5,
            missing_lease_warning_threshold=1,
            missing_lease_critical_threshold=3,
            stale_heartbeat_warning_threshold=1,
            stale_heartbeat_critical_threshold=7,
            missing_heartbeat_warning_threshold=2,
            missing_heartbeat_critical_threshold=8,
            oldest_expired_lease_age_warning_seconds=120,
            oldest_expired_lease_age_critical_seconds=600,
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
        expiring_soon_warning_threshold=2,
        expiring_soon_critical_threshold=20,
        expired_lease_warning_threshold=1,
        expired_lease_critical_threshold=5,
        missing_lease_warning_threshold=1,
        missing_lease_critical_threshold=3,
        stale_heartbeat_warning_threshold=1,
        stale_heartbeat_critical_threshold=7,
        missing_heartbeat_warning_threshold=2,
        missing_heartbeat_critical_threshold=8,
        oldest_expired_lease_age_warning_seconds=120,
        oldest_expired_lease_age_critical_seconds=600,
    )


def test_search_work_item_slo_profile_route_delegates_limit() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-slo-profile-v1", "slo_status": "warning"}

    with patch(
        "webarchiver.api.routes_search.search_index_work_item_slo_profile",
        return_value=payload,
    ) as profile:
        result = search_work_item_slo_profile(
            limit=25,
            expiring_soon_seconds=90,
            heartbeat_stale_after_seconds=120,
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
    )


def test_search_work_item_prometheus_metrics_route_delegates_limit() -> None:
    db = MagicMock()
    payload = "webarchiver_search_work_item_slo_status 1\n"

    with patch(
        "webarchiver.api.routes_search.search_index_work_item_prometheus_metrics",
        return_value=payload,
    ) as metrics:
        result = search_work_item_prometheus_metrics(
            limit=25,
            expiring_soon_seconds=90,
            heartbeat_stale_after_seconds=120,
            db=db,
        )

    assert result.body.decode() == payload
    assert result.media_type == "text/plain; version=0.0.4; charset=utf-8"
    metrics.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
    )


def test_search_work_item_prometheus_alert_rules_route_returns_yaml() -> None:
    payload = "groups:\n- name: webarchiver.search_work_item_slo\n"

    with patch(
        "webarchiver.api.routes_search.search_index_work_item_prometheus_alert_rules",
        return_value=payload,
    ) as rules:
        result = search_work_item_prometheus_alert_rules()

    assert result.body.decode() == payload
    assert result.media_type == "application/yaml; charset=utf-8"
    rules.assert_called_once_with()


def test_search_work_item_runbook_profile_route_delegates_limit() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-work-item-runbook-profile-v1", "runbook_status": "warning"}

    with patch(
        "webarchiver.api.routes_search.search_index_work_item_runbook_profile",
        return_value=payload,
    ) as profile:
        result = search_work_item_runbook_profile(
            limit=25,
            expiring_soon_seconds=90,
            heartbeat_stale_after_seconds=120,
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(
        db,
        limit=25,
        expiring_soon_seconds=90,
        heartbeat_stale_after_seconds=120,
    )


def test_search_work_item_alert_notification_queue_profile_route_delegates_filter() -> None:
    db = MagicMock()
    payload = {"profile": "search-index-alert-notification-queue-profile-v1"}

    with patch(
        "webarchiver.api.routes_search.search_index_alert_notification_queue_profile",
        return_value=payload,
    ) as profile:
        result = search_work_item_alert_notification_queue_profile(
            limit=25,
            target_key="primary-alert-target",
            db=db,
        )

    assert result == payload
    profile.assert_called_once_with(db, limit=25, target_key="primary-alert-target")


def test_search_work_item_alert_notification_queue_profile_route_rejects_invalid_limit() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_search.search_index_alert_notification_queue_profile",
        side_effect=ValueError("limit must be between 1 and 1000"),
    ):
        try:
            search_work_item_alert_notification_queue_profile(limit=0, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert "limit must be between 1 and 1000" in str(getattr(exc, "detail"))
        else:
            raise AssertionError("expected HTTPException")


def test_search_work_item_reclaim_route_rejects_invalid_limit_and_rolls_back() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_search.reclaim_expired_search_index_work_items",
        side_effect=ValueError("limit must be between 1 and 1000"),
    ):
        try:
            search_work_item_reclaim(limit=0, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert "limit must be between 1 and 1000" in str(getattr(exc, "detail"))
        else:
            raise AssertionError("expected HTTPException")

    db.rollback.assert_called_once_with()
    db.commit.assert_not_called()


def test_search_coverage_repair_enqueue_sweep_route_rejects_invalid_limit_and_rolls_back() -> None:
    db = MagicMock()

    with patch(
        "webarchiver.api.routes_search.enqueue_missing_capture_search_index_work_items",
        side_effect=ValueError("limit must be between 1 and 1000"),
    ):
        try:
            search_coverage_repair_enqueue_sweep(limit=0, db=db)
        except Exception as exc:
            assert getattr(exc, "status_code") == 400
            assert "limit must be between 1 and 1000" in str(getattr(exc, "detail"))
        else:
            raise AssertionError("expected HTTPException")

    db.commit.assert_not_called()
    db.rollback.assert_called_once_with()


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
