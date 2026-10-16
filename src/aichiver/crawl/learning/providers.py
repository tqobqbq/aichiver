"""Strict, bounded contracts for human/LLM learning decisions.

Provider failures are exceptions, never synthetic negative labels.  ``abstain``
is a valid decision but exposes ``should_persist = False`` so the application
write path cannot accidentally turn missing evidence into training gold.
LLM output is validated once, when it is parsed.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from aichiver.db.enums import PageLabelSource, TopicPageLabel
from aichiver.learning.topic.features import PageFeatureExtraction


PAGE_LABEL_DECISION_SCHEMA_VERSION = "page-label-decision-v1"
PAGE_LABEL_PROMPT_VERSION = "page-label-rubric-v1"

MAX_REASON_CODES = 16
MAX_REASON_CODE_CHARS = 64
MAX_EVIDENCE_ITEMS = 16
MAX_EVIDENCE_EXCERPT_CHARS = 512
MAX_TOTAL_EVIDENCE_CHARS = 4_096

_CODE_RE = re.compile(r"[a-z][a-z0-9_.-]*")
_PAGE_DECISION_FIELDS = frozenset({"label", "confidence", "reason_codes", "evidence"})
_EVIDENCE_FIELDS = frozenset({"code", "excerpt"})


class PageLabelChoice(str, Enum):
    STRONG = "strong"
    WEAK = "weak"
    IRRELEVANT = "irrelevant"
    ABSTAIN = "abstain"


class ProviderDecisionError(ValueError):
    """A provider returned data outside the versioned decision contract."""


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
    evidence_complete: bool

    @property
    def has_sufficient_evidence(self) -> bool:
        return (
            self.evidence_complete
            and self.features.vector.has_sufficient_label_evidence
        )

    def prompt_payload(self) -> dict[str, object]:
        """Return the bounded provider view, excluding URL and frontier state."""

        dom = self.features.dom
        return {
            "schema_version": PAGE_LABEL_DECISION_SCHEMA_VERSION,
            "feature_schema_version": self.features.vector.schema_version,
            "readable_text": self.features.readable_text,
            "keyword_matches": [
                {
                    "term": match.term,
                    "kind": match.kind,
                    "occurrences": match.occurrences,
                }
                for match in self.features.keyword_matches
            ],
            "dom": {
                "is_probably_readable": dom.is_probably_readable,
                "paragraph_count": dom.paragraph_count,
                "content_block_count": dom.content_block_count,
                "candidate_content_block_count": dom.candidate_content_block_count,
                "template_noise_ratio": dom.template_noise_ratio,
                "region_counts": dict(dom.region_counts),
                "language": dom.language,
            },
            "evidence_complete": self.evidence_complete,
        }


@dataclass(frozen=True, slots=True)
class PageLabelDecision:
    label: PageLabelChoice
    confidence: float
    provenance: ProviderProvenance
    reason_codes: tuple[str, ...]
    evidence: tuple[ProviderEvidence, ...]

    @property
    def should_persist(self) -> bool:
        return self.label is not PageLabelChoice.ABSTAIN

    @property
    def persistent_label(self) -> TopicPageLabel | None:
        return TopicPageLabel(self.label.value) if self.should_persist else None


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
        choice = PageLabelChoice(body["label"])
    except (TypeError, ValueError) as exc:
        raise ProviderDecisionError("page decision label is invalid") from exc
    confidence = body["confidence"]
    if (
        isinstance(confidence, bool) or not isinstance(confidence, (int, float))
        or not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0
    ):
        raise ProviderDecisionError("confidence must be finite and in 0..1")
    codes = body["reason_codes"]
    if (
        not isinstance(codes, list) or not 1 <= len(codes) <= MAX_REASON_CODES
        or len(set(map(str, codes))) != len(codes) or not all(_is_code(code) for code in codes)
    ):
        raise ProviderDecisionError("reason_codes must be 1..16 unique bounded lowercase codes")
    evidence = _evidence(body["evidence"])
    if choice is not PageLabelChoice.ABSTAIN and (not evidence or confidence <= 0.0):
        raise ProviderDecisionError("a persisted page label requires evidence and positive confidence")
    return validate_page_label_decision(
        request, PageLabelDecision(choice, float(confidence), provenance, tuple(codes), evidence),
    )


def human_page_label_decision(
    label: PageLabelChoice,
    features: PageFeatureExtraction | None = None,
) -> PageLabelDecision:
    """The operator supplies only the choice; evidence and identity are host facts."""
    evidence = ()
    if label is not PageLabelChoice.ABSTAIN:
        if features is None:
            raise ProviderDecisionError("a persisted page label requires current evidence")
        excerpt = " ".join(features.readable_text.split())[:MAX_EVIDENCE_EXCERPT_CHARS]
        code = "readable_text"
        if not excerpt:
            code = "page_dom"
            excerpt = json.dumps({
                "paragraph_count": features.dom.paragraph_count,
                "content_block_count": features.dom.content_block_count,
                "region_counts": dict(features.dom.region_counts),
            }, ensure_ascii=False)[:MAX_EVIDENCE_EXCERPT_CHARS]
        evidence = (ProviderEvidence(code=code, excerpt=excerpt),)
    return PageLabelDecision(
        label=label,
        confidence=1.0,
        provenance=ProviderProvenance(
            source=PageLabelSource.HUMAN, provider="operator-ui", model=None,
            prompt_version=PAGE_LABEL_PROMPT_VERSION,
        ),
        reason_codes=("human_abstain" if label is PageLabelChoice.ABSTAIN else "human_review",),
        evidence=evidence,
    )


def page_label_output_schema() -> dict[str, object]:
    code = {"type": "string", "pattern": f"^{_CODE_RE.pattern}$", "maxLength": MAX_REASON_CODE_CHARS}
    return {
        "type": "object", "additionalProperties": False,
        "required": ["label", "confidence", "reason_codes", "evidence"],
        "properties": {
            "label": {"type": "string", "enum": [item.value for item in PageLabelChoice]},
            "confidence": {"type": "number", "minimum": 0, "maximum": 1},
            "reason_codes": {
                "type": "array", "items": code, "minItems": 1,
                "maxItems": MAX_REASON_CODES, "uniqueItems": True,
            },
            "evidence": {
                "type": "array", "maxItems": MAX_EVIDENCE_ITEMS,
                "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["code", "excerpt"],
                    "properties": {
                        "code": code,
                        "excerpt": {"type": "string", "minLength": 1, "maxLength": MAX_EVIDENCE_EXCERPT_CHARS},
                    },
                },
            },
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


def _evidence(value: object) -> tuple[ProviderEvidence, ...]:
    if not isinstance(value, list) or len(value) > MAX_EVIDENCE_ITEMS:
        raise ProviderDecisionError("evidence must be an array of at most 16 items")
    result = []
    for index, item in enumerate(value):
        body = _strict_object(item, fields=_EVIDENCE_FIELDS, label=f"evidence[{index}]")
        code, excerpt = body["code"], body["excerpt"]
        excerpt = " ".join(excerpt.split()) if isinstance(excerpt, str) else ""
        if not _is_code(code) or not excerpt or len(excerpt) > MAX_EVIDENCE_EXCERPT_CHARS:
            raise ProviderDecisionError(f"evidence[{index}] needs a bounded code and a non-empty excerpt")
        result.append(ProviderEvidence(code, excerpt))
    if sum(len(item.code) + len(item.excerpt) for item in result) > MAX_TOTAL_EVIDENCE_CHARS:
        raise ProviderDecisionError("total evidence text exceeds its bound")
    return tuple(result)


def _is_code(value: object) -> bool:
    return isinstance(value, str) and len(value) <= MAX_REASON_CODE_CHARS and _CODE_RE.fullmatch(value) is not None


__all__ = [
    "MAX_EVIDENCE_EXCERPT_CHARS",
    "PAGE_LABEL_DECISION_SCHEMA_VERSION",
    "PAGE_LABEL_PROMPT_VERSION",
    "PageLabelChoice",
    "PageLabelDecision",
    "PageLabelProvider",
    "PageLabelRequest",
    "ProviderDecisionError",
    "ProviderEvidence",
    "ProviderProvenance",
    "page_label_decision_from_payload",
    "validate_page_label_decision",
]
