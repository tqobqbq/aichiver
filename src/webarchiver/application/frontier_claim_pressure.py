from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Any


def profile(
    *,
    candidate_profiles: list[dict[str, object]],
    limit: int,
    shard_id: int | None,
    ready_at_lte: datetime,
    sample_truncated: bool,
    claim_order_policy: dict[str, object],
    worker_shard_filter_evidence: dict[str, object] | None = None,
) -> dict[str, object]:
    claimability_counts = Counter(str(item["claimability"]) for item in candidate_profiles)
    reason_counts = Counter(str(item["reason"]) for item in candidate_profiles if item.get("reason") is not None)
    first_claimable_position = next(
        (
            index
            for index, item in enumerate(candidate_profiles, start=1)
            if item["claimability"] == "claimable"
        ),
        None,
    )
    payload = {
        "profile": "solid-queue-pgmq-inspired-frontier-ready-queue-claim-pressure-profile-v1",
        "source": "frontier_ready_queue",
        "limit": limit,
        "shard_id": shard_id,
        "ready_at_lte": ready_at_lte.isoformat(),
        "sampled_count": len(candidate_profiles),
        "sample_truncated": sample_truncated,
        "claim_order_policy": claim_order_policy,
        "claimability_counts": dict(sorted(claimability_counts.items())),
        "reason_counts": dict(sorted(reason_counts.items())),
        "single_row_dequeue_readiness": single_row_dequeue_readiness(candidate_profiles),
        "candidate_profiles": candidate_profiles,
        "limitations": limitations(),
    }
    if worker_shard_filter_evidence is not None:
        payload["worker_shard_filter_evidence"] = worker_shard_filter_evidence
    return payload


def empty_profile(
    *,
    limit: int,
    shard_id: int | None,
    ready_at_lte: datetime,
    claim_order_policy: dict[str, object],
    worker_shard_filter_evidence: dict[str, object] | None = None,
) -> dict[str, object]:
    return profile(
        candidate_profiles=[],
        limit=limit,
        shard_id=shard_id,
        ready_at_lte=ready_at_lte,
        sample_truncated=False,
        claim_order_policy=claim_order_policy,
        worker_shard_filter_evidence=worker_shard_filter_evidence,
    )


def candidate_profile(
    ready_row: Any,
    *,
    claimability: str,
    reason: str | None,
) -> dict[str, object]:
    return {
        "ready_queue_id": ready_row.id,
        "url_id": ready_row.url_id,
        "shard_id": ready_row.shard_id,
        "ready_bucket": ready_row.ready_bucket,
        "ready_at": ready_row.ready_at.isoformat() if ready_row.ready_at else None,
        "crawl_status": ready_row.crawl_status,
        "priority_score": ready_row.priority_score,
        "topic_score_bucket": int(getattr(ready_row, "topic_score_bucket", 0) or 0),
        "branch_yield_score": int(getattr(ready_row, "branch_yield_score", 0) or 0),
        "claimability": claimability,
        "reason": reason,
    }


def single_row_dequeue_readiness(candidate_profiles: list[dict[str, object]]) -> dict[str, object]:
    first_claimable_position = next(
        (
            index
            for index, item in enumerate(candidate_profiles, start=1)
            if item["claimability"] == "claimable"
        ),
        None,
    )
    return {
        "profile": "solid-queue-pgmq-inspired-ready-queue-single-row-dequeue-readiness-v1",
        "top_candidate_claimable": bool(candidate_profiles and candidate_profiles[0]["claimability"] == "claimable"),
        "claimable_within_sample": first_claimable_position is not None,
        "first_claimable_position": first_claimable_position,
        "would_single_row_dequeue_stall_on_top_candidate": bool(
            candidate_profiles
            and candidate_profiles[0]["claimability"] != "claimable"
            and first_claimable_position is not None
        ),
        "bounded_scan_required_to_find_first_claimable": bool(
            first_claimable_position is not None and first_claimable_position > 1
        ),
    }


def validate_limit(*, limit: int, shard_id: int | None) -> None:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")
    if limit > 1000:
        raise ValueError("limit must be <= 1000")
    if shard_id is not None and (isinstance(shard_id, bool) or shard_id < 0):
        raise ValueError("shard_id must be >= 0")


def limitations() -> list[str]:
    return [
        "read_only_pressure_profile",
        "bounded_ready_rows_only",
        "not_live_claim",
        "not_row_lock",
        "not_queue_mutation",
        "not_single_sql_dequeue_update",
        "raw_urls_not_returned",
    ]
