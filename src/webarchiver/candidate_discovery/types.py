from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


SparseFeatureVector = tuple[int, ...]
"""Sorted hashed feature ids; every present feature has implicit value 1.0."""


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
    feature_vector: SparseFeatureVector = ()


@dataclass(slots=True)
class UrlCandidate:
    url: str
    source_url: str
    source_attr: str
    source_selector: str
    raw_value: str
    anchor_text: str | None = None
    surrounding_text: str | None = None
    title_text: str | None = None
    dom_region: str | None = None
    rel: str | None = None
    canonical_key: str | None = None
    decision: str = "accepted"
    reject_reason: str | None = None
    penalty_reasons: tuple[str, ...] = ()
    admission_reason: str | None = None
    url_id: int | None = None
    score: CandidateScore = field(default_factory=CandidateScore)

    @property
    def accepted(self) -> bool:
        return self.decision == "accepted"

    @property
    def rejected(self) -> bool:
        return self.decision != "accepted"
