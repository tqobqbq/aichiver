from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from webarchiver.scoring.link_context import LinkDomContext

if TYPE_CHECKING:
    from selectolax.parser import HTMLParser

    from webarchiver.candidate_discovery.config import UrlFilterPolicy
    from webarchiver.scoring.topic_profile import TopicProfile


SparseFeatureVector = tuple[int, ...]
"""Sorted hashed feature ids; every present feature has implicit value 1.0."""


@dataclass(slots=True)
class HtmlDiscoveryContext:
    """One source page shared by extraction and per-candidate evaluation.

    The raw HTML remains available for site-specific logic, while ``document``
    parses it at most once when a subclass needs selectors or ancestor
    structure. Candidates carry the local link evidence; this context carries
    the page-level evidence that should not be copied onto every candidate.
    """

    source_url: str
    html: str
    source_page_score: int
    topic_profile: "TopicProfile | None"
    policy: "UrlFilterPolicy"
    _document: "HTMLParser | None" = field(default=None, init=False, repr=False)

    @property
    def document(self) -> "HTMLParser":
        if self._document is None:
            from webarchiver.parsing.html import parse_html

            self._document = parse_html(self.html)
        return self._document


@dataclass(slots=True)
class CandidateScore:
    relevance_score: int = 0
    discovery_score: int = 0
    rule_score: int = 0
    ml_score: float = 0.5
    ml_confidence: float = 0.0
    ml_evidence_count: int = 0
    ml_feature_coverage: float = 0.0
    ml_channel_coverage: dict[str, float] = field(default_factory=dict)
    ml_estimated_accuracy: float = 0.0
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
    dom: LinkDomContext | None = None
    canonical_key: str | None = None
    decision: str = "accepted"
    reject_reason: str | None = None
    admission_reason: str | None = None
    url_id: int | None = None
    score: CandidateScore = field(default_factory=CandidateScore)

    @property
    def accepted(self) -> bool:
        return self.decision == "accepted"

    @property
    def rejected(self) -> bool:
        return self.decision != "accepted"

    @property
    def dom_region(self) -> str | None:
        """Region shorthand retained for discovery hook ergonomics."""

        return self.dom.region if self.dom is not None else None
