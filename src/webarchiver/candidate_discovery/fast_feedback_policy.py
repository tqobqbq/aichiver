from __future__ import annotations

import math
from dataclasses import dataclass
from threading import RLock
from typing import Mapping

from webarchiver.candidate_discovery.config import (
    FastFeedbackProbabilities,
    cached_url_filter_policy,
)
from webarchiver.candidate_discovery.types import FastFeedbackClass


_FIELDS = frozenset(item.value for item in FastFeedbackClass)


@dataclass(frozen=True, slots=True)
class FastFeedbackProbabilitySnapshot:
    """One immutable generation read exactly once by a page-level choice."""

    generation: int
    probabilities: FastFeedbackProbabilities

    def probability_for(self, target_class: FastFeedbackClass) -> float:
        return float(getattr(self.probabilities, target_class.value))

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": "hard-priority-fast-feedback-probabilities-v1",
            "scope": "single_process_memory",
            "persistent": False,
            "generation": self.generation,
            "probabilities": self.probabilities.as_dict(),
        }


class FastFeedbackProbabilityController:
    """Atomically replaces the three runtime gates without rebuilding models."""

    def __init__(self, probabilities: FastFeedbackProbabilities) -> None:
        self._lock = RLock()
        self._snapshot = FastFeedbackProbabilitySnapshot(1, probabilities)

    def snapshot(self) -> FastFeedbackProbabilitySnapshot:
        with self._lock:
            return self._snapshot

    def update(self, values: Mapping[str, object]) -> FastFeedbackProbabilitySnapshot:
        unknown = sorted(set(values) - _FIELDS)
        if unknown:
            raise ValueError("unknown fast-feedback probability fields: " + ", ".join(unknown))
        if not values:
            return self.snapshot()
        with self._lock:
            merged = self._snapshot.probabilities.as_dict()
            merged.update({key: _probability(value, key) for key, value in values.items()})
            self._snapshot = FastFeedbackProbabilitySnapshot(
                self._snapshot.generation + 1,
                FastFeedbackProbabilities(**merged),
            )
            return self._snapshot

    def replace(self, probabilities: FastFeedbackProbabilities) -> FastFeedbackProbabilitySnapshot:
        with self._lock:
            self._snapshot = FastFeedbackProbabilitySnapshot(
                self._snapshot.generation + 1,
                probabilities,
            )
            return self._snapshot


def static_probability_snapshot(
    probabilities: FastFeedbackProbabilities,
) -> FastFeedbackProbabilitySnapshot:
    """Generation zero denotes an explicitly injected, non-runtime policy."""

    return FastFeedbackProbabilitySnapshot(0, probabilities)


def _probability(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number")
    result = float(value)
    if not math.isfinite(result) or not 0.0 <= result <= 1.0:
        raise ValueError(f"{name} must be in [0, 1]")
    return result


RUNTIME_FAST_FEEDBACK_PROBABILITIES = FastFeedbackProbabilityController(
    cached_url_filter_policy().fast_feedback_probabilities
)


__all__ = [
    "FastFeedbackProbabilityController",
    "FastFeedbackProbabilitySnapshot",
    "RUNTIME_FAST_FEEDBACK_PROBABILITIES",
    "static_probability_snapshot",
]
