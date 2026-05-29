from __future__ import annotations

import hashlib

from webarchiver.scheduler.url_identity import (
    canonical_frontier_key,
    compact_frontier_duplicate_key,
    frontier_host_partition,
    frontier_url_seen_filter_key,
    frontier_worker_assignment,
    mercator_host_locality_key,
    surt_canonical_key,
)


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
