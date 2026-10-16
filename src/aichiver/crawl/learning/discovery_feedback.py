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

    @property
    def kind(self) -> DiscoverySummaryKind:
        if self.authoritative_child_count == self.eligible_child_count:
            return DiscoverySummaryKind.EXACT
        if self.authoritative_child_count:
            return DiscoverySummaryKind.GROUNDED_LOWER_BOUND
        return DiscoverySummaryKind.INCOMPLETE

    @classmethod
    def from_authoritative_observations(
        cls,
        *,
        eligible_child_count: int,
        authoritative_children: tuple[tuple[float, float], ...],
    ) -> DiscoveryFeedbackSummary:
        """Summarize ``(value, trust)`` labels; the least trusted label bounds the set."""
        values = sorted((value for value, _trust in authoritative_children), reverse=True)
        return cls(
            eligible_child_count=eligible_child_count,
            authoritative_child_count=len(values),
            authoritative_child_values=tuple(values[:MAX_DISCOVERY_AUTHORITATIVE_VALUES]),
            label_trust=min(
                (trust for _value, trust in authoritative_children),
                default=1.0 if eligible_child_count == 0 else 0.0,
            ),
        )


__all__ = [
    "MAX_DISCOVERY_AUTHORITATIVE_VALUES",
    "MAX_DISCOVERY_ELIGIBLE_CHILDREN",
    "MAX_DISCOVERY_FEEDBACK_SUMMARIES",
    "MAX_SELECTED_DISCOVERY_FEEDBACKS",
    "DiscoveryFeedbackSummary",
    "DiscoverySummaryKind",
    "SelectedDiscoveryFeedback",
]
