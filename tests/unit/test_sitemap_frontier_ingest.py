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
