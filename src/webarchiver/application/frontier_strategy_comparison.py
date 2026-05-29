from __future__ import annotations

from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY


METRIC_WEIGHTS = {
    "topic_hit_rate": 0.4,
    "capture_success_rate": 0.3,
    "discovery_hit_rate": 0.2,
    "low_noise_search_index_hit_rate": 0.1,
}


def normalized_candidates(candidates: list[dict[str, object]]) -> list[dict[str, object]]:
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("strategy comparison candidates must be a non-empty list")
    if len(candidates) > 20:
        raise ValueError("strategy comparison candidates must contain at most 20 items")

    normalized: list[dict[str, object]] = []
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, dict):
            raise ValueError("strategy comparison candidate must be an object")
        descriptor = candidate.get("descriptor", candidate.get("descriptor_json", {}))
        if descriptor is not None and not isinstance(descriptor, dict):
            raise ValueError("strategy comparison candidate descriptor must be an object")
        normalized.append(
            {
                "descriptor_json": descriptor if isinstance(descriptor, dict) else {},
                "name": str(candidate.get("name") or DEFAULT_FRONTIER_STRATEGY.name),
                "version": str(candidate.get("version") or f"candidate-{index + 1}"),
            }
        )
    return normalized


def comparison_profile(scorecards: list[dict[str, object]]) -> dict[str, object]:
    items: list[dict[str, object]] = []
    for scorecard in scorecards:
        item = dict(scorecard)
        item["comparison_score"] = comparison_score(scorecard)
        items.append(item)

    items.sort(
        key=lambda item: (
            0 if item.get("eligible_for_activation") else 1,
            -float(item.get("comparison_score") or 0.0),
            str((item.get("strategy") or {}).get("version") if isinstance(item.get("strategy"), dict) else ""),
        )
    )
    for rank, item in enumerate(items, start=1):
        item["comparison_rank"] = rank
    recommended = next((item["strategy"] for item in items if item.get("eligible_for_activation")), None)
    return {
        "profile": "frontier-strategy-comparison-v1",
        "compared_count": len(items),
        "ranking_basis": {
            "eligible_first": True,
            "metric_weights": dict(METRIC_WEIGHTS),
        },
        "recommended_strategy": recommended,
        "items": items,
    }


def comparison_score(scorecard: dict[str, object]) -> float:
    metrics = scorecard.get("metrics")
    if not isinstance(metrics, dict):
        return 0.0
    weighted = sum(float(metrics.get(metric) or 0.0) * weight for metric, weight in METRIC_WEIGHTS.items())
    return round(weighted, 4)
