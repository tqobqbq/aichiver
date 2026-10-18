"""Homogeneous sparse-FTRL ensembles with an explicit cyclic update schedule."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
import math
from threading import RLock
from typing import Iterable

from aichiver.learning.feature_keys import feature_index_size
from aichiver.learning.model.ftrl import (
    DEFAULT_ALPHA, DEFAULT_BETA, DEFAULT_L1, DEFAULT_L2,
    SparseFtrlModel,
    _unique_indices,
    validate_sample_weight,
)
from aichiver.learning.model.schemas import ExtractorFeatureSchema
from aichiver.learning.model.softmax import ClassProbabilities, SparseSoftmaxFtrlModel, validate_class_target


DEFAULT_MEMBER_COUNT = 3
DEFAULT_MAX_FEATURES = 16_384
DEFAULT_MAX_FEATURE_BYTES = 8 * 1024 * 1024
BOOTSTRAP_CONTRACT = "explicit-cyclic-multiplicity-v1"
_MULTIPLICITY_CYCLE = (0, 1, 2, 1, 1, 0, 3, 1, 0, 2, 1, 1, 0, 1, 2, 1)
_MEMBER_PHASE_STRIDE = 5


@dataclass(frozen=True, slots=True)
class EnsemblePrediction:
    mean_expected_value: float
    member_disagreement: float
    ensemble_agreement: float
    evidence_count: int
    feature_support: float
    mean_confidence: float
    class_probabilities: ClassProbabilities | None = None


@dataclass(slots=True)
class OnlineBootstrapEnsemble:
    """Train homogeneous members with a declared, inspectable cyclic schedule."""

    members: tuple[SparseFtrlModel | SparseSoftmaxFtrlModel, ...]
    bootstrap_phase: int = 0
    sample_count: int = 0
    max_features: int = DEFAULT_MAX_FEATURES
    max_feature_bytes: int = DEFAULT_MAX_FEATURE_BYTES
    feature_order: dict[int, None] = field(default_factory=dict)
    _feature_bytes: int = field(default=0, init=False, repr=False)
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        members = tuple(self.members)
        if not members:
            raise ValueError("ensemble must contain at least one member")
        if any(type(member) not in (SparseFtrlModel, SparseSoftmaxFtrlModel) for member in members):
            raise TypeError("ensemble members must be sparse FTRL models")
        if len({type(member) for member in members}) != 1:
            raise ValueError("ensemble members must use identical class counts")
        signatures = {_hyperparameter_signature(member) for member in members}
        if len(signatures) != 1:
            raise ValueError("ensemble members must use identical hyperparameters")
        schema = members[0].feature_schema
        if any(member.feature_schema != schema for member in members[1:]):
            raise ValueError("ensemble members must use an identical feature schema")
        phase = _nonnegative_int(self.bootstrap_phase, label="bootstrap_phase")
        if phase >= len(_MULTIPLICITY_CYCLE):
            raise ValueError(
                f"bootstrap_phase must be in [0, {len(_MULTIPLICITY_CYCLE)})"
            )
        sample_count = _nonnegative_int(self.sample_count, label="sample_count")
        if any(member.update_count > sample_count for member in members):
            raise ValueError("member updates cannot exceed ensemble sample_count")
        if _nonnegative_int(self.max_features, label="max_features") == 0:
            raise ValueError("max_features must be positive")
        if _nonnegative_int(self.max_feature_bytes, label="max_feature_bytes") == 0:
            raise ValueError("max_feature_bytes must be positive")
        state_keys = {
            index for member in members for coordinate in member.coordinates
            for index in coordinate.z.keys() | coordinate.n.keys() | coordinate.feature_observations.keys()
        }
        if not self.feature_order:
            self.feature_order = dict.fromkeys(sorted(state_keys))
        elif set(self.feature_order) != state_keys:
            raise ValueError("feature budget keys must match model parameters")
        self._feature_bytes = sum(self._feature_cost(index) for index in self.feature_order)
        if len(self.feature_order) > self.max_features or self._feature_bytes > self.max_feature_bytes:
            raise ValueError("model parameters exceed feature budget")
        object.__setattr__(self, "members", members)
        object.__setattr__(self, "bootstrap_phase", phase)
        object.__setattr__(self, "sample_count", sample_count)

    @classmethod
    def create(
        cls,
        *,
        feature_schema: ExtractorFeatureSchema,
        bootstrap_phase: int = 0,
        member_count: int = DEFAULT_MEMBER_COUNT,
        alpha: float = DEFAULT_ALPHA,
        beta: float = DEFAULT_BETA,
        l1: float = DEFAULT_L1,
        l2: float = DEFAULT_L2,
        class_count: int = 1,
        max_features: int = DEFAULT_MAX_FEATURES,
        max_feature_bytes: int = DEFAULT_MAX_FEATURE_BYTES,
    ) -> OnlineBootstrapEnsemble:
        if isinstance(member_count, bool) or not isinstance(member_count, int):
            raise TypeError("member_count must be an integer")
        if member_count <= 0:
            raise ValueError("member_count must be positive")
        if type(feature_schema) is not ExtractorFeatureSchema:
            raise TypeError("feature_schema must be an ExtractorFeatureSchema")
        if class_count not in (1, 3):
            raise ValueError("class_count must be one or three")
        def make_member() -> SparseFtrlModel | SparseSoftmaxFtrlModel:
            coordinates = tuple(
                SparseFtrlModel(feature_schema=feature_schema, alpha=alpha, beta=beta, l1=l1, l2=l2)
                for _ in range(class_count)
            )
            return coordinates[0] if class_count == 1 else SparseSoftmaxFtrlModel(coordinates)
        return cls(
            tuple(make_member() for _ in range(member_count)),
            bootstrap_phase=bootstrap_phase,
            max_features=max_features,
            max_feature_bytes=max_feature_bytes,
        )

    @property
    def member_count(self) -> int:
        return len(self.members)

    @property
    def class_count(self) -> int:
        return len(self.members[0].coordinates)

    @property
    def feature_count(self) -> int:
        return len(self.feature_order)

    @property
    def feature_bytes(self) -> int:
        """Bounded encoded keys and numeric parameter state, excluding Python overhead."""
        return self._feature_bytes

    @property
    def feature_schema(self) -> ExtractorFeatureSchema:
        return self.members[0].feature_schema

    @property
    def member_update_counts(self) -> tuple[int, ...]:
        with self._lock:
            return tuple(member.update_count for member in self.members)

    def predict(self, x: Iterable[int]) -> EnsemblePrediction:
        with self._lock:
            indices, groups = self.feature_schema.group_indices(x)
            return self._predict_unlocked(indices, groups)

    def update(
        self,
        x: Iterable[int],
        reward: float | ClassProbabilities,
        *,
        sample_weight: float = 1.0,
        independent_label: bool = True,
    ) -> None:
        weight = validate_sample_weight(sample_weight)
        if self.class_count == 3:
            bounded_reward = validate_class_target(reward)
        else:
            reward_value = float(reward)
            if not math.isfinite(reward_value):
                raise ValueError("reward must be finite")
            bounded_reward = max(0.0, min(1.0, reward_value))
        indices = _unique_indices(x, feature_schema=self.feature_schema)
        if weight == 0.0:
            return
        with self._lock, ExitStack() as member_locks:
            for member in self.members:
                member_locks.enter_context(member._lock)
            sample_index = self.sample_count
            effective_weights = tuple(
                validate_sample_weight(
                    weight
                    * bootstrap_multiplicity(
                        self.bootstrap_phase,
                        sample_index=sample_index,
                        member_index=member_index,
                    )
                )
                for member_index in range(len(self.members))
            )
            prepared_updates = tuple(
                member._prepare_update_unlocked(
                    indices,
                    bounded_reward,
                    effective_weight,
                    independent_label=independent_label,
                )
                for member, effective_weight in zip(
                    self.members,
                    effective_weights,
                    strict=True,
                )
            )
            for member, prepared in zip(
                self.members,
                prepared_updates,
                strict=True,
            ):
                member._apply_update_unlocked(prepared)
            if any(effective_weights):
                self._retain_features(indices)
            self.sample_count += 1

    def discard_features(self, indices: Iterable[int]) -> None:
        with self._lock:
            discarded = tuple(dict.fromkeys(index for index in indices if index in self.feature_order))
            for index in discarded:
                self.feature_order.pop(index)
                self._feature_bytes -= self._feature_cost(index)
            for member in self.members:
                member.discard_features(discarded)

    def _feature_cost(self, index: int) -> int:
        # Every class stores z, n and one independent observation count.
        return (feature_index_size(index) + 24) * self.member_count * self.class_count + 8

    def _retain_features(self, indices: tuple[int, ...]) -> None:
        for index in indices:
            if index in self.feature_order:
                self.feature_order.pop(index)
            else:
                self._feature_bytes += self._feature_cost(index)
            self.feature_order[index] = None
        while len(self.feature_order) > self.max_features or self._feature_bytes > self.max_feature_bytes:
            self.discard_features((next(iter(self.feature_order)),))

    def _predict_unlocked(
        self, indices: tuple[int, ...], groups: tuple[tuple[int, ...], ...],
    ) -> EnsemblePrediction:
        predictions = tuple(
            member._predict_grouped(indices, groups)
            for member in self.members
        )
        expected_values = tuple(item.expected_reward for item in predictions)
        mean = math.fsum(expected_values) / len(expected_values)
        probabilities = None
        if self.class_count == 3:
            probabilities = tuple(
                math.fsum(item.class_probabilities[index] for item in predictions) / len(predictions)
                for index in range(3)
            )
            mean = probabilities[0] + probabilities[1]
            disagreement = max(
                max(item.class_probabilities[index] for item in predictions)
                - min(item.class_probabilities[index] for item in predictions)
                for index in range(3)
            )
        else:
            disagreement = max(expected_values) - min(expected_values)
        return EnsemblePrediction(
            mean_expected_value=mean,
            member_disagreement=disagreement,
            ensemble_agreement=max(0.0, min(1.0, 1.0 - disagreement)),
            evidence_count=min(item.evidence_count for item in predictions),
            feature_support=min(item.feature_support for item in predictions),
            mean_confidence=(
                math.fsum(item.confidence for item in predictions) / len(predictions)
            ),
            class_probabilities=probabilities,
        )


def bootstrap_multiplicity(
    phase: int,
    *,
    sample_index: int,
    member_index: int,
) -> int:
    """Return one transparent cyclic multiplicity without a hash or RNG state."""

    index = (
        phase + sample_index + member_index * _MEMBER_PHASE_STRIDE
    ) % len(_MULTIPLICITY_CYCLE)
    return _MULTIPLICITY_CYCLE[index]


def _hyperparameter_signature(model: SparseFtrlModel | SparseSoftmaxFtrlModel) -> tuple[float, ...]:
    coordinate = model.coordinates[0]
    return (coordinate.alpha, coordinate.beta, coordinate.l1, coordinate.l2)


def _nonnegative_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{label} must be an integer")
    if value < 0:
        raise ValueError(f"{label} must be non-negative")
    return value


__all__ = [
    "BOOTSTRAP_CONTRACT",
    "DEFAULT_MEMBER_COUNT",
    "EnsemblePrediction",
    "OnlineBootstrapEnsemble",
    "bootstrap_multiplicity",
]
