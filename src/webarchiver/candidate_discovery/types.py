from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


SparseFeatureVector = dict[int, float]


@dataclass(slots=True)
class CandidateScore:
    relevance_score: int = 0
    discovery_score: int = 0
    cost_penalty: int = 0
    rule_score: int = 0
    ml_score: float = 0.0
    priority_score: int = 0
    uncertainty_score: int = 100
    breakdown: dict[str, int] = field(default_factory=dict)
    feature_log: dict[str, Any] = field(default_factory=dict)
    feature_vector: SparseFeatureVector = field(default_factory=dict)


@dataclass(slots=True)
class UrlCandidate:
    url: str
    source_url: str
    source_attr: str
    source_selector: str
    raw_value: str
    anchor_text: str | None = None
    surrounding_text: str | None = None
    dom_region: str | None = None
    rel: str | None = None
    canonical_key: str | None = None
    decision: str = "accepted"
    reject_reason: str | None = None
    suggested_priority: int = 0
    score: CandidateScore = field(default_factory=CandidateScore)

    @property
    def accepted(self) -> bool:
        return self.decision == "accepted"

    @property
    def rejected(self) -> bool:
        return self.decision in {"soft_rejected", "hard_rejected"}
