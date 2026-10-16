"""Bounded next-round threshold adaptation."""

from __future__ import annotations

from dataclasses import dataclass
import math


@dataclass(frozen=True, slots=True)
class ThresholdParameters:
    """One immutable threshold-controller contract."""

    threshold_min: int
    urgency_max: int
    target_fraction: float
    adapt_rate: float
    deadband: float
    min_change_factor: float
    max_change_factor: float


@dataclass(frozen=True, slots=True)
class RoundThresholdController:
    """Immutable current threshold plus ordinary-lane round counters."""

    threshold_round: int
    recovered_round: bool = False
    considered_count: int = 0
    selected_count: int = 0

    def target_count(self, parameters: ThresholdParameters) -> int:
        """Return the soft ratio target, never a selection budget."""

        return math.ceil(self.considered_count * parameters.target_fraction)

    def next_threshold(self, parameters: ThresholdParameters) -> int:
        """Return the bounded threshold for the next complete round."""

        if self.recovered_round or self.considered_count == 0:
            return self.threshold_round

        target = self.target_count(parameters)
        ratio = (self.selected_count + 1) / (target + 1)
        if 1.0 - parameters.deadband <= ratio <= 1.0 + parameters.deadband:
            return self.threshold_round

        factor = ratio**parameters.adapt_rate
        factor = max(
            parameters.min_change_factor,
            min(parameters.max_change_factor, factor),
        )
        candidate = round(self.threshold_round * factor)
        return max(parameters.threshold_min, min(parameters.urgency_max, candidate))


__all__ = ["RoundThresholdController", "ThresholdParameters"]
