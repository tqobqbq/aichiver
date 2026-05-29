from __future__ import annotations

import math
from collections import Counter
from typing import Any

from webarchiver.scheduler.url_identity import canonical_frontier_hash, canonical_frontier_key


PROFILE = "redisbloom-rocksdb-inspired-url-seen-observation-profile-v1"


def validate_false_positive_rate(false_positive_rate: float) -> None:
    if isinstance(false_positive_rate, bool) or not 0 < false_positive_rate < 1:
        raise ValueError("false_positive_rate must be greater than 0 and less than 1")


def observation_profile(
    projected: list[Any],
    *,
    limit: int,
    truncated: bool,
    false_positive_rate: float,
) -> dict[str, object]:
    status_counts: Counter[str] = Counter()
    clusters: dict[str, dict[str, object]] = {}
    for item in projected:
        status = str(getattr(item, "status", None) or "unknown")
        status_counts[status] += 1
        url = getattr(item, "url", None)
        canonical_key = getattr(item, "canonical_key", None) or canonical_frontier_key(
            str(getattr(url, "original_url", "") or "")
        )
        canonical_hash_prefix = canonical_frontier_hash(canonical_key)[:16]
        cluster = clusters.setdefault(
            canonical_key,
            {
                "canonical_hash_prefix": canonical_hash_prefix,
                "frontier_ids": [],
                "status_counts": Counter(),
            },
        )
        frontier_ids = cluster["frontier_ids"]
        if isinstance(frontier_ids, list):
            frontier_ids.append(getattr(item, "frontier_id", None))
        cluster_status_counts = cluster["status_counts"]
        if isinstance(cluster_status_counts, Counter):
            cluster_status_counts[status] += 1

    duplicate_clusters = [
        cluster
        for cluster in clusters.values()
        if isinstance(cluster.get("frontier_ids"), list) and len(cluster["frontier_ids"]) > 1
    ]
    duplicate_clusters.sort(
        key=lambda cluster: (
            -(len(cluster["frontier_ids"]) if isinstance(cluster.get("frontier_ids"), list) else 0),
            str(cluster.get("canonical_hash_prefix") or ""),
        )
    )
    top_duplicate_cluster_limit = 10
    top_duplicate_clusters: list[dict[str, object]] = []
    for cluster in duplicate_clusters[:top_duplicate_cluster_limit]:
        frontier_ids = cluster["frontier_ids"] if isinstance(cluster.get("frontier_ids"), list) else []
        cluster_status_counts = (
            cluster["status_counts"] if isinstance(cluster.get("status_counts"), Counter) else Counter()
        )
        item_count = len(frontier_ids)
        top_duplicate_clusters.append(
            {
                "canonical_hash_prefix": cluster["canonical_hash_prefix"],
                "item_count": item_count,
                "duplicate_item_count": max(0, item_count - 1),
                "kept_frontier_id": min(frontier_ids) if frontier_ids else None,
                "status_counts": dict(sorted(cluster_status_counts.items())),
            }
        )

    observed_canonical_key_count = len(clusters)
    canonical_duplicate_url_count = sum(max(0, len(cluster["frontier_ids"]) - 1) for cluster in duplicate_clusters)
    return {
        "profile": PROFILE,
        "source": "runtime_frontier_projection",
        "membership_model": "probabilistic_approximate_membership",
        "projected_url_count": len(projected),
        "observed_canonical_key_count": observed_canonical_key_count,
        "canonical_duplicate_url_count": canonical_duplicate_url_count,
        "observed_duplicate_rate": round(canonical_duplicate_url_count / len(projected), 3) if projected else 0.0,
        "status_counts": dict(sorted(status_counts.items())),
        "false_positive_budget": {
            "false_positive_rate": false_positive_rate,
            "expected_false_positive_count_for_sample": math.ceil(observed_canonical_key_count * false_positive_rate),
            "budget_scope": "observed_canonical_key_count",
        },
        "top_duplicate_clusters": top_duplicate_clusters,
        "top_duplicate_cluster_limit": top_duplicate_cluster_limit,
        "top_duplicate_cluster_count": len(top_duplicate_clusters),
        "top_duplicate_cluster_truncated": len(duplicate_clusters) > top_duplicate_cluster_limit,
        "seen_filter_plan_hint": {
            "key_source": "scheduler.url_identity.canonical_frontier_key",
            "hash_algorithm": "sha256",
            "default_false_positive_rate": 0.01,
            "storage_candidates": ["RedisBloom Bloom filter", "RocksDB Bloom filter"],
        },
        "sample_coverage": {
            "limit": limit,
            "sampled_projection_fraction": 1.0,
            "truncated": truncated,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_projection_only",
            "not_full_frontier_queue",
            "not_runtime_membership_check",
            "not_url_seen_store",
            "false_positive_possible",
            "raw_urls_not_returned",
        ],
    }
