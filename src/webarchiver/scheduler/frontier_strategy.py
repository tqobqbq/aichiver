from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FrontierStrategyDescriptor:
    name: str
    version: str
    ranking_factors: tuple[str, ...]
    focus_policy: dict[str, str]
    refetch_policy: dict[str, object]
    robots_policy: dict[str, object]
    rendering_policy: dict[str, object]
    evaluation_policy: dict[str, object]
    queue_policy: dict[str, object]
    audit_policy: dict[str, object]

    def to_policy_snapshot(self) -> dict[str, object]:
        return {
            "strategy_version": self.version,
            "ranking_factors": list(self.ranking_factors),
            "focus_policy": dict(self.focus_policy),
            "refetch_policy": dict(self.refetch_policy),
            "robots_policy": dict(self.robots_policy),
            "rendering_policy": dict(self.rendering_policy),
            "evaluation_policy": _copy_policy_value(self.evaluation_policy),
            "queue_policy": dict(self.queue_policy),
            "audit_policy": dict(self.audit_policy),
        }

    def to_audit_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "ranking_factors": list(self.ranking_factors),
            "focus_policy": dict(self.focus_policy),
            "refetch_policy": dict(self.refetch_policy),
            "robots_policy": dict(self.robots_policy),
            "rendering_policy": dict(self.rendering_policy),
            "evaluation_policy": _copy_policy_value(self.evaluation_policy),
            "queue_policy": dict(self.queue_policy),
            "audit_policy": dict(self.audit_policy),
        }


DEFAULT_FRONTIER_STRATEGY = FrontierStrategyDescriptor(
    name="single-topic-best-first",
    version="single-topic-best-first-v1",
    ranking_factors=(
        "domain_eligibility",
        "suppression",
        "topic_score",
        "branch_yield_adjustment",
        "uncertainty",
        "path_priority",
        "render_hint",
    ),
    focus_policy={
        "mode": "soft-focus",
        "irrelevant_page_outlink_policy": "score",
    },
    refetch_policy={
        "source": "path_heuristics.revisit_hint",
        "rapid_revisit_seconds": 3600,
        "normal_revisit_seconds": 604800,
        "slow_revisit_seconds": 2592000,
        "rare_revisit_seconds": 7776000,
    },
    robots_policy={
        "source": "robots_policy",
        "respect_allow_disallow": True,
        "respect_crawl_delay": True,
        "respect_request_rate": True,
    },
    rendering_policy={
        "source": "path_heuristics.should_render",
        "browser_capture_mode": "conditional",
        "browser_engine": "playwright",
    },
    evaluation_policy={
        "source": "historical_frontier_attempts",
        "comparison_mode": "shadow-replay",
        "baseline_strategy_version": "single-topic-best-first-v1",
        "lookback_attempts": 500,
        "minimum_labeled_outcomes": 25,
        "metrics": [
            "topic_hit_rate",
            "capture_success_rate",
            "mean_selected_priority",
            "duplicate_suppression_rate",
            "discovery_hit_rate",
            "mean_discovered_url_count",
            "saved_information_hit_rate",
            "mean_saved_record_count",
            "mean_structured_field_count",
            "saved_identity_evidence_hit_rate",
            "mean_saved_identity_digest_count",
        ],
        "auto_activation": False,
    },
    queue_policy={
        "source": "runtime_projection",
        "queue_model": "projection",
        "ordering": "priority",
        "dedupe_scope": "canonical_url",
        "max_retries": 3,
        "session_pool": "not_configured",
    },
    audit_policy={
        "source": "frontier_attempts.result_json.frontier_decision_audit",
        "candidate_snapshot_profile": "compact-frontier-candidate-snapshot-v1",
        "candidate_snapshot_limit": 25,
        "candidate_snapshot_max_limit": 100,
        "decision_audit_retention_days": 30,
    },
)


def _copy_policy_value(value: dict[str, object]) -> dict[str, object]:
    copied: dict[str, object] = {}
    for key, item in value.items():
        copied[key] = list(item) if isinstance(item, list) else item
    return copied
