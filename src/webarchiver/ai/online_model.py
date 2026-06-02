from __future__ import annotations

import math
from dataclasses import dataclass, field
from threading import RLock

from webarchiver.candidate_discovery.types import SparseFeatureVector


@dataclass(slots=True)
class HashedFtrlModel:
    alpha: float = 0.05
    beta: float = 1.0
    l1: float = 0.0
    l2: float = 1.0
    z: dict[int, float] = field(default_factory=dict)
    n: dict[int, float] = field(default_factory=dict)
    _lock: RLock = field(default_factory=RLock)

    def predict(self, x: SparseFeatureVector) -> float:
        with self._lock:
            margin = sum(self._weight(index) * value for index, value in x.items())
        return 1.0 / (1.0 + math.exp(-max(-35.0, min(35.0, margin))))

    def update(self, x: SparseFeatureVector, reward: float) -> float:
        bounded_reward = max(0.0, min(1.0, float(reward)))
        with self._lock:
            prediction = self.predict(x)
            gradient_scale = prediction - bounded_reward
            for index, value in x.items():
                gradient = gradient_scale * value
                old_n = self.n.get(index, 0.0)
                new_n = old_n + gradient * gradient
                sigma = (math.sqrt(new_n) - math.sqrt(old_n)) / self.alpha
                self.z[index] = self.z.get(index, 0.0) + gradient - sigma * self._weight(index)
                self.n[index] = new_n
            return prediction

    def _weight(self, index: int) -> float:
        z_value = self.z.get(index, 0.0)
        if abs(z_value) <= self.l1:
            return 0.0
        sign = -1.0 if z_value < 0 else 1.0
        denominator = (self.beta + math.sqrt(self.n.get(index, 0.0))) / self.alpha + self.l2
        return -(z_value - sign * self.l1) / denominator


MODEL = HashedFtrlModel()


def predict_expected_reward(x: SparseFeatureVector) -> float:
    return MODEL.predict(x)


def update_expected_reward(x: SparseFeatureVector, reward: float) -> float:
    return MODEL.update(x, reward)
