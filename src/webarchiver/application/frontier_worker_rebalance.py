from __future__ import annotations

from typing import Any

from webarchiver.scheduler.url_identity import frontier_worker_rebalance_plan as build_frontier_worker_rebalance_plan


def validate_limit(limit: int) -> None:
    if isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be >= 1")


def rebalance_plan(
    projected: list[Any],
    *,
    limit: int,
    truncated: bool,
    current_worker_ids: list[str],
    next_worker_ids: list[str],
    current_ring_version: str,
    next_ring_version: str,
    replica_count: int,
) -> dict[str, object]:
    plan = build_frontier_worker_rebalance_plan(
        [str(getattr(getattr(item, "url", None), "original_url", "") or "") for item in projected],
        current_worker_ids=current_worker_ids,
        next_worker_ids=next_worker_ids,
        current_ring_version=current_ring_version,
        next_ring_version=next_ring_version,
        replica_count=replica_count,
    )
    plan["source"] = "runtime_frontier_projection"
    plan["planner_source"] = "scheduler.url_identity.frontier_worker_rebalance_plan"
    plan["sample_coverage"] = {
        "limit": limit,
        "sampled_projection_fraction": 1.0,
        "truncated": truncated,
    }
    return plan
