from __future__ import annotations

from typing import Any


PROFILE = "datasketches-inspired-frontier-cardinality-observation-profile-v1"


def observation_profile(
    projected: list[Any],
    *,
    limit: int,
    truncated: bool,
) -> dict[str, object]:
    status_counts: dict[str, int] = {}
    topic_score_bucket_counts: dict[str, int] = {}
    full_domains: set[str] = set()
    apex_domains: set[str] = set()
    host_queues: set[str] = set()
    for item in projected:
        status = str(getattr(item, "status", None) or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
        bucket = _topic_score_bucket(getattr(item, "topic_hit_score", 0))
        topic_score_bucket_counts[bucket] = topic_score_bucket_counts.get(bucket, 0) + 1
        apex_domain = getattr(item, "apex_domain", None)
        full_domains.add(_full_domain_identity(getattr(item, "full_domain", None), apex_domain))
        apex_domains.add(str(getattr(apex_domain, "apex_hostname", "") or "unknown"))
        host_queues.add(str(getattr(apex_domain, "apex_hostname", "") or "unknown"))

    return {
        "profile": PROFILE,
        "source": "runtime_frontier_projection",
        "projected_url_count": len(projected),
        "observed_full_domain_count": len(full_domains),
        "observed_apex_domain_count": len(apex_domains),
        "observed_host_queue_count": len(host_queues),
        "status_counts": dict(sorted(status_counts.items())),
        "topic_score_bucket_counts": dict(sorted(topic_score_bucket_counts.items())),
        "sketch_candidate_dimensions": ["url_id", "full_domain", "apex_domain", "host_queue", "topic_score_bucket"],
        "cardinality_plan_hint": {
            "sketch_family": "hll",
            "mergeable": True,
            "default_relative_standard_error": 0.01,
            "counter_scope": "per_shard_dimension",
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
            "not_runtime_hll_counter",
            "not_url_seen_store",
            "raw_urls_not_returned",
        ],
    }


def _topic_score_bucket(value: object) -> str:
    if isinstance(value, bool):
        score = 0
    elif isinstance(value, int):
        score = max(0, min(100, value))
    else:
        score = 0
    if score < 25:
        return "0-24"
    if score < 50:
        return "25-49"
    if score < 75:
        return "50-74"
    return "75-100"


def _full_domain_identity(full_domain: object, apex_domain: object) -> str:
    apex = str(getattr(apex_domain, "apex_hostname", "") or "unknown")
    subdomain = getattr(full_domain, "subdomain", None)
    subdomain_text = str(subdomain).strip() if subdomain is not None else ""
    if subdomain_text:
        return f"{subdomain_text}.{apex}"
    return apex
