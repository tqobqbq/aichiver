from __future__ import annotations

import math
from dataclasses import dataclass, field
from threading import RLock
from typing import Iterable

from aichiver.learning.model.schemas import ExtractorFeatureSchema


DEFAULT_ALPHA = 0.05
DEFAULT_BETA = 1.0
DEFAULT_L1 = 0.0
DEFAULT_L2 = 1.0

_CONFIDENCE_EVIDENCE_SCALE = 8.0
_CONFIDENCE_UPDATE_SCALE = 32.0


@dataclass(frozen=True, slots=True)
class _PreparedUpdate:
    prediction: float
    coordinate_updates: tuple[tuple[int, float, float], ...]
    new_absolute_error_sum: float
    correct: bool
    apply: bool
    independent_label: bool


@dataclass(frozen=True, slots=True)
class ModelPrediction:
    """A reward prediction plus an evidence-backed reliability proxy."""

    expected_reward: float
    confidence: float
    evidence_count: int
    feature_support: float
    class_probabilities: tuple[float, float, float] | None = None


@dataclass(slots=True)
class SparseFtrlModel:
    """FTRL-proximal logistic model over exact sparse feature identities."""

    feature_schema: ExtractorFeatureSchema
    alpha: float = DEFAULT_ALPHA
    beta: float = DEFAULT_BETA
    l1: float = DEFAULT_L1
    l2: float = DEFAULT_L2
    z: dict[int, float] = field(default_factory=dict)
    n: dict[int, float] = field(default_factory=dict)
    feature_observations: dict[int, int] = field(default_factory=dict)
    update_count: int = 0
    independent_count: int = 0
    correct_count: int = 0
    absolute_error_sum: float = 0.0
    _lock: RLock = field(default_factory=RLock)

    def __post_init__(self) -> None:
        if type(self.feature_schema) is not ExtractorFeatureSchema:
            raise TypeError("feature_schema must be an ExtractorFeatureSchema")
        self.alpha = _positive_finite(self.alpha, label="alpha")
        self.beta = _nonnegative_finite(self.beta, label="beta")
        self.l1 = _nonnegative_finite(self.l1, label="l1")
        self.l2 = _nonnegative_finite(self.l2, label="l2")
        self.update_count = _nonnegative_int(self.update_count, label="update_count")
        self.independent_count = _nonnegative_int(self.independent_count, label="independent_count")
        if self.independent_count > self.update_count:
            raise ValueError("independent_count cannot exceed update_count")
        self.correct_count = _nonnegative_int(self.correct_count, label="correct_count")
        if self.correct_count > self.independent_count:
            raise ValueError("correct_count cannot exceed independent_count")
        self.absolute_error_sum = _nonnegative_finite(
            self.absolute_error_sum,
            label="absolute_error_sum",
        )
        if self.absolute_error_sum > self.independent_count + 1e-6:
            raise ValueError("absolute_error_sum cannot exceed independent_count")
        _validate_state_maps(self)

    def predict(self, x: Iterable[int]) -> float:
        with self._lock:
            return self._predict_unlocked(
                _unique_indices(x, feature_schema=self.feature_schema)
            )

    def predict_with_confidence(
        self,
        indices: tuple[int, ...],
    ) -> ModelPrediction:
        indices, groups = self.feature_schema.group_indices(indices)
        return self._predict_grouped(indices, groups)

    def _predict_grouped(
        self, indices: tuple[int, ...], groups: tuple[tuple[int, ...], ...],
    ) -> ModelPrediction:
        with self._lock:
            expected_reward = self._predict_unlocked(indices)
            evidence_count, feature_support = (
                _feature_support(
                    self.feature_observations,
                    groups,
                )
            )
            confidence = self._confidence_unlocked(feature_support)
        return ModelPrediction(
            expected_reward=expected_reward,
            confidence=confidence,
            evidence_count=evidence_count,
            feature_support=feature_support,
        )

    def update(
        self,
        x: Iterable[int],
        reward: float,
        *,
        sample_weight: float = 1.0,
        independent_label: bool = True,
    ) -> float:
        reward_value = float(reward)
        if not math.isfinite(reward_value):
            raise ValueError("reward must be finite")
        weight = validate_sample_weight(sample_weight)
        bounded_reward = max(0.0, min(1.0, reward_value))
        indices = _unique_indices(x, feature_schema=self.feature_schema)
        with self._lock:
            prepared = self._prepare_update_unlocked(
                indices,
                bounded_reward,
                weight,
                independent_label=independent_label,
            )
            self._apply_update_unlocked(prepared)
            return prepared.prediction

    def _prepare_update_unlocked(
        self,
        indices: tuple[int, ...],
        bounded_reward: float,
        sample_weight: float,
        *,
        independent_label: bool = True,
        prediction: float | None = None,
    ) -> _PreparedUpdate:
        if prediction is None:
            prediction = self._predict_unlocked(indices)
        if sample_weight == 0.0:
            return _PreparedUpdate(
                prediction=prediction,
                coordinate_updates=(),
                new_absolute_error_sum=self.absolute_error_sum,
                correct=False,
                apply=False,
                independent_label=independent_label,
            )
        gradient = sample_weight * (prediction - bounded_reward)
        squared_gradient = gradient * gradient
        if not math.isfinite(gradient) or not math.isfinite(squared_gradient):
            raise ValueError("sample_weight is too large for a finite update")

        coordinate_updates: list[tuple[int, float, float]] = []
        for index in indices:
            old_n = self.n.get(index, 0.0)
            new_n = old_n + squared_gradient
            if not math.isfinite(new_n):
                raise ValueError("sample_weight is too large for a finite update")
            sigma = (math.sqrt(new_n) - math.sqrt(old_n)) / self.alpha
            new_z = self.z.get(index, 0.0) + gradient - sigma * self._weight(index)
            if not math.isfinite(sigma) or not math.isfinite(new_z):
                raise ValueError("sample_weight is too large for a finite update")
            coordinate_updates.append((index, new_z, new_n))

        new_absolute_error_sum = self.absolute_error_sum + (
            abs(prediction - bounded_reward) if independent_label else 0.0
        )
        if not math.isfinite(new_absolute_error_sum):
            raise ValueError("model error telemetry cannot remain finite")
        return _PreparedUpdate(
            prediction=prediction,
            coordinate_updates=tuple(coordinate_updates),
            new_absolute_error_sum=new_absolute_error_sum,
            correct=independent_label and (prediction >= 0.5) == (bounded_reward >= 0.5),
            apply=True,
            independent_label=independent_label,
        )

    def _apply_update_unlocked(self, prepared: _PreparedUpdate) -> None:
        if not prepared.apply:
            return
        if prepared.correct:
            self.correct_count += 1
        self.independent_count += int(prepared.independent_label)
        self.absolute_error_sum = prepared.new_absolute_error_sum
        for index, new_z, new_n in prepared.coordinate_updates:
            self.z[index] = new_z
            self.n[index] = new_n
            if prepared.independent_label:
                self.feature_observations[index] = (
                    self.feature_observations.get(index, 0) + 1
                )
        self.update_count += 1

    def _predict_unlocked(self, indices: tuple[int, ...]) -> float:
        margin = sum(self._weight(index) for index in indices)
        return 1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, margin))))

    def _confidence_unlocked(self, feature_support: float) -> float:
        if self.independent_count <= 0 or feature_support <= 0.0:
            return 0.0
        update_support = 1.0 - math.exp(-self.independent_count / _CONFIDENCE_UPDATE_SCALE)
        accuracy = (self.correct_count + 1.0) / (self.independent_count + 2.0)
        mae_reliability = 1.0 - min(1.0, self.absolute_error_sum / self.independent_count)
        reliability = 0.5 * accuracy + 0.5 * mae_reliability
        return max(0.0, min(1.0, feature_support * update_support * reliability))

    def _weight(self, index: int) -> float:
        z_value = self.z.get(index, 0.0)
        if abs(z_value) <= self.l1:
            return 0.0
        sign = -1.0 if z_value < 0 else 1.0
        denominator = (
            self.beta + math.sqrt(self.n.get(index, 0.0))
        ) / self.alpha + self.l2
        return -(z_value - sign * self.l1) / denominator

    @property
    def coordinates(self) -> tuple[SparseFtrlModel, ...]:
        return (self,)

    def discard_features(self, indices: Iterable[int]) -> None:
        """Remove exact feature parameters without changing unrelated FTRL state."""
        with self._lock:
            for index in indices:
                self.z.pop(index, None)
                self.n.pop(index, None)
                self.feature_observations.pop(index, None)


def validate_sample_weight(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("sample_weight must be a number")
    weight = float(value)
    if not math.isfinite(weight):
        raise ValueError("sample_weight must be finite")
    if weight < 0.0:
        raise ValueError("sample_weight must be non-negative")
    return weight


def _unique_indices(
    values: Iterable[int],
    *,
    feature_schema: ExtractorFeatureSchema,
) -> tuple[int, ...]:
    indices: list[int] = []
    seen: set[int] = set()
    for value in values:
        if not feature_schema.accepts_index(value):
            raise ValueError(
                "feature index is invalid or belongs to another extractor schema"
            )
        if value not in seen:
            seen.add(value)
            indices.append(value)
    return tuple(indices)


def _feature_support(
    observations: dict[int, int],
    groups: tuple[tuple[int, ...], ...],
) -> tuple[int, float]:
    if not groups:
        return 0, 0.0
    channel_rows = [
        _channel_support([observations.get(index, 0) for index in group])
        for group in groups
    ]

    evidence_count = min(row[0] for row in channel_rows)
    feature_support = _geometric_mean(row[1] for row in channel_rows)
    return evidence_count, feature_support


def _channel_support(counts: list[int]) -> tuple[int, float]:
    ordered = sorted(counts)
    evidence_count = ordered[(len(ordered) - 1) // 2]
    coverage = sum(count > 0 for count in counts) / len(counts)
    mean_support = sum(
        1.0 - math.exp(-count / _CONFIDENCE_EVIDENCE_SCALE)
        for count in counts
    ) / len(counts)
    return evidence_count, coverage * mean_support


def _geometric_mean(values: Iterable[float]) -> float:
    items = tuple(values)
    if not items or any(value <= 0.0 for value in items):
        return 0.0
    return math.exp(sum(math.log(value) for value in items) / len(items))


def _validate_state_maps(model: SparseFtrlModel) -> None:
    keys = model.z.keys() | model.n.keys() | model.feature_observations.keys()
    for index in keys:
        if not model.feature_schema.accepts_index(index):
            raise ValueError("model state contains an invalid feature index")
        z_value = model.z.get(index, 0.0)
        n_value = model.n.get(index, 0.0)
        observations = model.feature_observations.get(index, 0)
        if not math.isfinite(z_value):
            raise ValueError("model z values must be finite")
        if not math.isfinite(n_value) or n_value < 0.0:
            raise ValueError("model n values must be finite and non-negative")
        if (
            isinstance(observations, bool)
            or not isinstance(observations, int)
            or not 0 <= observations <= model.independent_count
        ):
            raise ValueError("feature observations are invalid")


def _positive_finite(value: object, *, label: str) -> float:
    parsed = _nonnegative_finite(value, label=label)
    if parsed <= 0.0:
        raise ValueError(f"{label} must be positive")
    return parsed


def _nonnegative_finite(value: object, *, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{label} must be a number")
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0.0:
        raise ValueError(f"{label} must be finite and non-negative")
    return parsed


def _nonnegative_int(value: object, *, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


__all__ = [
    "ModelPrediction",
    "SparseFtrlModel",
    "validate_sample_weight",
]
