from __future__ import annotations

from webarchiver.application import frontier_scorecard_evidence
from webarchiver.scheduler.frontier_strategy import DEFAULT_FRONTIER_STRATEGY, FrontierStrategyDescriptor


def scorecard_profile(
    *,
    descriptor: FrontierStrategyDescriptor,
    policy: dict[str, object],
    counts: dict[str, int],
    metrics: dict[str, float],
    shadow_replay: dict[str, object],
    candidate_snapshot_replay: dict[str, object],
    low_noise_template_noise_ratio_max: float,
) -> dict[str, object]:
    activation_blockers = activation_blockers_for_scorecard(
        descriptor=descriptor,
        policy=policy,
        counts=counts,
        candidate_snapshot_replay=candidate_snapshot_replay,
    )
    evidence_coverage = frontier_scorecard_evidence.evidence_coverage(counts)
    return {
        "strategy": {
            "name": descriptor.name,
            "version": descriptor.version,
        },
        "evaluation_policy": policy,
        "counts": counts,
        "evidence_coverage": evidence_coverage,
        "evidence_gaps": frontier_scorecard_evidence.evidence_gaps(evidence_coverage),
        "metrics": metrics,
        "quality_yield_policy": {
            "readable_search_index_signal": "readability_signal.is_probably_readable",
            "low_noise_template_noise_ratio_max": low_noise_template_noise_ratio_max,
            "source": "capture_search_documents.indexed_fields_json.readable_text_extraction",
        },
        "shadow_replay": shadow_replay,
        "candidate_snapshot_replay": candidate_snapshot_replay,
        "eligible_for_activation": not activation_blockers,
        "activation_blockers": activation_blockers,
    }


def activation_blockers_for_scorecard(
    *,
    descriptor: FrontierStrategyDescriptor,
    policy: dict[str, object],
    counts: dict[str, int],
    candidate_snapshot_replay: dict[str, object],
) -> list[str]:
    activation_blockers: list[str] = []
    if counts["labeled_outcomes"] < int(policy["minimum_labeled_outcomes"]):
        activation_blockers.append("minimum_labeled_outcomes_not_met")
    if descriptor.ranking_factors == DEFAULT_FRONTIER_STRATEGY.ranking_factors:
        return activation_blockers

    if candidate_snapshot_replay.get("status") != "available":
        if candidate_snapshot_replay.get("reason") == "unsupported_baseline_strategy_version":
            activation_blockers.append("candidate_snapshot_replay_unsupported_baseline")
        elif candidate_snapshot_replay.get("reason") == "comparison_mode_not_shadow_replay":
            activation_blockers.append("candidate_snapshot_replay_comparison_mode_not_shadow_replay")
        else:
            activation_blockers.append("candidate_snapshot_replay_evidence_missing")
        return activation_blockers

    if int(candidate_snapshot_replay.get("truncated_snapshots") or 0) > 0:
        activation_blockers.append("candidate_snapshot_replay_truncated")
    if int(candidate_snapshot_replay.get("skipped_decisions") or 0) > 0:
        activation_blockers.append("candidate_snapshot_replay_incomplete")
    if int(candidate_snapshot_replay.get("baseline_selected_url_changes") or 0) > 0:
        activation_blockers.append("candidate_snapshot_replay_baseline_mismatch")
    return activation_blockers
