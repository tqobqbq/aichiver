"""Homogeneous sparse-FTRL ensembles with an explicit cyclic update schedule."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
import math
from threading import RLock
from typing import Iterable

from aichiver.learning.model.ftrl import (
    SparseFtrlModel,
    validate_sample_weight,
)
from aichiver.learning.model.schemas import ExtractorFeatureSchema


DEFAULT_MEMBER_COUNT = 3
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


@dataclass(slots=True)
class OnlineBootstrapEnsemble:
    """Train homogeneous members with a declared, inspectable cyclic schedule."""

    members: tuple[SparseFtrlModel, ...]
    bootstrap_phase: int = 0
    sample_count: int = 0
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        members = tuple(self.members)
        if not members:
            raise ValueError("ensemble must contain at least one member")
        if any(type(member) is not SparseFtrlModel for member in members):
            raise TypeError("ensemble members must be SparseFtrlModel instances")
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
        alpha: float = 0.05,
        beta: float = 1.0,
        l1: float = 0.0,
        l2: float = 1.0,
    ) -> OnlineBootstrapEnsemble:
        if isinstance(member_count, bool) or not isinstance(member_count, int):
            raise TypeError("member_count must be an integer")
        if member_count <= 0:
            raise ValueError("member_count must be positive")
        if type(feature_schema) is not ExtractorFeatureSchema:
            raise TypeError("feature_schema must be an ExtractorFeatureSchema")
        return cls(
            tuple(
                SparseFtrlModel(
                    feature_schema=feature_schema,
                    alpha=alpha,
                    beta=beta,
                    l1=l1,
                    l2=l2,
                )
                for _ in range(member_count)
            ),
            bootstrap_phase=bootstrap_phase,
        )

    @property
    def member_count(self) -> int:
        return len(self.members)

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
        reward: float,
        *,
        sample_weight: float = 1.0,
    ) -> EnsemblePrediction:
        weight = validate_sample_weight(sample_weight)
        reward_value = float(reward)
        if not math.isfinite(reward_value):
            raise ValueError("reward must be finite")
        bounded_reward = max(0.0, min(1.0, reward_value))
        indices, groups = self.feature_schema.group_indices(x)
        with self._lock, ExitStack() as member_locks:
            for member in self.members:
                member_locks.enter_context(member._lock)
            prediction = self._predict_unlocked(indices, groups)
            if weight == 0.0:
                return prediction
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
            self.sample_count += 1
            return prediction

    def _predict_unlocked(
        self, indices: tuple[int, ...], groups: tuple[tuple[int, ...], ...],
    ) -> EnsemblePrediction:
        predictions = tuple(
            member._predict_grouped(indices, groups)
            for member in self.members
        )
        expected_values = tuple(item.expected_reward for item in predictions)
        mean = math.fsum(expected_values) / len(expected_values)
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


def _hyperparameter_signature(model: SparseFtrlModel) -> tuple[float, ...]:
    return (model.alpha, model.beta, model.l1, model.l2)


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
