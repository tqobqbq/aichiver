"""History-priority selection and one-hop learning decisions for the URL frontier."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import Enum
import random

from site_package_sdk import LearningPrediction

from aichiver.link_value import exact_expansion_weight


class FastFeedbackHistory(str, Enum):
    """Pre-submission durable history used by the fixed selector."""

    EXISTING_UNFETCHED = "existing_unfetched"
    NEW = "new"
    EXISTING_FETCHED = "existing_fetched"


_HISTORY_PRIORITY = {
    FastFeedbackHistory.EXISTING_UNFETCHED: 2,
    FastFeedbackHistory.NEW: 1,
    FastFeedbackHistory.EXISTING_FETCHED: 0,
}


@dataclass(frozen=True, slots=True)
class FastFeedbackCandidate:
    """One URL-free selector row identified only by its batch index."""

    candidate_index: int
    history: FastFeedbackHistory


def select_fast_feedback(
    candidates: Sequence[FastFeedbackCandidate],
    *,
    fast_feedback_probability: float,
    uniform_exploration_probability: float,
    rng: random.Random | None = None,
) -> int | None:
    """Gate fast feedback, then return the index of one candidate.

    Exploration samples uniformly from every candidate. Otherwise sampling is
    uniform within the highest non-empty history class, in the fixed order
    ``EXISTING_UNFETCHED > NEW > EXISTING_FETCHED``.
    """

    source = random if rng is None else rng
    if not candidates or source.random() >= fast_feedback_probability:
        return None
    if source.random() >= uniform_exploration_probability:
        best = max(_HISTORY_PRIORITY[candidate.history] for candidate in candidates)
        candidates = [candidate for candidate in candidates if _HISTORY_PRIORITY[candidate.history] == best]
    return candidates[source.randrange(len(candidates))].candidate_index


@dataclass(frozen=True, slots=True)
class OneHopParentFrame:
    """Exactly one parent edge and bounded, observed child values.

    Only ``grounded_child_values`` may contribute to a training target.
    This type has no ancestor, recursive frame, or path-decay field.
    """

    parent_features: tuple[int, ...]
    served_expansion_prediction: LearningPrediction
    exact_after_selected: bool = False
    existing_exact_trust: float | None = None
    grounded_child_values: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class FastFeedbackTicket:
    """One current direct edge plus at most one non-recursive parent frame."""

    url_id: int
    current_features: tuple[int, ...]
    direct_prediction: LearningPrediction
    expansion_prediction: LearningPrediction
    parent_frame: OneHopParentFrame | None = None
    discovery_prediction: LearningPrediction = field(default_factory=LearningPrediction.unavailable)


@dataclass(frozen=True, slots=True)
class DirectUpdateDecision:
    features: tuple[int, ...]
    target_value: tuple[float, float, float]
    sample_weight: float
    served_prediction: LearningPrediction
    independent_label: bool = True


class OneHopSettlementKind(str, Enum):
    EXACT_UPDATE = "exact_update"
    LOWER_BOUND_TELEMETRY = "lower_bound_telemetry"
    SOFT_OBSERVED_UPDATE = "soft_observed_update"
    NO_UPDATE = "no_update"


@dataclass(frozen=True, slots=True)
class OneHopSettlementDecision:
    kind: OneHopSettlementKind
    features: tuple[int, ...]
    target_value: float | None = None
    sample_weight: float = 0.0
    served_prediction: LearningPrediction | None = None
    independent_label: bool = True

    @property
    def updates_model(self) -> bool:
        return self.kind in {OneHopSettlementKind.EXACT_UPDATE, OneHopSettlementKind.SOFT_OBSERVED_UPDATE}


def decide_immediate_exact_one_hop(
    ticket: FastFeedbackTicket, *, exact_value: float, label_trust: float,
) -> OneHopSettlementDecision:
    """Decide an exact source-page E1 sample (including no-children E1=0)."""

    weight = exact_expansion_weight(label_trust)
    if weight == 0.0:
        return OneHopSettlementDecision(OneHopSettlementKind.NO_UPDATE, ticket.current_features)
    return OneHopSettlementDecision(
        OneHopSettlementKind.EXACT_UPDATE, ticket.current_features,
        target_value=exact_value, sample_weight=weight, served_prediction=ticket.expansion_prediction,
    )


def decide_parent_frame_one_hop(
    frame: OneHopParentFrame,
    *,
    child_page_value_trust: float,
    observed_aggregate: float,
    lower_bound_saturated: bool,
    weak_expansion_scale: float,
    weak_expansion_min_weight: float,
    independent_label: bool = True,
) -> OneHopSettlementDecision:
    """Train only when every child has an actually observed value.

    A fetched child's page-model output is a low-weight soft observation, not
    independent calibration evidence. Partial observations remain telemetry:
    the scalar head has no censored loss for a lower-bound target.
    """

    features = frame.parent_features
    if not frame.exact_after_selected:
        kind = (
            OneHopSettlementKind.LOWER_BOUND_TELEMETRY
            if lower_bound_saturated else OneHopSettlementKind.NO_UPDATE
        )
        return OneHopSettlementDecision(kind, features)
    weight = exact_expansion_weight(frame.existing_exact_trust, child_page_value_trust)
    kind = OneHopSettlementKind.EXACT_UPDATE
    if not independent_label:
        kind = OneHopSettlementKind.SOFT_OBSERVED_UPDATE
        weight *= weak_expansion_scale
        if weight < weak_expansion_min_weight:
            weight = 0.0
    if weight == 0.0:
        return OneHopSettlementDecision(OneHopSettlementKind.NO_UPDATE, features)
    return OneHopSettlementDecision(
        kind, features, target_value=observed_aggregate, sample_weight=weight,
        served_prediction=frame.served_expansion_prediction,
        independent_label=independent_label,
    )


__all__ = [
    "DirectUpdateDecision",
    "FastFeedbackCandidate",
    "FastFeedbackHistory",
    "FastFeedbackTicket",
    "OneHopParentFrame",
    "OneHopSettlementDecision",
    "OneHopSettlementKind",
    "decide_immediate_exact_one_hop",
    "decide_parent_frame_one_hop",
    "select_fast_feedback",
]
