"""Strict, bounded contracts for human/LLM learning decisions.

Provider failures are exceptions, never synthetic negative labels. Unknown
labels never enter their corresponding training target. Only two short enums
are requested from the LLM; provenance is supplied by the host.
LLM output is validated once, when it is parsed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from aichiver.db.enums import PageDiscoveryLabel, PageLabelSource, TopicPageLabel
from aichiver.learning.topic.features import PageFeatureExtraction


PAGE_LABEL_DECISION_SCHEMA_VERSION = "page-label-decision-v2"
PAGE_LABEL_PROMPT_VERSION = "page-label-rubric-v2"
_PAGE_DECISION_FIELDS = frozenset({"direct", "discovery"})


class PageLabelChoice(str, Enum):
    STRONG = "strong"
    WEAK = "weak"
    IRRELEVANT = "irrelevant"
    ABSTAIN = "abstain"


class ProviderDecisionError(ValueError):
    """A provider returned data outside the versioned decision contract."""


class PageLabelProviderClosed(ProviderDecisionError):
    """A label request reached a provider whose shutdown has started."""


@dataclass(frozen=True, slots=True)
class ProviderProvenance:
    source: PageLabelSource
    provider: str
    model: str | None
    prompt_version: str


@dataclass(frozen=True, slots=True)
class ProviderEvidence:
    code: str
    excerpt: str


@dataclass(frozen=True, slots=True)
class PageLabelRequest:
    """Current page evidence; identity is never included in the model ``X``."""

    url_id: int
    features: PageFeatureExtraction
    automatic: bool = False
    capture_id: int | None = None

    @property
    def has_sufficient_evidence(self) -> bool:
        return self.features.vector.has_sufficient_label_evidence

    def prompt_payload(self) -> dict[str, object]:
        """Inline extracted text, with anchor text but no link targets or state."""
        return {
            "text": self.features.label_text or self.features.readable_text,
            "truncated": self.features.label_text_truncated,
        }



@dataclass(frozen=True, slots=True)
class PageLabelDecision:
    label: PageLabelChoice
    confidence: float
    provenance: ProviderProvenance
    reason_codes: tuple[str, ...]
    evidence: tuple[ProviderEvidence, ...]
    discovery: PageDiscoveryLabel = PageDiscoveryLabel.UNKNOWN

    @property
    def should_persist(self) -> bool:
        return self.label is not PageLabelChoice.ABSTAIN or self.discovery is not PageDiscoveryLabel.UNKNOWN

    @property
    def persistent_label(self) -> TopicPageLabel | None:
        return TopicPageLabel(self.label.value) if self.label is not PageLabelChoice.ABSTAIN else None


class PageLabelProvider(Protocol):
    def label(self, request: PageLabelRequest) -> PageLabelDecision: ...


def validate_page_label_decision(request: PageLabelRequest, decision: PageLabelDecision) -> PageLabelDecision:
    """A persisted label needs sufficient current evidence; otherwise only abstain is valid."""

    if decision.should_persist and not request.has_sufficient_evidence:
        raise ProviderDecisionError("insufficient current page evidence requires abstain")
    return decision


def page_label_decision_from_payload(
    payload: Mapping[str, object],
    *,
    provenance: ProviderProvenance,
    request: PageLabelRequest,
) -> PageLabelDecision:
    """Parse one LLM decision against :func:`page_label_output_schema`."""

    body = _strict_object(payload, fields=_PAGE_DECISION_FIELDS, label="page decision")
    try:
        choice = PageLabelChoice(body["direct"])
        discovery = PageDiscoveryLabel(body["discovery"])
    except (TypeError, ValueError) as exc:
        raise ProviderDecisionError("page decision direct or discovery label is invalid") from exc
    # A clipped view cannot establish absence across the whole page. Positive
    # evidence is still useful, but missing evidence must not become negative gold.
    if request.features.label_text_truncated:
        if choice is PageLabelChoice.IRRELEVANT:
            choice = PageLabelChoice.ABSTAIN
        if discovery is PageDiscoveryLabel.NOT_USEFUL:
            discovery = PageDiscoveryLabel.UNKNOWN
    return validate_page_label_decision(
        request, PageLabelDecision(
            label=choice, confidence=1.0, provenance=provenance,
            reason_codes=(), evidence=(), discovery=discovery,
        ),
    )


def human_page_label_decision(
    label: PageLabelChoice, discovery: PageDiscoveryLabel = PageDiscoveryLabel.UNKNOWN,
) -> PageLabelDecision:
    """Record the operator's choice; review validates current evidence and identity."""
    return PageLabelDecision(
        label=label,
        confidence=1.0,
        provenance=ProviderProvenance(
            source=PageLabelSource.HUMAN, provider="operator-ui", model=None,
            prompt_version=PAGE_LABEL_PROMPT_VERSION,
        ),
        reason_codes=("human_abstain" if label is PageLabelChoice.ABSTAIN else "human_review",),
        evidence=(), discovery=discovery,
    )


def page_label_output_schema() -> dict[str, object]:
    return {
        "type": "object", "additionalProperties": False,
        "required": ["direct", "discovery"],
        "properties": {
            "direct": {"type": "string", "enum": [item.value for item in PageLabelChoice]},
            "discovery": {"type": "string", "enum": [item.value for item in PageDiscoveryLabel]},
        },
    }


def _strict_object(
    value: object,
    *,
    fields: frozenset[str],
    label: str,
) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ProviderDecisionError(f"{label} must be an object")
    keys = set(value)
    if keys != fields:
        missing = sorted(fields - keys)
        unknown = sorted(str(key) for key in keys - fields)
        details = []
        if missing:
            details.append("missing " + ", ".join(missing))
        if unknown:
            details.append("unknown " + ", ".join(unknown))
        raise ProviderDecisionError(f"{label} fields are invalid: {'; '.join(details)}")
    return value


__all__ = [
    "PAGE_LABEL_DECISION_SCHEMA_VERSION",
    "PAGE_LABEL_PROMPT_VERSION",
    "PageLabelChoice",
    "PageLabelDecision",
    "PageLabelProvider",
    "PageLabelProviderClosed",
    "PageLabelRequest",
    "ProviderDecisionError",
    "ProviderEvidence",
    "ProviderProvenance",
    "page_label_decision_from_payload",
    "validate_page_label_decision",
]
