from __future__ import annotations

import hashlib
import math
import os
import struct
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, RLock
from typing import Iterable

from webarchiver.ai.calibration import (
    CalibrationTelemetry as _CalibrationTelemetry,
    calibration_sidecar_path as _calibration_sidecar_path,
)
from webarchiver.candidate_discovery.features import (
    HASH_DIM,
    FeatureNamespace,
    feature_namespace,
)


_MAGIC = b"WAFT"
_FORMAT_VERSION = 3
FEATURE_SCHEMA_VERSION = 4
_HEADER = struct.Struct("<4sHHIffffQIQd")
_RECORD = struct.Struct("<IffQ")
_HYPERPARAMS = struct.Struct("<4f")

_CONFIDENCE_EVIDENCE_SCALE = 8.0
_CONFIDENCE_UPDATE_SCALE = 32.0


@dataclass(frozen=True, slots=True)
class ModelPrediction:
    """A reward prediction plus an evidence-backed reliability proxy.

    ``expected_reward`` estimates the continuous shaped reward on ``[0, 1]``;
    it is not a probability that the target page is relevant. ``confidence``
    is zero before any labeled update and grows only with familiar features and
    historical prequential reliability. ``estimated_accuracy`` is global
    threshold-direction accuracy attenuated by current feature support, not a
    calibrated probability that this individual prediction is correct.
    """

    expected_reward: float
    confidence: float
    evidence_count: int
    feature_coverage: float
    estimated_accuracy: float
    channel_coverage: tuple[tuple[str, float], ...] = ()


@dataclass(slots=True)
class HashedFtrlModel:
    """FTRL-proximal logistic model over hashed binary features.

    A single in-memory copy, updated in place under the lock; training and
    inference always see the latest weights.
    """

    alpha: float = 0.05
    beta: float = 1.0
    l1: float = 0.0
    l2: float = 1.0
    z: dict[int, float] = field(default_factory=dict)
    n: dict[int, float] = field(default_factory=dict)
    feature_observations: dict[int, int] = field(default_factory=dict)
    update_count: int = 0
    correct_count: int = 0
    absolute_error_sum: float = 0.0
    checkpoint_digest: str | None = None
    _lock: RLock = field(default_factory=RLock)
    _save_lock: Lock = field(default_factory=Lock)

    def predict(self, x: Iterable[int]) -> float:
        with self._lock:
            return self._predict_unlocked(_unique_indices(x))

    def predict_with_confidence(self, x: Iterable[int]) -> ModelPrediction:
        indices = _unique_indices(x)
        with self._lock:
            expected_reward = self._predict_unlocked(indices)
            evidence_count, feature_coverage, feature_support, channel_coverage = _feature_support(
                self.feature_observations,
                indices,
            )
            estimated_accuracy = self._estimated_accuracy_unlocked(feature_support)
            confidence = self._confidence_unlocked(feature_support)
        return ModelPrediction(
            expected_reward=expected_reward,
            confidence=confidence,
            evidence_count=evidence_count,
            feature_coverage=feature_coverage,
            estimated_accuracy=estimated_accuracy,
            channel_coverage=channel_coverage,
        )

    def update(self, x: Iterable[int], reward: float) -> float:
        prediction, _update_count = self._update_with_count(x, reward)
        return prediction

    def _update_with_count(self, x: Iterable[int], reward: float) -> tuple[float, int]:
        """Train once and return the sequence number assigned by that update."""
        reward_value = float(reward)
        if not math.isfinite(reward_value):
            raise ValueError("reward must be finite")
        bounded_reward = max(0.0, min(1.0, reward_value))
        indices = _unique_indices(x)
        with self._lock:
            prediction = self._predict_unlocked(indices)
            predicted_positive = prediction >= 0.5
            actual_positive = bounded_reward >= 0.5
            if predicted_positive == actual_positive:
                self.correct_count += 1
            self.absolute_error_sum += abs(prediction - bounded_reward)
            gradient = prediction - bounded_reward
            for index in indices:
                old_n = self.n.get(index, 0.0)
                new_n = old_n + gradient * gradient
                sigma = (math.sqrt(new_n) - math.sqrt(old_n)) / self.alpha
                self.z[index] = self.z.get(index, 0.0) + gradient - sigma * self._weight(index)
                self.n[index] = new_n
                self.feature_observations[index] = self.feature_observations.get(index, 0) + 1
            self.update_count += 1
            return prediction, self.update_count

    def save(self, path: str | Path) -> str:
        """Atomically persist the model: tmp file + os.replace, single artifact on disk."""
        target = Path(path)
        with self._save_lock:
            with self._lock:
                indices = sorted(self.z.keys() | self.n.keys() | self.feature_observations.keys())
                blob = bytearray(
                    _HEADER.pack(
                        _MAGIC,
                        _FORMAT_VERSION,
                        FEATURE_SCHEMA_VERSION,
                        HASH_DIM,
                        self.alpha,
                        self.beta,
                        self.l1,
                        self.l2,
                        self.update_count,
                        len(indices),
                        self.correct_count,
                        self.absolute_error_sum,
                    )
                )
                for index in indices:
                    blob += _RECORD.pack(
                        index,
                        self.z.get(index, 0.0),
                        self.n.get(index, 0.0),
                        self.feature_observations.get(index, 0),
                    )
                digest = hashlib.sha256(blob).hexdigest()
            target.parent.mkdir(parents=True, exist_ok=True)
            descriptor, tmp_name = tempfile.mkstemp(
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
            )
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(blob)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(tmp_name, target)
            except BaseException:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
                Path(tmp_name).unlink(missing_ok=True)
                raise
            with self._lock:
                self.checkpoint_digest = digest
            return digest

    def load(self, path: str | Path) -> bool:
        """Load persisted weights; on any mismatch start from zero (lossable by design)."""
        try:
            blob = Path(path).read_bytes()
        except OSError:
            return self._reset_after_failed_load()
        if len(blob) < _HEADER.size:
            return self._reset_after_failed_load()
        (
            magic,
            version,
            feature_schema,
            hash_dim,
            alpha,
            beta,
            l1,
            l2,
            update_count,
            feature_count,
            correct_count,
            absolute_error_sum,
        ) = _HEADER.unpack_from(blob)
        if (
            magic != _MAGIC
            or version != _FORMAT_VERSION
            or feature_schema != FEATURE_SCHEMA_VERSION
            or hash_dim != HASH_DIM
        ):
            return self._reset_after_failed_load()
        if _HYPERPARAMS.pack(alpha, beta, l1, l2) != _HYPERPARAMS.pack(self.alpha, self.beta, self.l1, self.l2):
            return self._reset_after_failed_load()
        if (
            len(blob) != _HEADER.size + feature_count * _RECORD.size
            or correct_count > update_count
            or not math.isfinite(absolute_error_sum)
            or absolute_error_sum < 0.0
            or absolute_error_sum > update_count + 1e-6
        ):
            return self._reset_after_failed_load()
        z: dict[int, float] = {}
        n: dict[int, float] = {}
        feature_observations: dict[int, int] = {}
        seen_indices: set[int] = set()
        for offset in range(_HEADER.size, len(blob), _RECORD.size):
            index, z_value, n_value, observation_count = _RECORD.unpack_from(blob, offset)
            if (
                index >= HASH_DIM
                or index in seen_indices
                or not math.isfinite(z_value)
                or not math.isfinite(n_value)
                or n_value < 0.0
                or observation_count > update_count
            ):
                return self._reset_after_failed_load()
            seen_indices.add(index)
            z[index] = z_value
            n[index] = n_value
            if observation_count:
                feature_observations[index] = observation_count
        with self._lock:
            self.z = z
            self.n = n
            self.feature_observations = feature_observations
            self.update_count = int(update_count)
            self.correct_count = int(correct_count)
            self.absolute_error_sum = float(absolute_error_sum)
            self.checkpoint_digest = hashlib.sha256(blob).hexdigest()
        return True

    def _predict_unlocked(self, indices: tuple[int, ...]) -> float:
        margin = sum(self._weight(index) for index in indices)
        return 1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, margin))))

    def _estimated_accuracy_unlocked(self, feature_support: float) -> float:
        if self.update_count <= 0 or feature_support <= 0.0:
            return 0.0
        # This remains a conservative proxy, not per-example calibration.
        empirical_accuracy = (self.correct_count + 1.0) / (self.update_count + 2.0)
        return max(0.0, min(1.0, empirical_accuracy * feature_support))

    def _confidence_unlocked(self, feature_support: float) -> float:
        if self.update_count <= 0 or feature_support <= 0.0:
            return 0.0
        update_support = 1.0 - math.exp(-self.update_count / _CONFIDENCE_UPDATE_SCALE)
        accuracy = (self.correct_count + 1.0) / (self.update_count + 2.0)
        mae_reliability = 1.0 - min(1.0, self.absolute_error_sum / self.update_count)
        reliability = 0.5 * accuracy + 0.5 * mae_reliability
        return max(0.0, min(1.0, feature_support * update_support * reliability))

    def _reset_after_failed_load(self) -> bool:
        with self._lock:
            self.z.clear()
            self.n.clear()
            self.feature_observations.clear()
            self.update_count = 0
            self.correct_count = 0
            self.absolute_error_sum = 0.0
            self.checkpoint_digest = None
        return False

    def _weight(self, index: int) -> float:
        z_value = self.z.get(index, 0.0)
        if abs(z_value) <= self.l1:
            return 0.0
        sign = -1.0 if z_value < 0 else 1.0
        denominator = (self.beta + math.sqrt(self.n.get(index, 0.0))) / self.alpha + self.l2
        return -(z_value - sign * self.l1) / denominator


MODEL = HashedFtrlModel()
CALIBRATION_TELEMETRY = _CalibrationTelemetry()

_load_lock = Lock()
_checkpoint_lock = RLock()
_loaded = False


def predict_expected_reward(x: Iterable[int]) -> float:
    _ensure_loaded()
    return MODEL.predict(x)


def predict_reward(x: Iterable[int]) -> ModelPrediction:
    _ensure_loaded()
    return MODEL.predict_with_confidence(x)


def update_expected_reward(
    x: Iterable[int],
    reward: float,
    *,
    served_expected_reward: float | None = None,
    served_confidence: float | None = None,
) -> float:
    """Train once and pair the outcome with the prediction served earlier."""
    _ensure_loaded()
    with _checkpoint_lock:
        prediction, update_count = MODEL._update_with_count(x, reward)
        CALIBRATION_TELEMETRY.observe_update(
            expected_reward=served_expected_reward,
            confidence=served_confidence,
            reward=reward,
            model_update_count=update_count,
        )
        if update_count % _settings().frontier_model_save_every_updates == 0:
            save_model()
        return prediction


def save_model() -> None:
    """Persist weights and a checkpoint-matched calibration sidecar."""
    with _checkpoint_lock:
        if not MODEL.update_count:
            return
        model_path = _settings().frontier_model_path
        model_update_count = MODEL.update_count
        model_digest = MODEL.save(model_path)
        CALIBRATION_TELEMETRY.save(
            _calibration_sidecar_path(model_path),
            feature_schema_version=FEATURE_SCHEMA_VERSION,
            model_update_count=model_update_count,
            model_digest=model_digest,
        )


def calibration_report() -> dict[str, object]:
    _ensure_loaded()
    return CALIBRATION_TELEMETRY.report()


def _ensure_loaded() -> None:
    global _loaded
    if _loaded:
        return
    with _load_lock:
        if not _loaded:
            model_path = _settings().frontier_model_path
            model_loaded = MODEL.load(model_path)
            if model_loaded:
                if MODEL.checkpoint_digest is None:
                    raise RuntimeError("loaded model has no checkpoint digest")
                CALIBRATION_TELEMETRY.load(
                    _calibration_sidecar_path(model_path),
                    feature_schema_version=FEATURE_SCHEMA_VERSION,
                    model_update_count=MODEL.update_count,
                    model_digest=MODEL.checkpoint_digest,
                )
            else:
                CALIBRATION_TELEMETRY.reset()
            _loaded = True


def _unique_indices(values: Iterable[int]) -> tuple[int, ...]:
    indices: list[int] = []
    seen: set[int] = set()
    for value in values:
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError("feature indices must be integers")
        if value < 0 or value >= HASH_DIM:
            raise ValueError(f"feature index must be in [0, {HASH_DIM})")
        if value not in seen:
            seen.add(value)
            indices.append(value)
    return tuple(indices)


def _feature_support(
    observations: dict[int, int],
    indices: tuple[int, ...],
) -> tuple[int, float, float, tuple[tuple[str, float], ...]]:
    if not indices:
        return 0, 0.0, 0.0, ()

    primary = {
        namespace: []
        for namespace in (
            FeatureNamespace.STRUCTURE,
            FeatureNamespace.ANCHOR,
            FeatureNamespace.CONTEXT_LEFT,
            FeatureNamespace.CONTEXT_RIGHT,
            FeatureNamespace.CONTEXT,
        )
    }
    for index in indices:
        namespace = feature_namespace(index)
        if namespace in primary:
            primary[namespace].append(observations.get(index, 0))

    channel_rows = [
        (namespace, *_channel_support(counts))
        for namespace, counts in primary.items()
        if counts
    ]
    if not channel_rows:
        return 0, 0.0, 0.0, ()

    evidence_count = min(row[1] for row in channel_rows)
    feature_coverage = _geometric_mean(row[2] for row in channel_rows)
    feature_support = _geometric_mean(row[3] for row in channel_rows)
    channel_coverage = tuple(
        (namespace.name.lower(), coverage)
        for namespace, _evidence, coverage, _support in channel_rows
    )
    return evidence_count, feature_coverage, feature_support, channel_coverage


def _channel_support(counts: list[int]) -> tuple[int, float, float]:
    ordered = sorted(counts)
    evidence_count = ordered[(len(ordered) - 1) // 2]
    coverage = sum(count > 0 for count in counts) / len(counts)
    mean_support = sum(
        1.0 - math.exp(-count / _CONFIDENCE_EVIDENCE_SCALE)
        for count in counts
    ) / len(counts)
    return evidence_count, coverage, coverage * mean_support


def _geometric_mean(values: Iterable[float]) -> float:
    items = tuple(values)
    if not items or any(value <= 0.0 for value in items):
        return 0.0
    return math.exp(sum(math.log(value) for value in items) / len(items))


def _settings():
    from webarchiver.settings import get_settings

    return get_settings()
