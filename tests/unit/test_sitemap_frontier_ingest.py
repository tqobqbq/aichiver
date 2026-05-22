from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock

from webarchiver.db.models import FrontierLearningEvent, TopicFrontierState
from webarchiver.scheduler.sitemaps import ParsedSitemap, SitemapUrlEntry
from webarchiver.scheduler.url_identity import (
    canonical_frontier_key,
    compact_frontier_duplicate_key,
    frontier_cardinality_sketch_plan,
    frontier_host_partition,
    frontier_ready_bucket_scan_plan,
    frontier_state_log_compaction_plan,
    frontier_url_seen_filter_key,
    frontier_url_seen_filter_plan,
    frontier_worker_assignment,
    frontier_worker_rebalance_plan,
    mercator_host_locality_key,
    surt_canonical_key,
)
from webarchiver.sitemap_frontier_ingest import ingest_sitemap_frontier_entries, ingest_sitemap_frontier_refs


def test_url_identity_matches_frontier_canonical_duplicate_rules() -> None:
    canonical_key = canonical_frontier_key("https://Example.com/thread/1/?utm_source=newsletter#comments")

    assert canonical_key == "https://example.com/thread/1"
    assert compact_frontier_duplicate_key("https://Example.com/thread/1/?utm_source=newsletter#comments") == (
        hashlib.sha256(b"https://example.com/thread/1").hexdigest()
    )


def test_surt_canonical_key_uses_archive_lookup_rules_without_overwriting_frontier_identity() -> None:
    key = surt_canonical_key(
        "https://例え.テスト:8443/Path/Index.html?"
        "PHPSESSID=drop&utm_source=x&b=2&a=1&id=keep#fragment"
    )

    assert key == "xn--zckzah,xn--r8jz45g:8443)/Path/Index.html?a=1&b=2&id=keep"
    assert canonical_frontier_key("https://例え.テスト:8443/Path/Index.html?id=keep") == (
        "https://例え.テスト:8443/Path/Index.html?id=keep"
    )


def test_frontier_host_partition_is_stable_by_normalized_host() -> None:
    first = frontier_host_partition("https://Example.com/thread/1?utm_source=newsletter", partition_count=128)
    second = frontier_host_partition("https://example.com/thread/2#comments", partition_count=128)
    expected_hash_prefix = hashlib.sha256(b"example.com").hexdigest()[:16]

    assert first == {
        "profile": "ubicrawler-inspired-frontier-host-partition-v1",
        "source": "scheduler.url_identity.frontier_host_partition",
        "partition_key_kind": "host",
        "partition_count": 128,
        "partition_id": int(expected_hash_prefix, 16) % 128,
        "partition_key_hash_prefix": expected_hash_prefix,
        "hash_algorithm": "sha256",
        "limitations": [
            "modulo_partition_not_consistent_hash_ring",
            "diagnostic_assignment_only",
            "not_worker_lease",
        ],
    }
    assert second == first


def test_frontier_worker_assignment_uses_membership_aware_host_assignment() -> None:
    first = frontier_worker_assignment(
        "https://Example.com/thread/1?utm_source=newsletter",
        worker_ids=["worker-b", "worker-a", "worker-b"],
        ring_version="workers-2026-05-19",
        replica_count=3,
    )
    second = frontier_worker_assignment(
        "https://example.com/thread/2#comments",
        worker_ids=["worker-a", "worker-b"],
        ring_version="workers-2026-05-19",
        replica_count=3,
    )
    other_version = frontier_worker_assignment(
        "https://example.com/thread/2#comments",
        worker_ids=["worker-a", "worker-b"],
        ring_version="workers-2026-05-20",
        replica_count=3,
    )

    assert first["profile"] == "ubicrawler-inspired-frontier-worker-assignment-v1"
    assert first["source"] == "scheduler.url_identity.frontier_worker_assignment"
    assert first["partition_key_kind"] == "host"
    assert first["partition_key_hash_prefix"] == hashlib.sha256(b"example.com").hexdigest()[:16]
    assert first["assignment_algorithm"] == "highest-random-weight"
    assert first["hash_algorithm"] == "sha256"
    assert first["ring_version"] == "workers-2026-05-19"
    assert first["replica_count"] == 3
    assert first["worker_count"] == 2
    assert first["assigned_worker_id"] in {"worker-a", "worker-b"}
    assert len(str(first["assignment_score_hash_prefix"])) == 16
    assert first["worker_set_hash"] == second["worker_set_hash"]
    assert second["assigned_worker_id"] == first["assigned_worker_id"]
    assert other_version["worker_set_hash"] != first["worker_set_hash"]
    assert first["limitations"] == [
        "diagnostic_assignment_only",
        "not_frontier_claim",
        "not_worker_lease",
        "no_failure_detector",
    ]


def test_frontier_worker_assignment_rejects_empty_worker_set() -> None:
    try:
        frontier_worker_assignment("https://example.com/thread/1", worker_ids=[])
    except ValueError as exc:
        assert str(exc) == "worker_ids must include at least one non-empty worker id"
    else:
        raise AssertionError("expected ValueError")


def test_frontier_worker_rebalance_plan_summarizes_membership_churn_without_raw_urls() -> None:
    result = frontier_worker_rebalance_plan(
        [
            "https://Example.com/thread/1?utm_source=newsletter",
            "https://example.com/thread/2",
            "https://other.example/article",
        ],
        current_worker_ids=["worker-a", "worker-b"],
        next_worker_ids=["worker-a", "worker-b", "worker-c"],
        current_ring_version="workers-2026-05-19",
        next_ring_version="workers-2026-05-20",
        replica_count=3,
        moved_host_sample_limit=5,
    )

    assert result["profile"] == "rendezvous-ubicrawler-inspired-frontier-worker-rebalance-plan-v1"
    assert result["source"] == "scheduler.url_identity.frontier_worker_rebalance_plan"
    assert result["assignment_algorithm"] == "highest-random-weight"
    assert result["partition_key_kind"] == "host"
    assert result["sampled_url_count"] == 3
    assert result["observed_host_count"] == 2
    assert result["current_ring"]["ring_version"] == "workers-2026-05-19"
    assert result["current_ring"]["worker_count"] == 2
    assert result["next_ring"]["ring_version"] == "workers-2026-05-20"
    assert result["next_ring"]["worker_count"] == 3
    assert result["worker_membership_delta"] == {
        "added_worker_count": 1,
        "removed_worker_count": 0,
        "retained_worker_count": 2,
        "added_worker_ids": ["worker-c"],
        "removed_worker_ids": [],
    }
    assert result["moved_host_count"] + result["retained_host_count"] == 2
    assert result["moved_url_count"] + result["retained_url_count"] == 3
    assert 0.0 <= result["host_movement_rate"] <= 1.0
    assert 0.0 <= result["url_movement_rate"] <= 1.0
    assert result["moved_host_sample_limit"] == 5
    assert result["moved_host_sample_count"] == len(result["moved_host_samples"])
    assert len(result["moved_host_samples"]) <= 5
    assert "https://example.com/thread/1" not in str(result)
    assert "other.example" not in str(result)
    assert result["raw_urls_persisted"] is False
    assert result["limitations"] == [
        "sample_only",
        "not_frontier_claim",
        "not_worker_lease",
        "no_failure_detector",
        "raw_urls_not_returned",
    ]


def test_frontier_worker_rebalance_plan_marks_moved_host_samples_truncated() -> None:
    result = frontier_worker_rebalance_plan(
        [f"https://host-{index}.example/page" for index in range(12)],
        current_worker_ids=["worker-a"],
        next_worker_ids=["worker-b"],
        current_ring_version="workers-2026-05-19",
        next_ring_version="workers-2026-05-20",
        moved_host_sample_limit=10,
    )

    assert result["moved_host_count"] == 12
    assert result["moved_host_sample_limit"] == 10
    assert result["moved_host_sample_count"] == 10
    assert result["moved_host_samples_truncated"] is True
    assert len(result["moved_host_samples"]) == 10
    assert "host-0.example" not in str(result)


def test_mercator_host_locality_key_groups_by_normalized_host_with_full_url_suffix() -> None:
    first = mercator_host_locality_key("https://Example.com/thread/1?utm_source=newsletter", prefix_bits=64)
    second = mercator_host_locality_key("https://example.com/thread/2#comments", prefix_bits=64)
    other_host = mercator_host_locality_key("https://other.example/thread/1", prefix_bits=64)
    expected_host_prefix = hashlib.sha256(b"example.com").hexdigest()[:16]

    assert first["profile"] == "mercator-inspired-host-locality-url-key-v1"
    assert first["source"] == "scheduler.url_identity.mercator_host_locality_key"
    assert first["host_hash_prefix"] == expected_host_prefix
    assert first["locality_key"].startswith(expected_host_prefix)
    assert second["locality_key"].startswith(expected_host_prefix)
    assert first["locality_key"] != second["locality_key"]
    assert other_host["host_hash_prefix"] != expected_host_prefix
    assert first["limitations"] == [
        "not_url_seen_store",
        "not_content_seen_fingerprint",
        "diagnostic_identity_only",
    ]


def test_frontier_url_seen_filter_plan_sizes_probabilistic_membership_without_raw_urls() -> None:
    plan = frontier_url_seen_filter_plan(
        expected_url_count=1_000_000_000,
        false_positive_rate=0.01,
        shard_count=1024,
    )

    assert plan["profile"] == "redisbloom-rocksdb-inspired-url-seen-filter-plan-v1"
    assert plan["source"] == "scheduler.url_identity.frontier_url_seen_filter_plan"
    assert plan["membership_model"] == "probabilistic_approximate_membership"
    assert plan["expected_url_count"] == 1_000_000_000
    assert plan["false_positive_rate"] == 0.01
    assert plan["bits_per_key"] == 9.585
    assert plan["hash_function_count"] == 7
    assert plan["byte_count"] == 1_198_132_298
    assert plan["gibibytes"] == 1.116
    assert plan["shard_count"] == 1024
    assert plan["per_shard"]["expected_url_count"] == 976_563
    assert plan["per_shard"]["byte_count"] == 1_170_052
    assert plan["storage_candidates"] == [
        {
            "name": "RedisBloom Bloom filter",
            "reserve_command_shape": "BF.RESERVE key error_rate capacity",
            "capacity": 1_000_000_000,
            "error_rate": 0.01,
            "supports_deletion": False,
        },
        {
            "name": "RedisBloom Cuckoo filter",
            "reserve_command_shape": "CF.RESERVE key capacity",
            "capacity": 1_000_000_000,
            "supports_deletion": True,
            "caution": "expansion_can_reduce_performance_and_increase_error_rate",
        },
        {
            "name": "RocksDB Bloom filter",
            "configuration_shape": "NewBloomFilterPolicy(bits_per_key)",
            "bits_per_key": 9.585,
            "scope": "sst_or_prefix_filter",
        },
    ]
    assert plan["limitations"] == [
        "capacity_plan_only",
        "not_url_seen_store",
        "not_runtime_membership_check",
        "false_positive_possible",
        "not_content_seen_fingerprint",
    ]


def test_frontier_url_seen_filter_key_compacts_canonical_url_without_raw_url() -> None:
    first = frontier_url_seen_filter_key(
        "https://Example.com/thread/1/?utm_source=newsletter#comments",
        shard_count=1024,
    )
    second = frontier_url_seen_filter_key("https://example.com/thread/1", shard_count=1024)
    canonical_digest = hashlib.sha256(b"https://example.com/thread/1").hexdigest()
    expected_shard_id = int(canonical_digest[:16], 16) % 1024

    assert first == second
    assert first == {
        "profile": "redisbloom-rocksdb-inspired-url-seen-filter-key-v1",
        "source": "scheduler.url_identity.frontier_url_seen_filter_key",
        "canonicalization_source": "scheduler.url_identity.canonical_frontier_key",
        "membership_model": "probabilistic_approximate_membership",
        "hash_algorithm": "sha256",
        "canonical_hash_prefix": canonical_digest[:16],
        "shard_count": 1024,
        "shard_id": expected_shard_id,
        "filter_key": f"frontier-seen:shard={expected_shard_id:04d}:digest={canonical_digest[:16]}",
        "raw_url_persisted": False,
        "limitations": [
            "diagnostic_key_only",
            "not_url_seen_store",
            "not_runtime_membership_check",
            "false_positive_possible",
            "not_content_seen_fingerprint",
        ],
    }
    assert "Example.com" not in repr(first)
    assert "thread/1" not in repr(first)


def test_frontier_cardinality_sketch_plan_sizes_distinct_counting_without_raw_urls() -> None:
    plan = frontier_cardinality_sketch_plan(
        expected_url_count=1_000_000_000,
        relative_standard_error=0.01,
        shard_count=1024,
    )

    assert plan["profile"] == "datasketches-redis-inspired-frontier-cardinality-sketch-plan-v1"
    assert plan["source"] == "scheduler.url_identity.frontier_cardinality_sketch_plan"
    assert plan["cardinality_model"] == "approximate_distinct_counting"
    assert plan["expected_url_count"] == 1_000_000_000
    assert plan["relative_standard_error"] == 0.01
    assert plan["recommended_lg_k"] == 14
    assert plan["register_count"] == 16_384
    assert plan["shard_count"] == 1024
    assert plan["per_shard"]["expected_url_count"] == 976_563
    assert plan["per_shard"]["datasketches_hll_4_bytes"] == 8_192
    assert plan["total"]["datasketches_hll_4_bytes"] == 8_388_608
    assert plan["total"]["redis_hyperloglog_bytes"] == 12_582_912
    assert plan["sketch_candidates"] == [
        {
            "name": "Apache DataSketches HLL_4",
            "lg_k": 14,
            "register_count": 16_384,
            "estimated_bytes_per_sketch": 8_192,
            "mergeable": True,
        },
        {
            "name": "Apache DataSketches HLL_6",
            "lg_k": 14,
            "register_count": 16_384,
            "estimated_bytes_per_sketch": 12_288,
            "mergeable": True,
        },
        {
            "name": "Apache DataSketches HLL_8",
            "lg_k": 14,
            "register_count": 16_384,
            "estimated_bytes_per_sketch": 16_384,
            "mergeable": True,
        },
        {
            "name": "Redis HyperLogLog",
            "standard_error": 0.0081,
            "estimated_bytes_per_sketch": 12_288,
            "mergeable": True,
            "command_shape": "PFADD key element; PFCOUNT key; PFMERGE destkey sourcekey",
        },
    ]
    assert plan["limitations"] == [
        "capacity_plan_only",
        "not_runtime_counter",
        "approximate_estimate",
        "not_url_seen_store",
        "not_deduplication_decision",
    ]
    assert "https://example.com" not in str(plan)


def test_frontier_cardinality_sketch_plan_rejects_invalid_capacity_inputs() -> None:
    invalid_cases = [
        {"expected_url_count": 0, "relative_standard_error": 0.01, "shard_count": 1},
        {"expected_url_count": True, "relative_standard_error": 0.01, "shard_count": 1},
        {"expected_url_count": 10, "relative_standard_error": 0, "shard_count": 1},
        {"expected_url_count": 10, "relative_standard_error": 1, "shard_count": 1},
        {"expected_url_count": 10, "relative_standard_error": True, "shard_count": 1},
        {"expected_url_count": 10, "relative_standard_error": 0.01, "shard_count": 0},
        {"expected_url_count": 10, "relative_standard_error": 0.01, "shard_count": True},
    ]

    for params in invalid_cases:
        try:
            frontier_cardinality_sketch_plan(**params)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {params}")


def test_frontier_ready_bucket_scan_plan_sizes_bucket_scan_pressure_without_raw_urls() -> None:
    plan = frontier_ready_bucket_scan_plan(
        expected_active_url_count=1_000_000_000,
        ready_window_seconds=86_400,
        ready_bucket_seconds=300,
        shard_count=1024,
        target_page_size=1000,
    )

    assert plan["profile"] == "bigtable-cassandra-inspired-frontier-ready-bucket-scan-plan-v1"
    assert plan["ready_bucket_count"] == 288
    assert plan["expected_rows_per_ready_bucket_total"] == 3_472_223
    assert plan["expected_rows_per_ready_bucket_per_shard"] == 3_391
    assert plan["estimated_pages_per_ready_bucket_per_shard"] == 4
    assert plan["scan_pressure"]["status"] == "bounded"
    assert plan["raw_url_persisted"] is False
    assert "https://example.com" not in str(plan)


def test_frontier_ready_bucket_scan_plan_rejects_invalid_capacity_inputs() -> None:
    invalid_cases = [
        {"expected_active_url_count": 0, "ready_window_seconds": 86_400, "ready_bucket_seconds": 300},
        {"expected_active_url_count": True, "ready_window_seconds": 86_400, "ready_bucket_seconds": 300},
        {"expected_active_url_count": 1, "ready_window_seconds": 0, "ready_bucket_seconds": 300},
        {"expected_active_url_count": 1, "ready_window_seconds": True, "ready_bucket_seconds": 300},
        {"expected_active_url_count": 1, "ready_window_seconds": 86_400, "ready_bucket_seconds": 0},
        {"expected_active_url_count": 1, "ready_window_seconds": 86_400, "ready_bucket_seconds": True},
    ]

    for params in invalid_cases:
        try:
            frontier_ready_bucket_scan_plan(**params)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {params}")


def test_frontier_state_log_compaction_plan_splits_latest_state_from_update_head() -> None:
    plan = frontier_state_log_compaction_plan(
        expected_frontier_url_count=1_000_000_000,
        expected_state_update_count=100_000_000_000,
        uncompacted_head_fraction=0.02,
        tombstone_fraction=0.05,
        shard_count=1024,
    )

    assert plan["profile"] == "kafka-inspired-frontier-state-log-compaction-plan-v1"
    assert plan["state_model"] == "keyed_compacted_latest_frontier_state_plus_uncompacted_update_head"
    assert plan["latest_state_snapshot"]["estimated_bytes"] == 96_000_000_000
    assert plan["uncompacted_update_head"]["retained_update_count"] == 2_000_000_000
    assert plan["tombstones"]["estimated_tombstone_count"] == 50_000_000
    assert plan["partitioning"]["partition_key"] == "url_id_hash"
    assert plan["raw_url_persisted"] is False
    assert "https://example.com" not in str(plan)


def test_frontier_state_log_compaction_plan_rejects_invalid_capacity_inputs() -> None:
    invalid_cases = [
        {"expected_frontier_url_count": 0, "expected_state_update_count": 1, "uncompacted_head_fraction": 0.02},
        {"expected_frontier_url_count": True, "expected_state_update_count": 1, "uncompacted_head_fraction": 0.02},
        {"expected_frontier_url_count": 1, "expected_state_update_count": 0, "uncompacted_head_fraction": 0.02},
        {"expected_frontier_url_count": 1, "expected_state_update_count": True, "uncompacted_head_fraction": 0.02},
        {"expected_frontier_url_count": 1, "expected_state_update_count": 1, "uncompacted_head_fraction": 0},
        {"expected_frontier_url_count": 1, "expected_state_update_count": 1, "uncompacted_head_fraction": 1},
        {
            "expected_frontier_url_count": 1,
            "expected_state_update_count": 1,
            "uncompacted_head_fraction": True,
        },
    ]

    for params in invalid_cases:
        try:
            frontier_state_log_compaction_plan(**params)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {params}")


def test_frontier_url_seen_filter_plan_rejects_invalid_capacity_inputs() -> None:
    invalid_cases = [
        {"expected_url_count": 0, "false_positive_rate": 0.01, "shard_count": 1},
        {"expected_url_count": 10, "false_positive_rate": 0.0, "shard_count": 1},
        {"expected_url_count": 10, "false_positive_rate": 1.0, "shard_count": 1},
        {"expected_url_count": 10, "false_positive_rate": 0.01, "shard_count": 0},
    ]

    for params in invalid_cases:
        try:
            frontier_url_seen_filter_plan(**params)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {params}")


def test_ingest_sitemap_frontier_entries_creates_frontier_state_and_learning_event() -> None:
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    discovered_at = datetime(2026, 5, 18, 12, tzinfo=UTC)
    parsed = ParsedSitemap(
        kind="urlset",
        urls=[
            SitemapUrlEntry(
                url="https://Example.com/thread/1/?utm_source=newsletter#comments",
                lastmod=datetime(2026, 5, 17, tzinfo=UTC),
                changefreq="daily",
                revisit_hint="normal",
                priority=0.8,
                priority_hint=80,
            )
        ],
        sitemap_urls=[],
        warnings=["ignored invalid sitemap priority for https://example.com/thread/2: high"],
    )

    result = ingest_sitemap_frontier_entries(
        db,
        sitemap_url="https://example.com/sitemap.xml",
        parsed=parsed,
        discovered_at=discovered_at,
        crawl_job_id=23,
        ingest_url_fn=lambda url, method_name="get": SimpleNamespace(id=7, original_url=url),
    )

    state = next(value for value in db.add.call_args_list if isinstance(value.args[0], TopicFrontierState)).args[0]
    event = next(value for value in db.add.call_args_list if isinstance(value.args[0], FrontierLearningEvent)).args[0]
    assert result == {
        "sitemap_url": "https://example.com/sitemap.xml",
        "kind": "urlset",
        "ingested_url_count": 1,
        "event_count": 1,
        "warning_count": 1,
    }
    assert state.url_id == 7
    assert state.crawl_status == "queued"
    assert state.discovery_depth == 0
    assert state.discovery_source_url_id == 7
    assert state.discovery_source_capture_kind == "sitemap"
    assert state.priority_score == 80
    assert state.topic_score == 0
    assert state.uncertainty_score == 100
    assert state.duplicate_cluster_key == hashlib.sha256(b"https://example.com/thread/1").hexdigest()
    assert state.metadata_json["sitemap_discovery"]["sitemap_url"] == "https://example.com/sitemap.xml"
    assert state.metadata_json["sitemap_discovery"]["lastmod"] == "2026-05-17T00:00:00+00:00"
    assert state.metadata_json["sitemap_discovery"]["priority_hint"] == 80
    assert event.event_type == "sitemap_url_discovered"
    assert event.source == "sitemap"
    assert event.reviewed is False
    assert event.url_id == 7
    assert event.crawl_job_id == 23
    assert event.after_json["next_eligible_at"] is None
    assert event.after_json["duplicate_cluster_key"] == hashlib.sha256(b"https://example.com/thread/1").hexdigest()
    assert event.evidence_json["parser_warnings"] == [
        "ignored invalid sitemap priority for https://example.com/thread/2: high"
    ]


def test_ingest_sitemap_frontier_entries_updates_existing_state_without_lowering_priority() -> None:
    existing = TopicFrontierState(
        id=3,
        url_id=7,
        discovered_at=datetime(2026, 5, 18, 13, tzinfo=UTC),
        discovery_depth=2,
        crawl_status="queued",
        priority_score=90,
        topic_score=40,
        uncertainty_score=30,
        metadata_json={"owner": "manual"},
    )
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = existing
    discovered_at = datetime(2026, 5, 18, 12, tzinfo=UTC)
    parsed = ParsedSitemap(
        kind="text",
        urls=[SitemapUrlEntry(url="https://example.com/thread/1", priority_hint=25)],
        sitemap_urls=[],
        warnings=[],
    )

    ingest_sitemap_frontier_entries(
        db,
        sitemap_url="https://example.com/sitemap.txt",
        parsed=parsed,
        discovered_at=discovered_at,
        ingest_url_fn=lambda url, method_name="get": SimpleNamespace(id=7, original_url=url),
    )

    assert existing.discovered_at == discovered_at
    assert existing.discovery_depth == 0
    assert existing.priority_score == 90
    assert existing.topic_score == 40
    assert existing.duplicate_cluster_key == hashlib.sha256(b"https://example.com/thread/1").hexdigest()
    assert existing.metadata_json["owner"] == "manual"
    assert existing.metadata_json["sitemap_discovery"]["priority_hint"] == 25


def test_ingest_sitemap_frontier_entries_suppresses_canonical_duplicates_before_url_ingest() -> None:
    db = Mock()
    db.query.return_value.filter.return_value.one_or_none.return_value = None
    calls: list[str] = []

    def ingest_url(url: str, method_name: str = "get") -> SimpleNamespace:
        assert method_name == "get"
        calls.append(url)
        return SimpleNamespace(id=len(calls), original_url=url)

    parsed = ParsedSitemap(
        kind="urlset",
        urls=[
            SitemapUrlEntry(url="https://Example.com/thread/1/?utm_source=newsletter#comments", priority_hint=80),
            SitemapUrlEntry(url="https://example.com/thread/1", priority_hint=90),
            SitemapUrlEntry(url="https://example.com/thread/2", priority_hint=70),
        ],
        sitemap_urls=[],
        warnings=[],
    )

    result = ingest_sitemap_frontier_entries(
        db,
        sitemap_url="https://example.com/sitemap.xml",
        parsed=parsed,
        limit=2,
        ingest_url_fn=ingest_url,
    )

    added_values = [call.args[0] for call in db.add.call_args_list]
    events = [value for value in added_values if isinstance(value, FrontierLearningEvent)]
    states = [value for value in added_values if isinstance(value, TopicFrontierState)]
    assert calls == [
        "https://example.com/sitemap.xml",
        "https://Example.com/thread/1/?utm_source=newsletter#comments",
        "https://example.com/thread/2",
    ]
    assert result["ingested_url_count"] == 2
    assert result["event_count"] == 2
    assert len(events) == 2
    assert len(states) == 2
    assert states[0].duplicate_cluster_key == hashlib.sha256(b"https://example.com/thread/1").hexdigest()
    assert states[1].duplicate_cluster_key == hashlib.sha256(b"https://example.com/thread/2").hexdigest()


def test_ingest_sitemap_frontier_refs_records_fetch_refs_without_page_frontier_state() -> None:
    db = Mock()
    discovered_at = datetime(2026, 5, 18, 12, tzinfo=UTC)
    parsed = ParsedSitemap(
        kind="robots",
        urls=[],
        sitemap_urls=[
            SitemapUrlEntry(url="https://example.com/sitemap.xml"),
            SitemapUrlEntry(url="https://cdn.example.net/public-sitemap.xml"),
        ],
        warnings=["ignored non-absolute robots Sitemap URL: /sitemap.xml"],
    )

    result = ingest_sitemap_frontier_refs(
        db,
        source_url="https://example.com/robots.txt",
        parsed=parsed,
        discovered_at=discovered_at,
        crawl_job_id=23,
        ingest_url_fn=lambda url, method_name="get": SimpleNamespace(id=len(url), original_url=url),
    )

    added_values = [call.args[0] for call in db.add.call_args_list]
    events = [value for value in added_values if isinstance(value, FrontierLearningEvent)]
    states = [value for value in added_values if isinstance(value, TopicFrontierState)]
    assert result == {
        "source_url": "https://example.com/robots.txt",
        "kind": "robots",
        "ingested_sitemap_ref_count": 2,
        "event_count": 2,
        "warning_count": 1,
    }
    assert states == []
    assert [event.event_type for event in events] == ["sitemap_ref_discovered", "sitemap_ref_discovered"]
    assert [event.source for event in events] == ["robots", "robots"]
    assert [event.url_id for event in events] == [
        len("https://example.com/sitemap.xml"),
        len("https://cdn.example.net/public-sitemap.xml"),
    ]
    assert events[0].crawl_job_id == 23
    assert events[0].evidence_json["source_url"] == "https://example.com/robots.txt"
    assert events[0].evidence_json["sitemap_url"] == "https://example.com/sitemap.xml"
    assert events[0].evidence_json["parser_warnings"] == ["ignored non-absolute robots Sitemap URL: /sitemap.xml"]
