from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from webarchiver.application import frontier_scorecard_metrics
from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY, FrontierStrategyDescriptor
from webarchiver.scheduler.url_identity import canonical_frontier_key


def attempt_shadow_replay(
    attempts: list[Any],
    *,
    candidate_descriptor: FrontierStrategyDescriptor,
    policy: dict[str, object],
) -> dict[str, object]:
    if policy.get("comparison_mode") != "shadow-replay":
        return {
            "status": "not_applicable",
            "comparison_mode": policy.get("comparison_mode"),
            "reason": "comparison_mode_not_shadow_replay",
        }
    baseline_strategy_version = str(policy.get("baseline_strategy_version") or DEFAULT_FRONTIER_STRATEGY.version)
    if baseline_strategy_version != DEFAULT_FRONTIER_STRATEGY.version:
        return {
            "status": "not_applicable",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": baseline_strategy_version,
            "supported_baseline_strategy_version": DEFAULT_FRONTIER_STRATEGY.version,
            "reason": "unsupported_baseline_strategy_version",
        }

    evaluated: list[tuple[int, int]] = []
    skipped = 0
    for attempt in attempts:
        if not _attempt_shadow_replay_eligible(attempt):
            skipped += 1
            continue
        baseline_score = _attempt_strategy_shadow_score(
            attempt,
            ranking_factors=DEFAULT_FRONTIER_STRATEGY.ranking_factors,
        )
        candidate_score = _attempt_strategy_shadow_score(
            attempt,
            ranking_factors=candidate_descriptor.ranking_factors,
        )
        evaluated.append((baseline_score, candidate_score))

    deltas = [candidate - baseline for baseline, candidate in evaluated]
    return {
        "status": "available" if evaluated else "insufficient_evidence",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": baseline_strategy_version,
        "candidate_strategy_version": candidate_descriptor.version,
        "source": str(policy.get("source") or "historical_frontier_attempts"),
        "evaluated_attempts": len(evaluated),
        "skipped_attempts": skipped,
        "improved_attempts": sum(1 for delta in deltas if delta > 0),
        "regressed_attempts": sum(1 for delta in deltas if delta < 0),
        "unchanged_attempts": sum(1 for delta in deltas if delta == 0),
        "mean_baseline_score": frontier_scorecard_metrics.mean([baseline for baseline, _candidate in evaluated]),
        "mean_candidate_score": frontier_scorecard_metrics.mean([candidate for _baseline, candidate in evaluated]),
        "mean_score_delta": frontier_scorecard_metrics.mean(deltas),
        "limitations": [
            "selected_attempt_only",
            "no_full_candidate_set_replay",
            "no_fetch_side_effect_replay",
        ],
    }


def candidate_snapshot_replay(
    decision_audits: list[Any],
    *,
    candidate_descriptor: FrontierStrategyDescriptor,
    policy: dict[str, object],
) -> dict[str, object]:
    if policy.get("comparison_mode") != "shadow-replay":
        return {
            "status": "not_applicable",
            "comparison_mode": policy.get("comparison_mode"),
            "reason": "comparison_mode_not_shadow_replay",
        }
    baseline_strategy_version = str(policy.get("baseline_strategy_version") or DEFAULT_FRONTIER_STRATEGY.version)
    if baseline_strategy_version != DEFAULT_FRONTIER_STRATEGY.version:
        return {
            "status": "not_applicable",
            "comparison_mode": "shadow-replay",
            "baseline_strategy_version": baseline_strategy_version,
            "supported_baseline_strategy_version": DEFAULT_FRONTIER_STRATEGY.version,
            "reason": "unsupported_baseline_strategy_version",
        }

    evaluated: list[dict[str, object]] = []
    skipped = 0
    skipped_reasons: dict[str, int] = {}
    truncated_snapshots = 0
    total_decisions = len(decision_audits)
    for audit in decision_audits:
        decision_json = audit.decision_json if isinstance(getattr(audit, "decision_json", None), dict) else {}
        snapshot = decision_json.get("candidate_snapshot")
        if not isinstance(snapshot, dict):
            skipped += 1
            _increment_counter(skipped_reasons, "missing_candidate_snapshot")
            continue
        if _candidate_snapshot_truncated(snapshot):
            truncated_snapshots += 1
        selected_url = _decision_audit_selected_url(audit, decision_json)
        if selected_url is None:
            skipped += 1
            _increment_counter(skipped_reasons, "missing_selected_url")
            continue
        if not _candidate_snapshot_url_fetchable(selected_url):
            skipped += 1
            _increment_counter(skipped_reasons, "non_fetchable_selected_url")
            continue
        items = snapshot.get("items")
        if not isinstance(items, list) or not items:
            skipped += 1
            _increment_counter(skipped_reasons, "empty_candidate_snapshot")
            continue
        if any(not isinstance(item, dict) for item in items):
            skipped += 1
            _increment_counter(skipped_reasons, "malformed_candidate_snapshot_items")
            continue
        candidates = [item for item in items if isinstance(item, dict)]
        if not candidates:
            skipped += 1
            _increment_counter(skipped_reasons, "empty_candidate_snapshot")
            continue

        baseline_selected = _top_candidate_snapshot_item(
            candidates,
            ranking_factors=DEFAULT_FRONTIER_STRATEGY.ranking_factors,
        )
        candidate_selected = _top_candidate_snapshot_item(
            candidates,
            ranking_factors=candidate_descriptor.ranking_factors,
        )
        if baseline_selected is None or candidate_selected is None:
            skipped += 1
            _increment_counter(skipped_reasons, "no_selectable_candidate_snapshot_items")
            continue

        baseline_url = _candidate_snapshot_item_url(baseline_selected)
        candidate_url = _candidate_snapshot_item_url(candidate_selected)
        evaluated.append(
            {
                "selected_url": selected_url,
                "baseline_url": baseline_url,
                "candidate_url": candidate_url,
                "selected_url_key": _candidate_snapshot_url_comparison_key(selected_url),
                "baseline_url_key": _candidate_snapshot_url_comparison_key(baseline_url),
                "candidate_url_key": _candidate_snapshot_url_comparison_key(candidate_url),
                "baseline_score": _candidate_snapshot_shadow_score(
                    baseline_selected,
                    ranking_factors=DEFAULT_FRONTIER_STRATEGY.ranking_factors,
                ),
                "candidate_score": _candidate_snapshot_shadow_score(
                    candidate_selected,
                    ranking_factors=candidate_descriptor.ranking_factors,
                ),
            }
        )

    evaluated_decisions = len(evaluated)
    baseline_selected_url_changes = sum(
        1
        for item in evaluated
        if item["selected_url_key"] is not None and item["baseline_url_key"] != item["selected_url_key"]
    )
    candidate_selected_url_changes = sum(
        1
        for item in evaluated
        if item["selected_url_key"] is not None and item["candidate_url_key"] != item["selected_url_key"]
    )
    changed_decisions = sum(1 for item in evaluated if item["baseline_url_key"] != item["candidate_url_key"])
    unchanged_decisions = sum(1 for item in evaluated if item["baseline_url_key"] == item["candidate_url_key"])

    return {
        "status": "available" if evaluated else "insufficient_evidence",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": baseline_strategy_version,
        "candidate_strategy_version": candidate_descriptor.version,
        "source": "frontier_attempts.result_json.frontier_decision_audit.candidate_snapshot",
        "total_decisions": total_decisions,
        "evaluated_decisions": evaluated_decisions,
        "skipped_decisions": skipped,
        "replay_coverage_rate": frontier_scorecard_metrics.rate(evaluated_decisions, total_decisions),
        "skipped_decision_rate": frontier_scorecard_metrics.rate(skipped, total_decisions),
        "skipped_reasons": skipped_reasons,
        "truncated_snapshots": truncated_snapshots,
        "truncated_snapshot_rate": frontier_scorecard_metrics.rate(truncated_snapshots, total_decisions),
        "baseline_selected_url_changes": baseline_selected_url_changes,
        "baseline_selected_url_change_rate": frontier_scorecard_metrics.rate(
            baseline_selected_url_changes,
            evaluated_decisions,
        ),
        "candidate_selected_url_changes": candidate_selected_url_changes,
        "candidate_selected_url_change_rate": frontier_scorecard_metrics.rate(
            candidate_selected_url_changes,
            evaluated_decisions,
        ),
        "changed_decisions": changed_decisions,
        "changed_decision_rate": frontier_scorecard_metrics.rate(changed_decisions, evaluated_decisions),
        "unchanged_decisions": unchanged_decisions,
        "unchanged_decision_rate": frontier_scorecard_metrics.rate(unchanged_decisions, evaluated_decisions),
        "mean_baseline_top_score": frontier_scorecard_metrics.mean(
            [int(item["baseline_score"]) for item in evaluated]
        ),
        "mean_candidate_top_score": frontier_scorecard_metrics.mean(
            [int(item["candidate_score"]) for item in evaluated]
        ),
        "mean_top_score_delta": frontier_scorecard_metrics.mean(
            [int(item["candidate_score"]) - int(item["baseline_score"]) for item in evaluated]
        ),
        "limitations": [
            "bounded_candidate_snapshot_only",
            "no_full_candidate_set_replay",
            "no_fetch_side_effect_replay",
        ],
    }


def _attempt_shadow_replay_eligible(attempt: Any) -> bool:
    if getattr(attempt, "status", None) not in {"captured", "failed", "trial_failed", "trial_captured"}:
        return False
    snapshot = getattr(attempt, "host_budget_snapshot_json", None)
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    return snapshot.get("eligible_by_domain") is not False


def _attempt_strategy_shadow_score(
    attempt: Any,
    *,
    ranking_factors: tuple[str, ...],
) -> int:
    score = 0
    snapshot = getattr(attempt, "host_budget_snapshot_json", None)
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    for factor in ranking_factors:
        if factor == "domain_eligibility":
            score += 0 if snapshot.get("eligible_by_domain") is not False else -1000
        elif factor == "suppression":
            score += -1000 if _attempt_duplicate_suppressed(attempt) else 0
        elif factor == "topic_score":
            score += int(getattr(attempt, "selected_topic_score", None) or 0)
        elif factor == "branch_yield_adjustment":
            score += _attempt_shadow_branch_yield_adjustment(snapshot)
        elif factor == "uncertainty":
            score += int(getattr(attempt, "selected_uncertainty_score", None) or 0)
        elif factor == "path_priority":
            score += int(getattr(attempt, "selected_priority", None) or 0)
        elif factor == "render_hint":
            score += 1 if _attempt_shadow_render_hint(attempt) else 0
    return score


def _attempt_duplicate_suppressed(attempt: Any) -> bool:
    result = getattr(attempt, "result_json", None)
    result = result if isinstance(result, dict) else {}
    return result.get("duplicate_of_frontier_id") is not None


def _attempt_shadow_branch_yield_adjustment(snapshot: dict[str, object]) -> int:
    raw = snapshot.get("rolling_yield_score")
    if raw is None:
        return 0
    try:
        return max(-10, min(10, round(int(raw) / 8)))
    except (TypeError, ValueError):
        return 0


def _attempt_shadow_render_hint(attempt: Any) -> bool:
    result = getattr(attempt, "result_json", None)
    result = result if isinstance(result, dict) else {}
    rendering_evidence = result.get("rendering_policy_evidence")
    if not isinstance(rendering_evidence, dict):
        return False
    return rendering_evidence.get("should_render") is True


def _decision_audit_selected_url(audit: Any, decision_json: dict[str, object]) -> str | None:
    selected = decision_json.get("selected")
    if isinstance(selected, dict):
        selected_url = selected.get("url")
        if isinstance(selected_url, str) and selected_url.strip():
            return selected_url.strip()
    selected_url = getattr(audit, "selected_url", None)
    return selected_url.strip() if isinstance(selected_url, str) and selected_url.strip() else None


def _top_candidate_snapshot_item(
    items: list[dict[str, object]],
    *,
    ranking_factors: tuple[str, ...],
) -> dict[str, object] | None:
    eligible_items = [item for item in items if _candidate_snapshot_item_selectable(item)]
    if not eligible_items:
        return None
    return max(
        eligible_items,
        key=lambda item: (
            _candidate_snapshot_ranking_key(item, ranking_factors=ranking_factors),
            -_candidate_snapshot_item_tiebreaker(item),
        ),
    )


def _candidate_snapshot_item_selectable(item: dict[str, object]) -> bool:
    url = _candidate_snapshot_item_url(item)
    status = _candidate_snapshot_item_status(item)
    suppression_hint = _candidate_snapshot_item_suppression_hint(item)
    next_eligible_at = _candidate_snapshot_item_next_eligible_at(item)
    eligible_by_domain = _candidate_snapshot_item_eligible_by_domain(item)
    return (
        _candidate_snapshot_url_fetchable(url)
        and status in {"queued", "retry", "revisit"}
        and suppression_hint is None
        and next_eligible_at is None
        and eligible_by_domain is not False
    )


def _candidate_snapshot_item_url(item: dict[str, object]) -> str | None:
    raw = item.get("url")
    if not isinstance(raw, str):
        return None
    normalized = raw.strip()
    return normalized or None


def _candidate_snapshot_url_fetchable(url: str | None) -> bool:
    if not isinstance(url, str) or not url.strip():
        return False
    try:
        parts = urlsplit(url.strip())
        hostname = parts.hostname
        _ = parts.port
    except ValueError:
        return False
    return parts.scheme in {"http", "https"} and bool(hostname)


def _candidate_snapshot_url_comparison_key(url: str | None) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    normalized = url.strip()
    try:
        return canonical_frontier_key(normalized)
    except ValueError:
        return normalized


def _candidate_snapshot_truncated(snapshot: dict[str, object]) -> bool:
    raw = snapshot.get("truncated")
    if raw is True:
        return True
    if isinstance(raw, str):
        return raw.strip().lower() == "true"
    return False


def _candidate_snapshot_item_status(item: dict[str, object]) -> str:
    raw = item.get("status")
    return raw.strip().lower() if isinstance(raw, str) else ""


def _candidate_snapshot_item_suppression_hint(item: dict[str, object]) -> object | None:
    raw = item.get("suppression_hint")
    if raw is False:
        return None
    if isinstance(raw, (int, float)) and raw == 0:
        return None
    if isinstance(raw, str):
        normalized = raw.strip()
        if normalized.lower() in {"false", "0"}:
            return None
        return normalized or None
    return raw


def _candidate_snapshot_item_next_eligible_at(item: dict[str, object]) -> object | None:
    raw = item.get("next_eligible_at")
    if raw is False:
        return None
    if isinstance(raw, (int, float)) and raw == 0:
        return None
    if isinstance(raw, str):
        normalized = raw.strip()
        if normalized.lower() in {"false", "0"}:
            return None
        return normalized or None
    return raw


def _candidate_snapshot_item_eligible_by_domain(item: dict[str, object]) -> bool | None:
    raw = item.get("eligible_by_domain")
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and raw == 0:
        return False
    if isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized in {"false", "0"}:
            return False
        if normalized == "true":
            return True
    return None


def _candidate_snapshot_shadow_score(
    item: dict[str, object],
    *,
    ranking_factors: tuple[str, ...],
) -> int:
    score = 0
    status = _candidate_snapshot_item_status(item)
    for factor in ranking_factors:
        if factor == "domain_eligibility":
            score += 0 if status != "blocked" else -1000
        elif factor == "suppression":
            score += -1000 if _candidate_snapshot_item_suppression_hint(item) is not None else 0
        elif factor == "topic_score":
            score += _candidate_snapshot_numeric_factor(item, "topic_hit_score")
        elif factor == "branch_yield_adjustment":
            score += _candidate_snapshot_numeric_factor(item, "branch_yield_adjustment")
        elif factor == "uncertainty":
            score += _candidate_snapshot_numeric_factor(item, "topic_uncertainty_score")
        elif factor == "path_priority":
            score += _candidate_snapshot_numeric_factor(item, "suggested_priority")
        elif factor == "render_hint":
            score += 1 if item.get("should_render") is True else 0
    return score


def _candidate_snapshot_ranking_key(
    item: dict[str, object],
    *,
    ranking_factors: tuple[str, ...],
) -> tuple[int, ...]:
    return tuple(
        _candidate_snapshot_ranking_factor_value(item, factor, ranking_factors)
        for factor in ranking_factors
        if factor not in {"domain_eligibility", "suppression"}
    )


def _candidate_snapshot_ranking_factor_value(
    item: dict[str, object],
    factor: str,
    ranking_factors: tuple[str, ...],
) -> int:
    if factor == "topic_score":
        score = _candidate_snapshot_numeric_factor(item, "topic_hit_score")
        if "branch_yield_adjustment" in ranking_factors:
            score += _candidate_snapshot_numeric_factor(item, "branch_yield_adjustment")
        return score
    if factor == "branch_yield_adjustment":
        if "topic_score" in ranking_factors:
            return 0
        return _candidate_snapshot_numeric_factor(item, "branch_yield_adjustment")
    if factor == "uncertainty":
        return _candidate_snapshot_numeric_factor(item, "topic_uncertainty_score")
    if factor == "path_priority":
        return _candidate_snapshot_numeric_factor(item, "suggested_priority")
    if factor == "render_hint":
        return int(item.get("should_render") is True)
    return 0


def _candidate_snapshot_numeric_factor(item: dict[str, object], key: str) -> int:
    raw = item.get(key)
    if isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if raw.is_integer() else 0
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return 0
    return _int_or_default(raw, 0)


def _candidate_snapshot_item_tiebreaker(item: dict[str, object]) -> int:
    for key in ("frontier_id", "url_id"):
        value = _candidate_snapshot_item_positive_int(item, key)
        if value is not None:
            return value
    return 0


def _candidate_snapshot_item_positive_int(item: dict[str, object], key: str) -> int | None:
    raw = item.get(key)
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, float):
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _increment_counter(counter: dict[str, int], key: str) -> None:
    counter[key] = counter.get(key, 0) + 1
