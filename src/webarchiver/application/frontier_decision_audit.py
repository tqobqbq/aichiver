from __future__ import annotations

import hashlib
import json
from typing import Any

from webarchiver.application import frontier_projection_summary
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
        "next_eligible_at": item.next_eligible_at.isoformat() if item.next_eligible_at else None,
        "attempt_count": item.attempt_count,
        "topic_hit_score": getattr(item, "topic_hit_score", 0),
        "topic_uncertainty_score": getattr(item, "topic_uncertainty_score", 100),
        "topic_breakdown": getattr(item, "topic_breakdown", None) or {},
        "decision_rule_evidence": decision_rule_evidence(item),
    }
    branch_yield_adjustment = getattr(item, "branch_yield_adjustment", 0)
    if branch_yield_adjustment:
        payload["branch_yield_adjustment"] = branch_yield_adjustment
    scorer_version = getattr(item, "scorer_version", TOPIC_LINK_SCORER_VERSION)
    if scorer_version != TOPIC_LINK_SCORER_VERSION:
        payload["scorer_version"] = scorer_version
    graph_feature_summary = graph_feature_audit_summary(item)
    if graph_feature_summary is not None:
        payload["graph_feature_audit_summary"] = graph_feature_summary
    canonical_key = getattr(item, "canonical_key", None)
    if canonical_key:
        payload["canonical_key"] = canonical_key
    duplicate_of_frontier_id = getattr(item, "duplicate_of_frontier_id", None)
    if duplicate_of_frontier_id is not None:
        payload["duplicate_of_frontier_id"] = duplicate_of_frontier_id
    return payload


def graph_feature_audit_summary(item: Any) -> dict[str, object] | None:
    frontier_state = getattr(item, "frontier_state", None)
    metadata = getattr(frontier_state, "metadata_json", None)
    if not isinstance(metadata, dict):
        return None
    feature_log = metadata.get("topic_feature_log")
    if not isinstance(feature_log, dict):
        return None
    adjustment = feature_log.get("graph_priority_adjustment")
    if not isinstance(adjustment, dict):
        return None
    matched_signals = feature_log.get("matched_signals")
    return {
        "profile": "graphx-inspired-frontier-graph-feature-audit-summary-v1",
        "source": str(adjustment.get("source") or "precomputed_topic_graph_features"),
        "graph_feature_version": str(feature_log.get("graph_feature_version") or "unknown"),
        "target_url_id": _int_or_default(adjustment.get("target_url_id"), 0),
        "in_degree": _int_or_default(adjustment.get("in_degree"), 0),
        "observation_count": _int_or_default(adjustment.get("observation_count"), 0),
        "max_topic_score": _int_or_default(adjustment.get("max_topic_score"), 0),
        "bonus": _int_or_default(adjustment.get("bonus"), 0),
        "cap": _int_or_default(adjustment.get("cap"), 0),
        "matched_graph_signal": isinstance(matched_signals, list) and "graph_inlink_bonus" in matched_signals,
        "raw_url_persisted": False,
        "limitations": ["precomputed_feature_only", "no_live_graph_traversal", "raw_url_not_returned"],
    }


def decision_rule_evidence(item: Any) -> dict[str, object]:
    status = str(getattr(item, "status", None) or "unknown")
    next_eligible_at = item.next_eligible_at.isoformat() if item.next_eligible_at else None
    return {
        "profile": "heritrix-inspired-frontier-decision-rule-evidence-v1",
        "source": "runtime_frontier_projection",
        "final_decision": decision_rule_final_decision(item),
        "rules": [
            {
                "rule": "status",
                "decision": decision_rule_status_decision(status),
                "evidence": {"status": status},
            },
            {
                "rule": "domain_eligibility",
                "decision": "passed" if item.eligible_by_domain else "blocked",
                "evidence": {"eligible_by_domain": item.eligible_by_domain},
            },
            {
                "rule": "suppression",
                "decision": "passed" if item.hints.suppression_hint is None else "suppressed",
                "evidence": {
                    "suppression_hint": item.hints.suppression_hint,
                    "reason_tags": list(item.hints.reason_tags),
                },
            },
            {
                "rule": "time",
                "decision": "passed" if next_eligible_at is None else "waiting",
                "evidence": {"next_eligible_at": next_eligible_at},
            },
        ],
    }


def decision_rule_final_decision(item: Any) -> str:
    if is_executable_projection(item):
        return "scheduler_selectable"
    if item.hints.suppression_hint is not None or item.status == "suppressed":
        return "suppressed"
    if item.status in {"captured", "failed", "retired"}:
        return "terminal"
    if not item.eligible_by_domain or item.next_eligible_at is not None or item.status == "blocked":
        return "blocked"
    return "unknown"


def decision_rule_status_decision(status: str) -> str:
    if status in {"queued", "retry", "revisit"}:
        return "selectable_status"
    if status == "blocked":
        return "blocked_status"
    if status == "suppressed":
        return "suppressed_status"
    if status in {"captured", "failed", "retired"}:
        return "terminal_status"
    return "unknown_status"


def candidate_snapshot(items: list[Any], *, limit: int = 25) -> dict[str, object]:
    snapshot_items = [serialize_decision_item(item) for item in items[:limit]]
    return {
        "profile": "compact-frontier-candidate-snapshot-v1",
        "items": snapshot_items,
        "limit": limit,
        "truncated": len(items) > limit,
    }


def candidate_snapshot_limit(strategy: Any) -> int:
    audit_policy = getattr(strategy, "audit_policy", {})
    limit = _int_or_default(audit_policy.get("candidate_snapshot_limit"), 25)
    max_limit = _int_or_default(audit_policy.get("candidate_snapshot_max_limit"), 100)
    return max(1, min(limit, max_limit))


def logged_feedback_metadata(
    projected: list[Any],
    *,
    selected: Any | None,
    candidate_snapshot_limit: int,
    strategy: Any,
) -> dict[str, object] | None:
    if selected is None:
        return None

    selected_url_id = _int_or_default(getattr(selected.url, "id", None), 0)
    if selected_url_id <= 0:
        return None

    action_items = [item for item in projected if is_executable_projection(item)]
    selected_in_actions = any(
        _int_or_default(getattr(item.url, "id", None), 0) == selected_url_id for item in action_items
    )
    if not selected_in_actions:
        projected_selected = next(
            (
                item
                for item in projected
                if _int_or_default(getattr(item.url, "id", None), 0) == selected_url_id
            ),
            selected,
        )
        action_items = [projected_selected, *action_items]

    selected_action_rank = next(
        (
            index
            for index, item in enumerate(action_items, start=1)
            if _int_or_default(getattr(item.url, "id", None), 0) == selected_url_id
        ),
        1,
    )
    action_probability = 1.0
    return {
        "profile": "open-bandit-vowpal-metarank-inspired-frontier-logged-feedback-metadata-v1",
        "source": "frontier_runtime_deterministic_policy",
        "behavior_policy_id": strategy.version,
        "behavior_policy_name": strategy.name,
        "behavior_policy_kind": "deterministic_best_first",
        "action_probability": action_probability,
        "selection_probability": action_probability,
        "propensity_model": "deterministic_selected_action_probability",
        "selected_url_id": selected_url_id,
        "selected_frontier_id": _int_or_default(getattr(selected, "frontier_id", None), selected_url_id),
        "action_key": "url_id",
        "selected_action_rank": selected_action_rank,
        "candidate_action_count": len(action_items),
        "candidate_set_hash_prefix": candidate_action_set_hash_prefix(action_items),
        "candidate_action_set_truncated": len(action_items) > candidate_snapshot_limit,
        "rank_source": "projected_runtime_order",
        "raw_url_persisted": False,
        "raw_branch_scope_key_persisted": False,
        "limitations": [
            "deterministic_policy_propensity",
            "not_exploration_probability",
            "not_counterfactual_policy_evaluation",
            "not_candidate_action_export",
            "host_budget_constraints_applied_before_selection",
            "raw_urls_not_returned",
            "raw_branch_scope_keys_not_returned",
        ],
    }


def candidate_action_set_hash_prefix(action_items: list[Any]) -> str:
    compact_actions = [
        {
            "rank": index,
            "url_id": _int_or_default(getattr(item.url, "id", None), 0),
            "frontier_id": _int_or_default(getattr(item, "frontier_id", None), 0),
            "status": str(getattr(item, "status", "") or "unknown"),
        }
        for index, item in enumerate(action_items, start=1)
    ]
    return _canonical_json_digest(
        {
            "profile": "frontier-candidate-action-set-digest-v1",
            "actions": compact_actions,
        }
    )[:16]


def decision_audit_payload(
    *,
    decision_kind: str,
    projected: list[Any],
    selected: Any | None,
    status: str,
    reason: str | None,
    result: dict[str, object],
    strategy: Any,
    strategy_audit_json: dict[str, object],
) -> dict[str, object]:
    result_payload = dict(result)
    if selected is not None:
        result_payload.setdefault("scorer_version", selected.scorer_version)
    snapshot_limit = candidate_snapshot_limit(strategy)
    decision_json = {
        "selected": serialize_decision_item(selected) if selected is not None else None,
        "candidate_snapshot": candidate_snapshot(projected, limit=snapshot_limit),
        "next_eligible_at": frontier_projection_summary.earliest_next_eligible_at(projected),
        "frontier_queue_summary": frontier_projection_summary.frontier_queue_summary(projected),
        "strategy": strategy_audit_json,
    }
    logged_feedback = logged_feedback_metadata(
        projected,
        selected=selected,
        candidate_snapshot_limit=snapshot_limit,
        strategy=strategy,
    )
    if logged_feedback is not None:
        decision_json["logged_bandit_feedback"] = logged_feedback
        decision_json["action_probability"] = logged_feedback["action_probability"]
        decision_json["selection_probability"] = logged_feedback["selection_probability"]
        decision_json["behavior_policy_id"] = logged_feedback["behavior_policy_id"]
        decision_json["behavior_policy_kind"] = logged_feedback["behavior_policy_kind"]
    return {
        "profile": "frontier-attempt-embedded-decision-audit-v1",
        "source": "frontier_attempts.result_json",
        "decision_kind": decision_kind,
        "status": status,
        "reason": reason,
        "selected_url_id": selected.url.id if selected is not None else None,
        "selected_url": selected.url.original_url if selected is not None else None,
        "selected_status": selected.status if selected is not None else None,
        "decision_json": decision_json,
        "counts_json": frontier_counts(projected),
        "result_json": result_payload,
    }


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
        and item.next_eligible_at is None
        and item.status in {"queued", "retry", "revisit"}
        and item.hints.suppression_hint is None
    )


def _canonical_json_digest(value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _int_or_default(value: object, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default
