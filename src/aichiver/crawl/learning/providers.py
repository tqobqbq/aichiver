"""Strict, bounded contracts for human/LLM learning decisions.

Provider failures are exceptions, never synthetic negative labels. Unknown
labels never enter their corresponding training target. Only two short enums
are requested from the LLM; provenance is supplied by the host.
LLM output is validated once, when it is parsed.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Annotated, Protocol

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

from aichiver.db.enums import PageDiscoveryLabel, PageLabelSource, TopicPageLabel
from aichiver.learning.topic.features import PageFeatureExtraction


PAGE_LABEL_DECISION_SCHEMA_VERSION = "page-label-decision-v2"
PAGE_LABEL_PROMPT_VERSION = "page-label-rubric-v5"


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
class PageLabelRequest:
    """Current page evidence; identity is never included in the model ``X``."""

    url_id: int
    features: PageFeatureExtraction
    automatic: bool = False
    capture_id: int | None = None

    @property
    def skip_reason(self) -> str | None:
        return self.features.label_skip_reason or (
            None if self.features.has_sufficient_label_evidence else "insufficient_evidence"
        )

    def prompt_payload(self) -> dict[str, object]:
        """Inline extracted text, with anchor text but no link targets or state."""
        return {
            "text": self.features.label_text or self.features.readable_text,
        }


@dataclass(frozen=True, slots=True)
class PageLabelDecision:
    label: PageLabelChoice
    provenance: ProviderProvenance
    discovery: PageDiscoveryLabel = PageDiscoveryLabel.UNKNOWN
    on_outcome: Callable[[dict], None] | None = field(default=None, compare=False, repr=False)

    def record_outcome(self, **outcome) -> None:
        if self.on_outcome is not None:
            self.on_outcome(outcome)

    @property
    def should_persist(self) -> bool:
        return self.label is not PageLabelChoice.ABSTAIN or self.discovery is not PageDiscoveryLabel.UNKNOWN

    @property
    def persistent_label(self) -> TopicPageLabel | None:
        return TopicPageLabel(self.label.value) if self.label is not PageLabelChoice.ABSTAIN else None


class PageLabelProvider(Protocol):
    def label(self, request: PageLabelRequest) -> PageLabelDecision: ...

    def concurrency_limit(self) -> int: ...


class PageLabelOutput(BaseModel):
    """The one wire contract used for provider schema and final parsing.

    Inline enum schemas avoid `$ref` sibling keywords rejected by strict structured-output providers.
    """

    model_config = ConfigDict(extra="forbid", strict=True)
    direct: Annotated[
        PageLabelChoice,
        WithJsonSchema({
            "type": "string",
            "enum": [choice.value for choice in PageLabelChoice],
            "title": "主题直接相关性 (direct)",
            "x-enum-labels": {
                "strong": "强相关 (strong)",
                "weak": "弱相关 (weak)",
                "irrelevant": "无关 (irrelevant)",
                "abstain": "弃权 (abstain)",
            },
        }),
    ] = Field(strict=False)
    discovery: Annotated[
        PageDiscoveryLabel,
        WithJsonSchema({
            "type": "string",
            "enum": [choice.value for choice in PageDiscoveryLabel],
            "title": "链接发现价值 (discovery)",
            "x-enum-labels": {
                "useful": "有发现价值 (useful)",
                "not_useful": "无发现价值 (not_useful)",
                "unknown": "不确定 (unknown)",
            },
        }),
    ] = Field(strict=False)


def human_page_label_decision(
    label: PageLabelChoice, discovery: PageDiscoveryLabel = PageDiscoveryLabel.UNKNOWN,
) -> PageLabelDecision:
    """Record the operator's choice; review validates current evidence and identity."""
    return PageLabelDecision(
        label=label,
        provenance=ProviderProvenance(
            source=PageLabelSource.HUMAN, provider="operator-ui", model=None,
            prompt_version=PAGE_LABEL_PROMPT_VERSION,
        ),
        discovery=discovery,
    )


__all__ = [
    "PAGE_LABEL_DECISION_SCHEMA_VERSION",
    "PAGE_LABEL_PROMPT_VERSION",
    "PageLabelChoice",
    "PageLabelDecision",
    "PageLabelOutput",
    "PageLabelProvider",
    "PageLabelProviderClosed",
    "PageLabelRequest",
    "ProviderDecisionError",
    "ProviderProvenance",
]
