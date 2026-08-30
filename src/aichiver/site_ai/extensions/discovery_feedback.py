"""Bounded, URL-free evidence from one complete HTML discovery call.

The helper reports only authoritative direct page values.  Persisted frontier
projections (``score``, ``topic_score``, and ``one_hop_score``) are deliberately
absent: they are estimates and can never become expansion gold.  The
coordinator owns the aggregate policy and turns these top values into either an
exact E1 target or grounded lower-bound telemetry after the root transaction
is known to have committed.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from site_package_sdk import FeatureVector, LearningPrediction

from aichiver.fixed_point import require_unit_interval
from aichiver.integer_limits import validate_signed_int32
from aichiver.site_ai.extensions.fast_feedback import (
    MAX_FROZEN_CHILD_VALUES,
    FastFeedbackHistory,
    FastFeedbackSelectionBranch,
)


MAX_DISCOVERY_ELIGIBLE_CHILDREN = 1_024
MAX_DISCOVERY_AUTHORITATIVE_VALUES = 64
MAX_DISCOVERY_FEEDBACK_SUMMARIES = 64
MAX_SELECTED_DISCOVERY_FEEDBACKS = 64


class DiscoverySummaryKind(str, Enum):
    EXACT = "exact"
    GROUNDED_LOWER_BOUND = "grounded_lower_bound"
    INCOMPLETE = "incomplete"


@dataclass(frozen=True, slots=True)
class SelectedDiscoveryFeedback:
    """One URL-free fast-feedback choice retained outside public SDK results."""

    url_id: int
    submission_index: int
    history: FastFeedbackHistory
    selection_branch: FastFeedbackSelectionBranch
    features: FeatureVector
    direct_prediction: LearningPrediction
    expansion_prediction: LearningPrediction
    frozen_child_values: tuple[float, ...]
    grounded_child_values: tuple[float, ...]
    selected_frozen_index: int
    selected_was_prediction_top1: bool
    top_dominance: float
    exact_after_selected: bool = False
    existing_exact_trust: float | None = None
    reservation_token: int | None = None

    def __post_init__(self) -> None:
        if validate_signed_int32(self.url_id, label="url_id") <= 0:
            raise ValueError("url_id must be positive")
        if (
            type(self.submission_index) is not int
            or not 0 <= self.submission_index < MAX_DISCOVERY_ELIGIBLE_CHILDREN
        ):
            raise ValueError("submission_index is outside the discovery batch")
        if not isinstance(self.history, FastFeedbackHistory):
            raise TypeError("history must be FastFeedbackHistory")
        if not isinstance(self.selection_branch, FastFeedbackSelectionBranch):
            raise TypeError("selection_branch must be FastFeedbackSelectionBranch")
        if type(self.features) is not FeatureVector:
            raise TypeError("features must be FeatureVector")
        if (
            type(self.direct_prediction) is not LearningPrediction
            or not self.direct_prediction.available
        ):
            raise ValueError("direct_prediction must be available")
        if type(self.expansion_prediction) is not LearningPrediction:
            raise TypeError("expansion_prediction must be LearningPrediction")
        values = self.frozen_child_values
        if type(values) is not tuple or not 1 <= len(values) <= MAX_FROZEN_CHILD_VALUES:
            raise ValueError("frozen_child_values must be a bounded tuple")
        frozen_values = tuple(
            require_unit_interval(value, label="frozen direct prediction")
            for value in values
        )
        grounded = self.grounded_child_values
        if type(grounded) is not tuple or len(grounded) > MAX_FROZEN_CHILD_VALUES:
            raise ValueError("grounded_child_values must be a bounded tuple")
        grounded_values: list[float] = []
        previous = 1.0
        for value in grounded:
            parsed = require_unit_interval(value, label="grounded child value")
            if parsed > previous:
                raise ValueError("grounded_child_values must be descending")
            grounded_values.append(parsed)
            previous = parsed
        if (
            type(self.selected_frozen_index) is not int
            or not 0 <= self.selected_frozen_index < len(values)
        ):
            raise ValueError("selected_frozen_index is outside frozen predictions")
        served_direct_value = self.direct_prediction.expected_value
        if (
            served_direct_value is None
            or frozen_values[self.selected_frozen_index]
            != float(served_direct_value)
        ):
            raise ValueError(
                "selected frozen value must match the served direct prediction"
            )
        if type(self.selected_was_prediction_top1) is not bool:
            raise TypeError("selected_was_prediction_top1 must be a boolean")
        require_unit_interval(self.top_dominance, label="top_dominance")
        if type(self.exact_after_selected) is not bool:
            raise TypeError("exact_after_selected must be a boolean")
        exact_trust = self.existing_exact_trust
        if self.exact_after_selected:
            if exact_trust is None or require_unit_interval(
                exact_trust,
                label="existing_exact_trust",
            ) <= 0.0:
                raise ValueError(
                    "exact-after-selected feedback requires positive existing trust"
                )
            expected_grounded = tuple(
                sorted(
                    (
                        value
                        for index, value in enumerate(frozen_values)
                        if index != self.selected_frozen_index
                    ),
                    reverse=True,
                )
            )
            if tuple(grounded_values) != expected_grounded:
                raise ValueError(
                    "exact-after-selected grounded values must exactly match "
                    "every non-selected frozen value"
                )
        elif exact_trust is not None:
            raise ValueError(
                "non-exact feedback must not carry existing_exact_trust"
            )
        token = self.reservation_token
        if token is not None and (
            type(token) is not int or not 1 <= token <= 2**63 - 1
        ):
            raise ValueError("reservation_token must be a positive int64 or None")


@dataclass(frozen=True, slots=True)
class DiscoveryFeedbackSummary:
    """One call-local snapshot of eligible direct HTML child evidence.

    This is deliberately call-local.  Only an operation with exactly one
    complete helper call may treat an exact summary as page-level expansion
    gold; multiple call-local exact values must never be merged or substituted
    for one canonical, de-duplicated child set.

    ``authoritative_child_values`` is descending and retains the highest 64
    observed D values.  This is enough for every supported Top-K policy while
    keeping the result independent of the coordinator's saturation constant.
    An empty eligible set is exact E1=0.  A fully observed non-empty set is
    exact; a partially observed set is a grounded lower bound; and a set with
    no authoritative observations is explicitly incomplete.
    """

    eligible_child_count: int
    authoritative_child_count: int
    authoritative_child_values: tuple[float, ...]
    label_trust: float

    def __post_init__(self) -> None:
        eligible = _count(
            self.eligible_child_count,
            label="eligible_child_count",
            maximum=MAX_DISCOVERY_ELIGIBLE_CHILDREN,
        )
        authoritative = _count(
            self.authoritative_child_count,
            label="authoritative_child_count",
            maximum=eligible,
        )
        values = self.authoritative_child_values
        if type(values) is not tuple:
            raise TypeError("authoritative_child_values must be a tuple")
        expected = min(
            authoritative,
            MAX_DISCOVERY_AUTHORITATIVE_VALUES,
        )
        if len(values) != expected:
            raise ValueError(
                "authoritative_child_values must retain every value up to its bound"
            )
        previous = 1.0
        for value in values:
            parsed = require_unit_interval(value, label="authoritative child value")
            if parsed > previous:
                raise ValueError(
                    "authoritative_child_values must be descending"
                )
            previous = parsed
        trust = require_unit_interval(self.label_trust, label="summary label_trust")
        expected_empty_trust = 1.0 if eligible == 0 else 0.0
        if authoritative == 0 and trust != expected_empty_trust:
            raise ValueError(
                "summary without child labels has invalid label_trust"
            )
        if authoritative > 0 and trust <= 0.0:
            raise ValueError(
                "summary with authoritative child labels requires positive trust"
            )

    @property
    def kind(self) -> DiscoverySummaryKind:
        if self.authoritative_child_count == self.eligible_child_count:
            return DiscoverySummaryKind.EXACT
        if self.authoritative_child_count:
            return DiscoverySummaryKind.GROUNDED_LOWER_BOUND
        return DiscoverySummaryKind.INCOMPLETE

    @property
    def exact(self) -> bool:
        return self.kind is DiscoverySummaryKind.EXACT

    @classmethod
    def from_authoritative_observations(
        cls,
        *,
        eligible_child_count: int,
        authoritative_children: tuple[tuple[float, float], ...],
    ) -> DiscoveryFeedbackSummary:
        eligible = _count(
            eligible_child_count,
            label="eligible_child_count",
            maximum=MAX_DISCOVERY_ELIGIBLE_CHILDREN,
        )
        if type(authoritative_children) is not tuple:
            raise TypeError("authoritative_children must be a tuple")
        if len(authoritative_children) > eligible:
            raise ValueError(
                "authoritative child count exceeds eligible_child_count"
            )
        observations: list[tuple[float, float]] = []
        for child in authoritative_children:
            if type(child) is not tuple or len(child) != 2:
                raise TypeError(
                    "authoritative children must be exact (value, trust) pairs"
                )
            observations.append(
                (
                    require_unit_interval(child[0], label="authoritative child value"),
                    require_unit_interval(child[1], label="authoritative child trust"),
                )
            )
        values = sorted((value for value, _trust in observations), reverse=True)
        label_trust = (
            min(trust for _value, trust in observations)
            if observations
            else (1.0 if eligible == 0 else 0.0)
        )
        return cls(
            eligible_child_count=eligible,
            authoritative_child_count=len(values),
            authoritative_child_values=tuple(
                values[:MAX_DISCOVERY_AUTHORITATIVE_VALUES]
            ),
            label_trust=label_trust,
        )


def _count(value: object, *, label: str, maximum: int) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    if not 0 <= value <= maximum:
        raise ValueError(f"{label} must be in 0..{maximum}")
    return value


__all__ = [
    "MAX_DISCOVERY_AUTHORITATIVE_VALUES",
    "MAX_DISCOVERY_ELIGIBLE_CHILDREN",
    "MAX_DISCOVERY_FEEDBACK_SUMMARIES",
    "MAX_SELECTED_DISCOVERY_FEEDBACKS",
    "DiscoveryFeedbackSummary",
    "DiscoverySummaryKind",
    "SelectedDiscoveryFeedback",
]
