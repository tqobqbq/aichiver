from __future__ import annotations

from typing import Any

from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION


def serialize_decision_item(item: Any) -> dict[str, object]:
    payload = {
        "frontier_id": item.frontier_id,
        "url_id": item.url.id,
        "url": item.url.original_url,
        "status": item.status,
        "suggested_priority": item.hints.priority_hint,
        "reason": ",".join(item.hints.reason_tags) if item.hints.reason_tags else None,
        "should_render": item.hints.should_render_hint,
        "suppression_hint": item.hints.suppression_hint,
        "consecutive_failures": item.url.consecutive_failures,
        "topic_hit_score": getattr(item, "topic_hit_score", 0),
        "topic_uncertainty_score": getattr(item, "topic_uncertainty_score", 100),
    }
    scorer_version = getattr(item, "scorer_version", TOPIC_LINK_SCORER_VERSION)
    if scorer_version != TOPIC_LINK_SCORER_VERSION:
        payload["scorer_version"] = scorer_version
    canonical_key = getattr(item, "canonical_key", None)
    if canonical_key:
        payload["canonical_key"] = canonical_key
    duplicate_of_frontier_id = getattr(item, "duplicate_of_frontier_id", None)
    if duplicate_of_frontier_id is not None:
        payload["duplicate_of_frontier_id"] = duplicate_of_frontier_id
    return payload


def frontier_counts(items: list[Any]) -> dict[str, int]:
    return {
        "total": len(items),
        "eligible": sum(1 for item in items if is_executable_projection(item)),
        "blocked": sum(1 for item in items if getattr(item, "status", None) == "blocked"),
        "suppressed": sum(1 for item in items if getattr(item, "status", None) == "suppressed"),
    }


def is_executable_projection(item: Any) -> bool:
    return (
        item.eligible_by_domain
        and item.status in {"queued", "retry", "revisit"}
        and item.hints.suppression_hint is None
    )
