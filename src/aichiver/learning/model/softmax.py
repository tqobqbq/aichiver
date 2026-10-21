"""Three-class softmax with sparse FTRL-proximal coordinates.

The coordinate gradient is p(class) - target(class), so the heads jointly
optimize multiclass cross entropy rather than three binary logistic losses.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from threading import RLock
from typing import Iterable

from aichiver.learning.model.ftrl import (
    ModelPrediction,
    SparseFtrlModel,
    _PreparedUpdate,
    _feature_support,
    _unique_indices,
    validate_sample_weight,
)
from aichiver.learning.model.schemas import ExtractorFeatureSchema


CLASS_NAMES = ("strong", "weak", "irrelevant")
ClassProbabilities = tuple[float, float, float]


def validate_class_target(value: object) -> ClassProbabilities:
    if not isinstance(value, (tuple, list)) or len(value) != 3:
        raise ValueError("direct target must contain strong, weak, irrelevant probabilities")
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        raise ValueError("class probabilities must be finite numbers")
    target = tuple(float(item) for item in value)
    if any(not math.isfinite(item) or not 0.0 <= item <= 1.0 for item in target):
        raise ValueError("class probabilities must be in [0, 1]")
    if not math.isclose(math.fsum(target), 1.0, abs_tol=1e-9):
        raise ValueError("class probabilities must sum to one")
    return target


@dataclass(slots=True)
class SparseSoftmaxFtrlModel:
    coordinates: tuple[SparseFtrlModel, SparseFtrlModel, SparseFtrlModel]
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        if len(self.coordinates) != 3:
            raise ValueError("softmax needs three class coordinates")
        first = self.coordinates[0]
        for coordinate in self.coordinates:
            if coordinate.feature_schema != first.feature_schema or (
                coordinate.alpha, coordinate.beta, coordinate.l1, coordinate.l2,
                coordinate.update_count, coordinate.independent_count,
            ) != (
                first.alpha, first.beta, first.l1, first.l2,
                first.update_count, first.independent_count,
            ):
                raise ValueError("softmax coordinate contracts and counters must match")

    @property
    def feature_schema(self) -> ExtractorFeatureSchema:
        return self.coordinates[0].feature_schema

    @property
    def update_count(self) -> int:
        return self.coordinates[0].update_count

    @property
    def independent_count(self) -> int:
        return self.coordinates[0].independent_count

    def predict(self, x: Iterable[int]) -> ClassProbabilities:
        indices = _unique_indices(x, feature_schema=self.feature_schema)
        with self._lock:
            return self._probabilities_unlocked(indices)

    def update(
        self,
        x: Iterable[int],
        target: ClassProbabilities,
        *,
        sample_weight: float = 1.0,
        independent_label: bool = True,
    ) -> ClassProbabilities:
        target = validate_class_target(target)
        weight = validate_sample_weight(sample_weight)
        indices = _unique_indices(x, feature_schema=self.feature_schema)
        with self._lock:
            updates = self._prepare_update_unlocked(
                indices, target, weight, independent_label=independent_label,
            )
            self._apply_update_unlocked(updates)
            return tuple(update.prediction for update in updates)

    def _probabilities_unlocked(self, indices: tuple[int, ...]) -> ClassProbabilities:
        margins = [math.fsum(head._weight(index) for index in indices) for head in self.coordinates]
        largest = max(margins)
        exponentials = [math.exp(margin - largest) for margin in margins]
        total = math.fsum(exponentials)
        return tuple(value / total for value in exponentials)

    def _predict_grouped(
        self, indices: tuple[int, ...], groups: tuple[tuple[int, ...], ...],
    ) -> ModelPrediction:
        with self._lock:
            probabilities = self._probabilities_unlocked(indices)
            evidence, support = _feature_support(self.coordinates[0].feature_observations, groups)
            confidence = math.fsum(
                head._confidence_unlocked(support) for head in self.coordinates
            ) / 3.0
            return ModelPrediction(
                expected_reward=probabilities[0] + probabilities[1],
                confidence=confidence,
                evidence_count=evidence,
                feature_support=support,
                class_probabilities=probabilities,
            )

    def _prepare_update_unlocked(
        self,
        indices: tuple[int, ...],
        target: ClassProbabilities,
        sample_weight: float,
        *,
        independent_label: bool = True,
    ) -> tuple[_PreparedUpdate, ...]:
        probabilities = self._probabilities_unlocked(indices)
        return tuple(
            head._prepare_update_unlocked(
                indices, outcome, sample_weight,
                independent_label=independent_label, prediction=probability,
            )
            for head, probability, outcome in zip(self.coordinates, probabilities, target, strict=True)
        )

    def _apply_update_unlocked(self, updates: tuple[_PreparedUpdate, ...]) -> None:
        for head, update in zip(self.coordinates, updates, strict=True):
            head._apply_update_unlocked(update)

    def discard_features(self, indices: Iterable[int]) -> None:
        indices = tuple(indices)
        with self._lock:
            for head in self.coordinates:
                head.discard_features(indices)
