"""Neutral page-value observations shared across runtime and learning planes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from site_package_sdk.state import LearningPrediction


class PageRewardSource(str, Enum):
    HUMAN = "human"
    LLM = "llm"
    PAGE_MODEL = "page_model"


@dataclass(frozen=True, slots=True)
class PageRewardObservation:
    """One content-valid D with explicit trust and optional model lineage.

    Human/LLM values come from the authoritative append-only page label.
    Page-model values retain the exact served prediction so settlement can
    apply its trust as sample weight without upgrading a soft label to gold.
    """

    value: float
    trust: float
    source: PageRewardSource
    served_prediction: LearningPrediction | None = None
    authority_label_id: int | None = None

    @property
    def authoritative(self) -> bool:
        return self.source in {PageRewardSource.HUMAN, PageRewardSource.LLM}

    @classmethod
    def from_page_prediction(
        cls,
        prediction: LearningPrediction,
    ) -> PageRewardObservation | None:
        if not prediction.available or prediction.trust == 0.0:
            return None
        return cls(
            value=prediction.expected_value,
            trust=prediction.trust,
            source=PageRewardSource.PAGE_MODEL,
            served_prediction=prediction,
        )


AuthoritativePageRewardResolver = Callable[
    [tuple[int, ...]], tuple[PageRewardObservation | None, ...]
]


__all__ = [
    "AuthoritativePageRewardResolver",
    "PageRewardObservation",
    "PageRewardSource",
]
