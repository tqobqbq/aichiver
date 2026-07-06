from __future__ import annotations

import math
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock, RLock
from typing import Iterable

from webarchiver.candidate_discovery.features import HASH_DIM


_MAGIC = b"WAFT"
_FORMAT_VERSION = 1
_HEADER = struct.Struct("<4sHIffffQI")
_RECORD = struct.Struct("<Iff")
_HYPERPARAMS = struct.Struct("<4f")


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
    update_count: int = 0
    _lock: RLock = field(default_factory=RLock)

    def predict(self, x: Iterable[int]) -> float:
        with self._lock:
            margin = sum(self._weight(index) for index in x)
        return 1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, margin))))

    def update(self, x: Iterable[int], reward: float) -> float:
        bounded_reward = max(0.0, min(1.0, float(reward)))
        with self._lock:
            indices = tuple(x)
            prediction = self.predict(indices)
            gradient = prediction - bounded_reward
            for index in indices:
                old_n = self.n.get(index, 0.0)
                new_n = old_n + gradient * gradient
                sigma = (math.sqrt(new_n) - math.sqrt(old_n)) / self.alpha
                self.z[index] = self.z.get(index, 0.0) + gradient - sigma * self._weight(index)
                self.n[index] = new_n
            self.update_count += 1
            return prediction

    def save(self, path: str | Path) -> None:
        """Atomically persist the model: tmp file + os.replace, single artifact on disk."""
        target = Path(path)
        with self._lock:
            indices = sorted(self.z.keys() | self.n.keys())
            blob = bytearray(
                _HEADER.pack(
                    _MAGIC,
                    _FORMAT_VERSION,
                    HASH_DIM,
                    self.alpha,
                    self.beta,
                    self.l1,
                    self.l2,
                    self.update_count,
                    len(indices),
                )
            )
            for index in indices:
                blob += _RECORD.pack(index, self.z.get(index, 0.0), self.n.get(index, 0.0))
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, target)

    def load(self, path: str | Path) -> bool:
        """Load persisted weights; on any mismatch start from zero (lossable by design)."""
        try:
            blob = Path(path).read_bytes()
        except OSError:
            return False
        if len(blob) < _HEADER.size:
            return False
        magic, version, hash_dim, alpha, beta, l1, l2, update_count, feature_count = _HEADER.unpack_from(blob)
        if magic != _MAGIC or version != _FORMAT_VERSION or hash_dim != HASH_DIM:
            return False
        if _HYPERPARAMS.pack(alpha, beta, l1, l2) != _HYPERPARAMS.pack(self.alpha, self.beta, self.l1, self.l2):
            return False
        if len(blob) != _HEADER.size + feature_count * _RECORD.size:
            return False
        z: dict[int, float] = {}
        n: dict[int, float] = {}
        for offset in range(_HEADER.size, len(blob), _RECORD.size):
            index, z_value, n_value = _RECORD.unpack_from(blob, offset)
            z[index] = z_value
            n[index] = n_value
        with self._lock:
            self.z = z
            self.n = n
            self.update_count = int(update_count)
        return True

    def _weight(self, index: int) -> float:
        z_value = self.z.get(index, 0.0)
        if abs(z_value) <= self.l1:
            return 0.0
        sign = -1.0 if z_value < 0 else 1.0
        denominator = (self.beta + math.sqrt(self.n.get(index, 0.0))) / self.alpha + self.l2
        return -(z_value - sign * self.l1) / denominator


MODEL = HashedFtrlModel()

_load_lock = Lock()
_loaded = False


def predict_expected_reward(x: Iterable[int]) -> float:
    _ensure_loaded()
    return MODEL.predict(x)


def update_expected_reward(x: Iterable[int], reward: float) -> float:
    """Train in place; every `frontier_model_save_every_updates` updates hit disk once."""
    _ensure_loaded()
    prediction = MODEL.update(x, reward)
    if MODEL.update_count % _settings().frontier_model_save_every_updates == 0:
        save_model()
    return prediction


def save_model() -> None:
    """Persist current weights; called on cadence and at frontier-loop exit."""
    if MODEL.update_count:
        MODEL.save(_settings().frontier_model_path)


def _ensure_loaded() -> None:
    global _loaded
    if _loaded:
        return
    with _load_lock:
        if not _loaded:
            MODEL.load(_settings().frontier_model_path)
            _loaded = True


def _settings():
    from webarchiver.settings import get_settings

    return get_settings()
