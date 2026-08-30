"""Strict, bounded contracts for human/LLM learning decisions.

Provider failures are exceptions, never synthetic negative labels.  ``abstain``
is a valid decision but exposes ``should_persist = False`` so the application
write path cannot accidentally turn missing evidence into training gold.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, runtime_checkable

from aichiver.application.learning.label_authority import (
    PageLabel,
    PageLabelSource,
    page_label_target,
)
from aichiver.integer_limits import validate_signed_int32
from aichiver.learning.topic.features import PageFeatureExtraction


PAGE_LABEL_DECISION_SCHEMA_VERSION = "page-label-decision-v1"
TERM_DECISION_SCHEMA_VERSION = "term-decision-v1"
PAGE_LABEL_PROMPT_VERSION = "page-label-rubric-v1"
TERM_DECISION_PROMPT_VERSION = "term-decision-rubric-v1"

MAX_PROVIDER_NAME_CHARS = 64
MAX_MODEL_NAME_CHARS = 120
MAX_PROMPT_VERSION_CHARS = 80
MAX_REASON_CODES = 16
MAX_REASON_CODE_CHARS = 64
MAX_EVIDENCE_ITEMS = 16
MAX_EVIDENCE_CODE_CHARS = 64
MAX_EVIDENCE_EXCERPT_CHARS = 512
MAX_TOTAL_EVIDENCE_CHARS = 4_096
MAX_TERM_CHARS = 160

_CODE_RE = re.compile(r"[a-z][a-z0-9_.-]*")
_PAGE_DECISION_FIELDS = frozenset(
    {"label", "confidence", "reason_codes", "evidence"}
)
_TERM_DECISION_FIELDS = frozenset(
    {"decision", "confidence", "reason_codes", "evidence"}
)
_EVIDENCE_FIELDS = frozenset({"code", "excerpt"})


class PageLabelChoice(str, Enum):
    STRONG = "strong"
    WEAK = "weak"
    IRRELEVANT = "irrelevant"
    ABSTAIN = "abstain"


class TermDecisionChoice(str, Enum):
    APPROVE = "approve"
    REJECT = "reject"
    ABSTAIN = "abstain"


class ProviderDecisionError(ValueError):
    """A provider returned data outside the versioned decision contract."""


@dataclass(frozen=True, slots=True)
class ProviderProvenance:
    source: PageLabelSource
    provider: str
    model: str | None
    prompt_version: str

    def __post_init__(self) -> None:
        if not isinstance(self.source, PageLabelSource):
            raise TypeError("provider source must be PageLabelSource")
        object.__setattr__(
            self,
            "provider",
            _bounded_name(
                self.provider,
                label="provider",
                maximum=MAX_PROVIDER_NAME_CHARS,
            ),
        )
        object.__setattr__(
            self,
            "prompt_version",
            _bounded_name(
                self.prompt_version,
                label="prompt_version",
                maximum=MAX_PROMPT_VERSION_CHARS,
            ),
        )
        if self.source is PageLabelSource.LLM:
            if self.model is None:
                raise ValueError("llm decisions must claim an LLM model")
            object.__setattr__(
                self,
                "model",
                _bounded_name(
                    self.model,
                    label="model",
                    maximum=MAX_MODEL_NAME_CHARS,
                ),
            )
        elif self.model is not None:
            raise ValueError("human decisions must not claim an LLM model")


@dataclass(frozen=True, slots=True)
class ProviderEvidence:
    code: str
    excerpt: str

    def __post_init__(self) -> None:
        _bounded_code(
            self.code,
            label="evidence code",
            maximum=MAX_EVIDENCE_CODE_CHARS,
        )
        if not isinstance(self.excerpt, str) or not self.excerpt.strip():
            raise ValueError("evidence excerpt must be a non-empty string")
        excerpt = " ".join(self.excerpt.split())
        if len(excerpt) > MAX_EVIDENCE_EXCERPT_CHARS:
            raise ValueError("evidence excerpt exceeds its character bound")
        object.__setattr__(self, "excerpt", excerpt)


@dataclass(frozen=True, slots=True)
class PageLabelRequest:
    """Current page evidence; identity is never included in the model ``X``."""

    url_id: int
    features: PageFeatureExtraction
    evidence_complete: bool

    def __post_init__(self) -> None:
        validate_signed_int32(self.url_id, label="url_id")
        if not isinstance(self.features, PageFeatureExtraction):
            raise TypeError("features must be a PageFeatureExtraction")
        if not isinstance(self.evidence_complete, bool):
            raise TypeError("evidence_complete must be a boolean")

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
class TermDecisionRequest:
    candidate_id: int
    term: str
    evidence: tuple[ProviderEvidence, ...]
    evidence_complete: bool

    def __post_init__(self) -> None:
        validate_signed_int32(self.candidate_id, label="candidate_id")
        if not isinstance(self.term, str) or not self.term.strip():
            raise ValueError("term must be a non-empty string")
        term = " ".join(self.term.split())
        if len(term) > MAX_TERM_CHARS:
            raise ValueError("term exceeds its character bound")
        object.__setattr__(self, "term", term)
        _validate_evidence(self.evidence)
        if not isinstance(self.evidence_complete, bool):
            raise TypeError("evidence_complete must be a boolean")

    @property
    def has_sufficient_evidence(self) -> bool:
        return self.evidence_complete and bool(self.evidence)

    def prompt_payload(self) -> dict[str, object]:
        return {
            "schema_version": TERM_DECISION_SCHEMA_VERSION,
            "term": self.term,
            "evidence": _evidence_payload(self.evidence),
            "evidence_complete": self.evidence_complete,
        }


@dataclass(frozen=True, slots=True)
class PageLabelDecision:
    label: PageLabelChoice
    confidence: float
    provenance: ProviderProvenance
    reason_codes: tuple[str, ...]
    evidence: tuple[ProviderEvidence, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.label, PageLabelChoice):
            raise TypeError("label must be PageLabelChoice")
        _validate_confidence(self.confidence)
        if not isinstance(self.provenance, ProviderProvenance):
            raise TypeError("provenance must be ProviderProvenance")
        _validate_reason_codes(self.reason_codes)
        _validate_evidence(self.evidence)
        if self.label is not PageLabelChoice.ABSTAIN and not self.evidence:
            raise ValueError("a persisted page label requires bounded evidence")
        if self.label is not PageLabelChoice.ABSTAIN and self.confidence <= 0.0:
            raise ValueError("a persisted page label requires positive confidence")

    @property
    def should_persist(self) -> bool:
        return self.label is not PageLabelChoice.ABSTAIN

    @property
    def persistent_label(self) -> PageLabel | None:
        return PageLabel(self.label.value) if self.should_persist else None

    @property
    def training_target(self) -> float | None:
        label = self.persistent_label
        return page_label_target(label) if label is not None else None

    def persistence_metadata(self) -> dict[str, object]:
        """Return bounded metadata for a row; callers still own the transaction."""

        return {
            "source_kind": self.provenance.source.value,
            "provider": self.provenance.provider,
            "model": self.provenance.model,
            "prompt_version": self.provenance.prompt_version,
            "confidence": self.confidence,
            "reason_codes": list(self.reason_codes),
            "evidence": _evidence_payload(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class TermDecision:
    decision: TermDecisionChoice
    confidence: float
    provenance: ProviderProvenance
    reason_codes: tuple[str, ...]
    evidence: tuple[ProviderEvidence, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.decision, TermDecisionChoice):
            raise TypeError("decision must be TermDecisionChoice")
        _validate_confidence(self.confidence)
        if not isinstance(self.provenance, ProviderProvenance):
            raise TypeError("provenance must be ProviderProvenance")
        _validate_reason_codes(self.reason_codes)
        _validate_evidence(self.evidence)
        if self.decision is not TermDecisionChoice.ABSTAIN and not self.evidence:
            raise ValueError("a term decision requires bounded evidence")

    @property
    def should_persist(self) -> bool:
        return self.decision is not TermDecisionChoice.ABSTAIN

    @property
    def is_approved(self) -> bool | None:
        if self.decision is TermDecisionChoice.ABSTAIN:
            return None
        return self.decision is TermDecisionChoice.APPROVE

    def persistence_metadata(self) -> dict[str, object]:
        return {
            "source_kind": self.provenance.source.value,
            "provider": self.provenance.provider,
            "model": self.provenance.model,
            "prompt_version": self.provenance.prompt_version,
            "confidence": self.confidence,
            "reason_codes": list(self.reason_codes),
            "evidence": _evidence_payload(self.evidence),
        }


@runtime_checkable
class PageLabelProvider(Protocol):
    def label(self, request: PageLabelRequest) -> PageLabelDecision: ...


@runtime_checkable
class TermDecisionProvider(Protocol):
    def decide(self, request: TermDecisionRequest) -> TermDecision: ...


def request_page_label(
    provider: PageLabelProvider,
    request: PageLabelRequest,
) -> PageLabelDecision:
    if not isinstance(provider, PageLabelProvider):
        raise TypeError("provider must implement PageLabelProvider")
    decision = provider.label(request)
    return validate_page_label_decision(request, decision)


def request_term_decision(
    provider: TermDecisionProvider,
    request: TermDecisionRequest,
) -> TermDecision:
    if not isinstance(provider, TermDecisionProvider):
        raise TypeError("provider must implement TermDecisionProvider")
    decision = provider.decide(request)
    return validate_term_decision(request, decision)


def validate_page_label_decision(
    request: PageLabelRequest,
    decision: PageLabelDecision,
) -> PageLabelDecision:
    if not isinstance(request, PageLabelRequest):
        raise TypeError("request must be PageLabelRequest")
    if not isinstance(decision, PageLabelDecision):
        raise ProviderDecisionError("provider did not return PageLabelDecision")
    if not request.has_sufficient_evidence and decision.should_persist:
        raise ProviderDecisionError(
            "insufficient current page evidence requires abstain"
        )
    return decision


def validate_term_decision(
    request: TermDecisionRequest,
    decision: TermDecision,
) -> TermDecision:
    if not isinstance(request, TermDecisionRequest):
        raise TypeError("request must be TermDecisionRequest")
    if not isinstance(decision, TermDecision):
        raise ProviderDecisionError("provider did not return TermDecision")
    if not request.has_sufficient_evidence and decision.should_persist:
        raise ProviderDecisionError("insufficient term evidence requires abstain")
    return decision


def page_label_decision_from_payload(
    payload: Mapping[str, object],
    *,
    provenance: ProviderProvenance,
    request: PageLabelRequest | None = None,
) -> PageLabelDecision:
    body = _strict_object(payload, fields=_PAGE_DECISION_FIELDS, label="page decision")
    try:
        choice = PageLabelChoice(body["label"])
    except (TypeError, ValueError) as exc:
        raise ProviderDecisionError("page decision label is invalid") from exc
    decision = PageLabelDecision(
        label=choice,
        confidence=_confidence(body["confidence"]),
        provenance=provenance,
        reason_codes=_reason_codes(body["reason_codes"]),
        evidence=_evidence(body["evidence"]),
    )
    return (
        validate_page_label_decision(request, decision)
        if request is not None
        else decision
    )


def term_decision_from_payload(
    payload: Mapping[str, object],
    *,
    provenance: ProviderProvenance,
    request: TermDecisionRequest | None = None,
) -> TermDecision:
    body = _strict_object(payload, fields=_TERM_DECISION_FIELDS, label="term decision")
    try:
        choice = TermDecisionChoice(body["decision"])
    except (TypeError, ValueError) as exc:
        raise ProviderDecisionError("term decision value is invalid") from exc
    decision = TermDecision(
        decision=choice,
        confidence=_confidence(body["confidence"]),
        provenance=provenance,
        reason_codes=_reason_codes(body["reason_codes"]),
        evidence=_evidence(body["evidence"]),
    )
    return validate_term_decision(request, decision) if request is not None else decision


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


def _confidence(value: object) -> float:
    _validate_confidence(value)
    return float(value)


def _validate_confidence(value: object) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        or not 0.0 <= float(value) <= 1.0
    ):
        raise ProviderDecisionError("confidence must be finite and in 0..1")


def _reason_codes(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ProviderDecisionError("reason_codes must be an array")
    result = tuple(value)
    try:
        _validate_reason_codes(result)
    except (TypeError, ValueError) as exc:
        raise ProviderDecisionError(str(exc)) from exc
    return result


def _validate_reason_codes(value: tuple[str, ...]) -> None:
    if not isinstance(value, tuple):
        raise TypeError("reason_codes must be a tuple")
    if not 1 <= len(value) <= MAX_REASON_CODES:
        raise ValueError("reason_codes must contain 1..16 values")
    if len(set(value)) != len(value):
        raise ValueError("reason_codes must be unique")
    for code in value:
        _bounded_code(code, label="reason code", maximum=MAX_REASON_CODE_CHARS)


def _evidence(value: object) -> tuple[ProviderEvidence, ...]:
    if not isinstance(value, list):
        raise ProviderDecisionError("evidence must be an array")
    result: list[ProviderEvidence] = []
    for index, item in enumerate(value):
        body = _strict_object(
            item,
            fields=_EVIDENCE_FIELDS,
            label=f"evidence[{index}]",
        )
        try:
            result.append(
                ProviderEvidence(
                    code=body["code"],  # type: ignore[arg-type]
                    excerpt=body["excerpt"],  # type: ignore[arg-type]
                )
            )
        except (TypeError, ValueError) as exc:
            raise ProviderDecisionError(str(exc)) from exc
    evidence = tuple(result)
    try:
        _validate_evidence(evidence)
    except (TypeError, ValueError) as exc:
        raise ProviderDecisionError(str(exc)) from exc
    return evidence


def _validate_evidence(value: tuple[ProviderEvidence, ...]) -> None:
    if not isinstance(value, tuple) or not all(
        isinstance(item, ProviderEvidence) for item in value
    ):
        raise TypeError("evidence must be a tuple of ProviderEvidence")
    if len(value) > MAX_EVIDENCE_ITEMS:
        raise ValueError("evidence item count exceeds its bound")
    if sum(len(item.code) + len(item.excerpt) for item in value) > MAX_TOTAL_EVIDENCE_CHARS:
        raise ValueError("total evidence text exceeds its bound")


def _evidence_payload(value: tuple[ProviderEvidence, ...]) -> list[dict[str, str]]:
    return [{"code": item.code, "excerpt": item.excerpt} for item in value]


def _bounded_name(value: object, *, label: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    normalized = value.strip()
    if len(normalized) > maximum:
        raise ValueError(f"{label} exceeds its character bound")
    return normalized


def _bounded_code(value: object, *, label: str, maximum: int) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > maximum
        or _CODE_RE.fullmatch(value) is None
    ):
        raise ValueError(f"{label} must be a bounded lowercase code")
    return value


__all__ = [
    "MAX_EVIDENCE_EXCERPT_CHARS",
    "MAX_EVIDENCE_ITEMS",
    "MAX_PROMPT_VERSION_CHARS",
    "MAX_PROVIDER_NAME_CHARS",
    "MAX_REASON_CODES",
    "MAX_TERM_CHARS",
    "PAGE_LABEL_DECISION_SCHEMA_VERSION",
    "PAGE_LABEL_PROMPT_VERSION",
    "TERM_DECISION_PROMPT_VERSION",
    "TERM_DECISION_SCHEMA_VERSION",
    "PageLabelChoice",
    "PageLabelDecision",
    "PageLabelProvider",
    "PageLabelRequest",
    "ProviderDecisionError",
    "ProviderEvidence",
    "ProviderProvenance",
    "TermDecision",
    "TermDecisionChoice",
    "TermDecisionProvider",
    "TermDecisionRequest",
    "page_label_decision_from_payload",
    "request_page_label",
    "request_term_decision",
    "term_decision_from_payload",
    "validate_page_label_decision",
    "validate_term_decision",
]
