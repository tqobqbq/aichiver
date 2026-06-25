from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from webarchiver.db.models import ApexDomain, FullDomain, TopicFrontierState, Url
from webarchiver.scheduler.path_heuristics import PathHeuristicHints
from webarchiver.scoring.topic_link_scorer import TOPIC_LINK_SCORER_VERSION


def runtime_error_kind(value: object) -> str:
    if not isinstance(value, str):
        return "runtime_error"
    text = value.strip()
    if not text or len(text) > 80:
        return "runtime_error"
    if any(marker in text.lower() for marker in ("://", "\n", "\r", "\t", " ")):
        return "runtime_error"
    if not all(character.isalnum() or character in {"_", ".", "-"} for character in text):
        return "runtime_error"
    return text


def escalation_outcome(result_payload: object) -> str | None:
    if isinstance(result_payload, dict):
        escalation = result_payload.get("escalation")
        if isinstance(escalation, dict):
            return escalation.get("outcome")
    return None


@dataclass(slots=True)
class RuntimeFrontierItem:
    frontier_id: int
    url: Url
    full_domain: FullDomain
    apex_domain: ApexDomain
    hints: PathHeuristicHints
    status: str
    eligible_by_domain: bool
    next_eligible_at: datetime | None
    attempt_count: int
    topic_hit_score: int = 0
    topic_uncertainty_score: int = 100
    topic_breakdown: dict[str, int] | None = None
    branch_yield_adjustment: int = 0
    branch_yield_score: int | None = None
    scorer_version: str = TOPIC_LINK_SCORER_VERSION
    frontier_state: TopicFrontierState | None = None
    canonical_key: str | None = None
    duplicate_of_frontier_id: int | None = None
    robots_policy_evidence: dict[str, object] | None = None


@dataclass(slots=True)
class FrontierRow:
    url: Url
    full_domain: FullDomain
    apex_domain: ApexDomain
    frontier_state: TopicFrontierState | None


__all__ = [
    "FrontierRow",
    "RuntimeFrontierItem",
    "escalation_outcome",
    "runtime_error_kind",
]
