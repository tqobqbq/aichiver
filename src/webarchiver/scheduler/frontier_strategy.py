from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FrontierStrategyDescriptor:
    name: str
    version: str
    ranking_factors: tuple[str, ...]
    refetch_policy: dict[str, object]
    rendering_policy: dict[str, object]
    queue_policy: dict[str, object]

    def to_policy_snapshot(self) -> dict[str, object]:
        return {
            "strategy_version": self.version,
            "ranking_factors": list(self.ranking_factors),
            "refetch_policy": dict(self.refetch_policy),
            "rendering_policy": dict(self.rendering_policy),
            "queue_policy": dict(self.queue_policy),
        }

    def to_audit_json(self) -> dict[str, object]:
        return {
            "name": self.name,
            "version": self.version,
            "ranking_factors": list(self.ranking_factors),
            "refetch_policy": dict(self.refetch_policy),
            "rendering_policy": dict(self.rendering_policy),
            "queue_policy": dict(self.queue_policy),
        }


DEFAULT_FRONTIER_STRATEGY = FrontierStrategyDescriptor(
    name="single-topic-best-first",
    version="single-topic-best-first-v2",
    ranking_factors=(
        "domain_eligibility",
        "suppression",
        "topic_score",
        "uncertainty",
        "path_priority",
        "render_hint",
    ),
    refetch_policy={
        "source": "path_heuristics.revisit_hint",
        "rapid_revisit_seconds": 3600,
        "normal_revisit_seconds": 604800,
        "slow_revisit_seconds": 2592000,
        "rare_revisit_seconds": 7776000,
    },
    rendering_policy={
        "source": "path_heuristics.should_render",
        "browser_capture_mode": "conditional",
        "browser_engine": "playwright",
    },
    queue_policy={
        "source": "runtime_projection",
        "queue_model": "projection",
        "ordering": "priority",
        "dedupe_scope": "canonical_url",
        "max_retries": 3,
        "fast_lane": "process_local_fast_feedback",
    },
)
