from __future__ import annotations

from dataclasses import InitVar, dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from webarchiver.scoring.link_context import LinkDomContext

if TYPE_CHECKING:
    from selectolax.parser import HTMLParser

    from webarchiver.candidate_discovery.config import UrlFilterPolicy
    from webarchiver.scoring.topic_profile import TopicProfile


SparseFeatureVector = tuple[int, ...]
"""Sorted hashed feature ids; every present feature has implicit value 1.0."""


class DiscoveryBufferFull(RuntimeError):
    """The current discovered-URL write batch must be flushed before retrying."""


class FastFeedbackClass(StrEnum):
    """Target history at the instant before the current URL batch is inserted."""

    EXISTING_UNFETCHED = "existing_unfetched"
    NEW = "new"
    EXISTING_FETCHED = "existing_fetched"


@dataclass(frozen=True, slots=True)
class DiscoveredUrlStage:
    """One routed URL accepted for this discovery batch before its final flush."""

    accepted: bool
    canonical_url: str
    url_id: int | None = None
    fast_feedback_class: FastFeedbackClass | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.canonical_url, str) or not self.canonical_url:
            raise ValueError("canonical_url must be a non-empty string")
        if self.url_id is not None and (
            not isinstance(self.url_id, int)
            or isinstance(self.url_id, bool)
            or self.url_id <= 0
        ):
            raise ValueError("url_id must be a positive integer when present")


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
    preparsed_document: InitVar["HTMLParser | None"] = None
    _document: "HTMLParser | None" = field(default=None, init=False, repr=False)

    def __post_init__(self, preparsed_document: "HTMLParser | None") -> None:
        self._document = preparsed_document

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
    fast_feedback_class: FastFeedbackClass | None = None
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
