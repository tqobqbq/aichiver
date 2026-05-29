from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import Any

from webarchiver.scheduler.url_identity import (
    canonical_frontier_hash,
    canonical_frontier_key,
    mercator_host_locality_key,
)


PROFILE = "nutch-inspired-frontier-generate-readiness-profile-v1"


def readiness_profile(
    projected: list[Any],
    *,
    limit: int,
    projection_truncated: bool,
    top_n: int,
    min_topic_score: int | None,
    now: datetime,
) -> dict[str, object]:
    status_counts: Counter[str] = Counter(str(getattr(item, "status", None) or "unknown") for item in projected)
    skip_reason_counts: Counter[str] = Counter()
    eligible_candidates: list[Any] = []
    for item in projected:
        skip_reason = _skip_reason(
            item,
            now=now,
            min_topic_score=min_topic_score,
        )
        if skip_reason is None:
            eligible_candidates.append(item)
        else:
            skip_reason_counts[skip_reason] += 1

    fetchlist_candidates = eligible_candidates[:top_n]
    topic_scores = [int(getattr(item, "topic_hit_score", 0) or 0) for item in eligible_candidates]
    priorities = [int(getattr(getattr(item, "hints", None), "priority_hint", 0) or 0) for item in eligible_candidates]
    return {
        "profile": PROFILE,
        "source": "runtime_frontier_projection",
        "input_limit": limit,
        "input_count": len(projected),
        "input_truncated": projection_truncated,
        "top_n": top_n,
        "min_topic_score": min_topic_score,
        "eligible_candidate_count": len(eligible_candidates),
        "fetchlist_candidate_count": len(fetchlist_candidates),
        "fetchlist_truncated": len(eligible_candidates) > top_n,
        "status_counts": dict(sorted(status_counts.items())),
        "skip_reason_counts": dict(sorted(skip_reason_counts.items())),
        "candidate_score_summary": {
            "max_topic_score": max(topic_scores) if topic_scores else None,
            "min_topic_score": min(topic_scores) if topic_scores else None,
            "max_priority_score": max(priorities) if priorities else None,
            "min_priority_score": min(priorities) if priorities else None,
        },
        "fetchlist_candidates": [
            _serialize_candidate(item, rank=rank)
            for rank, item in enumerate(fetchlist_candidates, start=1)
        ],
        "generate_policy": {
            "reference": "apache_nutch_generate_due_fetchlist_topn",
            "eligible_statuses": ["queued", "retry", "revisit"],
            "due_rule": "next_eligible_at_is_null_or_not_future",
            "ranking_source": "active_frontier_strategy_projection_order",
            "raw_urls_returned": False,
        },
        "limitations": [
            "compact_profile_only",
            "bounded_projection_only",
            "not_nutch_crawldb_segment_generator",
            "not_full_frontier_queue",
            "not_live_claim",
            "not_fetch_segment_writer",
            "raw_urls_not_returned",
        ],
    }


def _skip_reason(
    item: Any,
    *,
    now: datetime,
    min_topic_score: int | None,
) -> str | None:
    status = str(getattr(item, "status", None) or "unknown")
    if status not in {"queued", "retry", "revisit"}:
        return f"status_{status}"
    next_eligible_at = getattr(item, "next_eligible_at", None)
    if isinstance(next_eligible_at, datetime) and _aware_datetime(next_eligible_at) > _aware_datetime(now):
        return "future_next_eligible_at"
    if not bool(getattr(item, "eligible_by_domain", False)):
        return "domain_not_eligible"
    suppression_hint = getattr(getattr(item, "hints", None), "suppression_hint", None)
    if suppression_hint is not None:
        normalized = str(suppression_hint).strip().replace("-", "_") or "unknown"
        return f"suppression_{normalized}"
    if min_topic_score is not None and int(getattr(item, "topic_hit_score", 0) or 0) < min_topic_score:
        return "below_min_topic_score"
    return None


def _serialize_candidate(item: Any, *, rank: int) -> dict[str, object]:
    url = getattr(item, "url", None)
    original_url = str(getattr(url, "original_url", "") or "")
    hints = getattr(item, "hints", None)
    next_eligible_at = getattr(item, "next_eligible_at", None)
    return {
        "rank": rank,
        "frontier_id": getattr(item, "frontier_id", None),
        "url_id": getattr(url, "id", None),
        "canonical_hash_prefix": canonical_frontier_hash(canonical_frontier_key(original_url))[:16],
        "host_hash_prefix": mercator_host_locality_key(original_url)["host_hash_prefix"],
        "status": getattr(item, "status", None),
        "priority_score": getattr(hints, "priority_hint", None),
        "topic_score": int(getattr(item, "topic_hit_score", 0) or 0),
        "uncertainty_score": int(getattr(item, "topic_uncertainty_score", 100) or 100),
        "branch_yield_adjustment": int(getattr(item, "branch_yield_adjustment", 0) or 0),
        "should_render": bool(getattr(hints, "should_render_hint", False)),
        "next_eligible_at": next_eligible_at.isoformat() if isinstance(next_eligible_at, datetime) else None,
    }


def _aware_datetime(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value
