"""Neutral page-value observations shared across runtime and learning planes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from aichiver.fixed_point import require_unit_interval
from aichiver.integer_limits import validate_signed_int32

if TYPE_CHECKING:
    from aichiver_site_package_sdk.state import LearningPrediction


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

    def __post_init__(self) -> None:
        value = require_unit_interval(self.value, label="page reward value")
        trust = require_unit_interval(self.trust, label="page reward trust")
        object.__setattr__(self, "value", value)
        object.__setattr__(self, "trust", trust)
        if not isinstance(self.source, PageRewardSource):
            raise TypeError("page reward source must be PageRewardSource")
        prediction = self.served_prediction
        if self.source is PageRewardSource.PAGE_MODEL:
            if (
                type(prediction) is not _learning_prediction_type()
                or not prediction.available
            ):
                raise ValueError(
                    "page-model reward requires an available served prediction"
                )
            if prediction.expected_value != value or prediction.trust != trust:
                raise ValueError("page-model reward must match its served prediction")
            if self.authority_label_id is not None:
                raise ValueError("page-model reward has no authority label id")
            return
        if prediction is not None:
            raise ValueError("authoritative page reward has no model prediction")
        if trust <= 0.0:
            raise ValueError("authoritative page reward requires positive trust")
        label_id = self.authority_label_id
        if label_id is None:
            raise ValueError("authoritative page reward requires its label id")
        if validate_signed_int32(label_id, label="authority_label_id") <= 0:
            raise ValueError("authority_label_id must be positive")

    @property
    def authoritative(self) -> bool:
        return self.source in {PageRewardSource.HUMAN, PageRewardSource.LLM}

    @classmethod
    def from_page_prediction(
        cls,
        prediction: LearningPrediction,
    ) -> PageRewardObservation | None:
        if type(prediction) is not _learning_prediction_type():
            raise TypeError("prediction must be LearningPrediction")
        if not prediction.available or prediction.trust == 0.0:
            return None
        return cls(
            value=float(prediction.expected_value),
            trust=prediction.trust,
            source=PageRewardSource.PAGE_MODEL,
            served_prediction=prediction,
        )


class AuthoritativePageRewardResolver(Protocol):
    """Batch port injected into the transaction-bound URL context."""

    def resolve_authoritative_page_rewards(
        self,
        url_ids: tuple[int, ...],
    ) -> tuple[PageRewardObservation | None, ...]: ...


def _learning_prediction_type() -> type[LearningPrediction]:
    # Importing any SDK submodule executes the package initializer first.  Keep
    # that import off this neutral module's initialization path because the SDK
    # default hooks also import PageRewardObservation.
    from aichiver_site_package_sdk.state import LearningPrediction

    return LearningPrediction


__all__ = [
    "AuthoritativePageRewardResolver",
    "PageRewardObservation",
    "PageRewardSource",
]
