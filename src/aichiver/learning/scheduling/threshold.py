"""Bounded next-round threshold adaptation."""

from __future__ import annotations

from dataclasses import dataclass, replace
import math

from aichiver.fixed_point import require_exact_int, require_finite_number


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

    def __post_init__(self) -> None:
        minimum = require_exact_int(self.threshold_min, label="threshold_min")
        maximum = require_exact_int(self.urgency_max, label="urgency_max")
        if minimum < 0:
            raise ValueError("threshold_min must be non-negative")
        if maximum < minimum:
            raise ValueError("urgency_max must be at least threshold_min")
        target_fraction = require_finite_number(
            self.target_fraction,
            label="target_fraction",
        )
        if not 0.0 < target_fraction <= 1.0:
            raise ValueError("target_fraction must be in (0, 1]")
        adapt_rate = require_finite_number(self.adapt_rate, label="adapt_rate")
        if not 0.0 < adapt_rate <= 1.0:
            raise ValueError("adapt_rate must be in (0, 1]")
        deadband = require_finite_number(self.deadband, label="deadband")
        if not 0.0 <= deadband < 1.0:
            raise ValueError("deadband must be in [0, 1)")
        minimum_factor = require_finite_number(
            self.min_change_factor,
            label="min_change_factor",
        )
        maximum_factor = require_finite_number(
            self.max_change_factor,
            label="max_change_factor",
        )
        if not 0.0 < minimum_factor <= 1.0:
            raise ValueError("min_change_factor must be in (0, 1]")
        if maximum_factor < 1.0:
            raise ValueError("max_change_factor must be at least one")
        object.__setattr__(self, "target_fraction", target_fraction)
        object.__setattr__(self, "adapt_rate", adapt_rate)
        object.__setattr__(self, "deadband", deadband)
        object.__setattr__(self, "min_change_factor", minimum_factor)
        object.__setattr__(self, "max_change_factor", maximum_factor)


@dataclass(frozen=True, slots=True)
class RoundThresholdController:
    """Immutable current threshold plus ordinary-lane round counters."""

    threshold_round: int
    recovered_round: bool = False
    considered_count: int = 0
    selected_count: int = 0

    def __post_init__(self) -> None:
        threshold = require_exact_int(self.threshold_round, label="threshold_round")
        if threshold < 0:
            raise ValueError("threshold_round must be non-negative")
        if type(self.recovered_round) is not bool:
            raise TypeError("recovered_round must be a boolean")
        considered = _nonnegative_count(
            self.considered_count,
            label="considered_count",
        )
        selected = _nonnegative_count(
            self.selected_count,
            label="selected_count",
        )
        if selected > considered:
            raise ValueError("selected_count must not exceed considered_count")

    def observe_ordinary(self, *, selected: bool) -> RoundThresholdController:
        """Return counters after one ordinary candidate; fast lane never calls this."""

        if type(selected) is not bool:
            raise TypeError("selected must be a boolean")
        return replace(
            self,
            considered_count=self.considered_count + 1,
            selected_count=self.selected_count + int(selected),
        )

    def target_count(self, parameters: ThresholdParameters) -> int:
        """Return the soft ratio target, never a selection budget."""

        policy = _parameters(parameters)
        return math.ceil(self.considered_count * policy.target_fraction)

    def next_threshold(self, parameters: ThresholdParameters) -> int:
        """Return the bounded threshold for the next complete round."""

        policy = _parameters(parameters)
        if not policy.threshold_min <= self.threshold_round <= policy.urgency_max:
            raise ValueError("threshold_round is outside the configured range")
        if self.recovered_round or self.considered_count == 0:
            return self.threshold_round

        target = self.target_count(policy)
        ratio = (self.selected_count + 1) / (target + 1)
        if 1.0 - policy.deadband <= ratio <= 1.0 + policy.deadband:
            return self.threshold_round

        factor = ratio**policy.adapt_rate
        factor = max(
            policy.min_change_factor,
            min(policy.max_change_factor, factor),
        )
        candidate = round(self.threshold_round * factor)
        return max(policy.threshold_min, min(policy.urgency_max, candidate))


def _parameters(value: object) -> ThresholdParameters:
    if type(value) is not ThresholdParameters:
        raise TypeError("parameters must be ThresholdParameters")
    return value


def _nonnegative_count(value: object, *, label: str) -> int:
    result = require_exact_int(value, label=label)
    if result < 0:
        raise ValueError(f"{label} must be non-negative")
    return result


__all__ = ["RoundThresholdController", "ThresholdParameters"]
