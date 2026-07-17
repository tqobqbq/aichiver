from __future__ import annotations

import hashlib

from webarchiver.scheduler.url_identity import canonical_frontier_key, frontier_url_seen_filter_key, mercator_host_locality_key, surt_canonical_key




def test_surt_canonical_key_uses_archive_lookup_rules_without_overwriting_frontier_identity() -> None:
    key = surt_canonical_key(
        "https://例え.テスト:8443/Path/Index.html?"
        "PHPSESSID=drop&utm_source=x&b=2&a=1&id=keep#fragment"
    )

    assert key == "xn--zckzah,xn--r8jz45g:8443)/Path/Index.html?a=1&b=2&id=keep"
    assert canonical_frontier_key("https://例え.テスト:8443/Path/Index.html?id=keep") == (
        "https://例え.テスト:8443/Path/Index.html?id=keep"
    )


def test_canonical_frontier_key_preserves_ipv6_brackets() -> None:
    assert canonical_frontier_key("https://[2001:4860:4860::8888]:8443/path") == (
        "https://[2001:4860:4860::8888]:8443/path"
    )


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
