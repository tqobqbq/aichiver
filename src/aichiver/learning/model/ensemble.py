"""Homogeneous FTRL ensembles with deterministic online bootstrap weights."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import dataclass, field
import hashlib
import math
from threading import RLock
from typing import Iterable

from aichiver.learning.model.ftrl import (
    HashedFtrlModel,
    ModelPrediction,
    _unique_indices,
    validate_sample_weight,
)
from aichiver.learning.model.schemas import ExtractorFeatureSchema


DEFAULT_MEMBER_COUNT = 3
BOOTSTRAP_CONTRACT = "sha256-poisson-1-v1"
_POISSON_LAMBDA = 1.0
_MAX_BOOTSTRAP_MULTIPLICITY = 32


@dataclass(frozen=True, slots=True)
class EnsemblePrediction:
    """Bounded ensemble output and conservative local evidence summary."""

    mean_expected_value: float
    member_disagreement: float
    ensemble_agreement: float
    evidence_count: int
    feature_coverage: float
    feature_support: float
    prequential_mae: float
    estimated_accuracy: float
    mean_confidence: float
    channel_coverage: tuple[tuple[str, float], ...]
    member_expected_values: tuple[float, ...]
    member_update_counts: tuple[int, ...]


@dataclass(slots=True)
class OnlineBootstrapEnsemble:
    """Three-by-default identical models trained by hash-derived Poisson weights."""

    members: tuple[HashedFtrlModel, ...]
    bootstrap_seed: str
    sample_count: int = 0
    _lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def __post_init__(self) -> None:
        members = tuple(self.members)
        if not members:
            raise ValueError("ensemble must contain at least one member")
        if any(type(member) is not HashedFtrlModel for member in members):
            raise TypeError("ensemble members must be HashedFtrlModel instances")
        signatures = {_hyperparameter_signature(member) for member in members}
        if len(signatures) != 1:
            raise ValueError("ensemble members must use identical hyperparameters")
        schemas = {member.feature_schema for member in members}
        if len(schemas) != 1:
            raise ValueError("ensemble members must use an identical feature schema")
        if not isinstance(self.bootstrap_seed, str) or not self.bootstrap_seed:
            raise ValueError("bootstrap_seed must be non-empty text")
        if len(self.bootstrap_seed.encode("utf-8")) > 256:
            raise ValueError("bootstrap_seed is too long")
        if isinstance(self.sample_count, bool) or not isinstance(self.sample_count, int):
            raise TypeError("sample_count must be an integer")
        if self.sample_count < 0:
            raise ValueError("sample_count must be non-negative")
        if any(member.update_count > self.sample_count for member in members):
            raise ValueError("member updates cannot exceed ensemble sample_count")
        object.__setattr__(self, "members", members)

    @classmethod
    def create(
        cls,
        *,
        feature_schema: ExtractorFeatureSchema,
        bootstrap_seed: str,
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
                HashedFtrlModel(
                    feature_schema=feature_schema,
                    alpha=alpha,
                    beta=beta,
                    l1=l1,
                    l2=l2,
                )
                for _ in range(member_count)
            ),
            bootstrap_seed=bootstrap_seed,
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
        features = tuple(x)
        with self._lock:
            indices = _unique_indices(
                features,
                hash_dim=self.feature_schema.hash_dim,
            )
            return self._predict_unlocked(indices)

    def update(
        self,
        x: Iterable[int],
        reward: float,
        *,
        sample_weight: float = 1.0,
    ) -> EnsemblePrediction:
        features = tuple(x)
        weight = validate_sample_weight(sample_weight)
        reward_value = float(reward)
        if not math.isfinite(reward_value):
            raise ValueError("reward must be finite")
        bounded_reward = max(0.0, min(1.0, reward_value))
        indices = _unique_indices(
            features,
            hash_dim=self.feature_schema.hash_dim,
        )
        with self._lock, ExitStack() as member_locks:
            for member in self.members:
                member_locks.enter_context(member._lock)
            prediction = self._predict_unlocked(indices)
            if weight == 0.0:
                return prediction
            sample_index = self.sample_count
            multiplicities = tuple(
                bootstrap_multiplicity(
                    self.bootstrap_seed,
                    sample_index=sample_index,
                    member_index=member_index,
                )
                for member_index in range(len(self.members))
            )
            effective_weights = tuple(
                validate_sample_weight(weight * multiplicity)
                for multiplicity in multiplicities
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

    def _predict_unlocked(self, indices: tuple[int, ...]) -> EnsemblePrediction:
        predictions = tuple(
            member._predict_with_confidence_from_validated_indices(indices)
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
            feature_coverage=min(item.feature_coverage for item in predictions),
            feature_support=min(item.feature_support for item in predictions),
            prequential_mae=max(item.prequential_mae for item in predictions),
            estimated_accuracy=min(item.estimated_accuracy for item in predictions),
            mean_confidence=(
                math.fsum(item.confidence for item in predictions) / len(predictions)
            ),
            channel_coverage=_channel_coverage(predictions),
            member_expected_values=expected_values,
            member_update_counts=tuple(member.update_count for member in self.members),
        )


def bootstrap_multiplicity(
    seed: str,
    *,
    sample_index: int,
    member_index: int,
) -> int:
    """Return a deterministic Poisson(1) multiplicity for one member/sample."""

    if not isinstance(seed, str) or not seed:
        raise ValueError("seed must be non-empty text")
    sample = _nonnegative_int(sample_index, label="sample_index")
    member = _nonnegative_int(member_index, label="member_index")
    digest = hashlib.sha256(
        f"{seed}\0{sample}\0{member}".encode("utf-8")
    ).digest()
    uniform = (int.from_bytes(digest[:8], "big") + 0.5) / 2**64
    probability = math.exp(-_POISSON_LAMBDA)
    cumulative = probability
    multiplicity = 0
    while uniform > cumulative and multiplicity < _MAX_BOOTSTRAP_MULTIPLICITY:
        multiplicity += 1
        probability *= _POISSON_LAMBDA / multiplicity
        cumulative += probability
    return multiplicity


def _channel_coverage(
    predictions: tuple[ModelPrediction, ...],
) -> tuple[tuple[str, float], ...]:
    names = sorted(
        {
            name
            for prediction in predictions
            for name, _coverage in prediction.channel_coverage
        }
    )
    rows = [dict(prediction.channel_coverage) for prediction in predictions]
    return tuple(
        (name, min(row.get(name, 0.0) for row in rows))
        for name in names
    )


def _hyperparameter_signature(model: HashedFtrlModel) -> tuple[float, ...]:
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
