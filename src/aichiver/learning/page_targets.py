"""Three independent regularized logistic regressions sharing one page feature vector."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy import sparse
from scipy.optimize import minimize
from scipy.special import expit

from aichiver.learning.topic.features import SCALAR_FEATURE_COUNT
from aichiver.learning.topic.sections import SECTION_FEATURE_COUNT

SPARSE_DIM = 32_768
_PRIORS = np.array([-4.0, -1.5, -4.0])
_LEXICAL_SCALE = math.sqrt(8)
_SECTION_SCALE = math.sqrt(0.7)


@dataclass(frozen=True, slots=True)
class PageTargets:
    """A missing outcome contributes neither a positive nor a negative training example."""

    direct: float | None
    strong_given_direct: float | None
    discovery: float | None

    @classmethod
    def from_labels(cls, direct: str, discovery: str) -> PageTargets:
        relevant = {"strong": 1.0, "weak": 1.0, "irrelevant": 0.0, "abstain": None}[direct]
        useful = {"useful": 1.0, "not_useful": 0.0, "unknown": None}[discovery]
        return cls(relevant, float(direct == "strong") if relevant else None, useful)

    def array(self) -> np.ndarray:
        strength = self.strong_given_direct if self.direct == 1 else None
        return np.array([self.direct, strength, self.discovery], dtype=np.float64)


def dense_features(embedding: np.ndarray, scalars: np.ndarray, sections: np.ndarray) -> np.ndarray:
    """Scales and regularized intercept used by both the batch fit and live inference."""
    shape = (*embedding.shape[:-1], 1)
    return np.concatenate((np.full(shape, 2.0), 2 * embedding, scalars, _SECTION_SCALE * sections), axis=-1)


class PageRegressions:
    def __init__(self, dimension: int) -> None:
        self.offset = 1 + dimension + SCALAR_FEATURE_COUNT + SECTION_FEATURE_COUNT
        self.weights = np.zeros((3, self.offset + SPARSE_DIM))
        self.counts = np.zeros(3, dtype=np.int64)

    def set_cold_start(self, intercept: float, scalar_weights: np.ndarray) -> None:
        """Use the policy's keyword prior until the first supervised fit."""
        self.weights[0, 0] = (intercept - _PRIORS[0]) / 2
        end = self.offset - SECTION_FEATURE_COUNT
        self.weights[0, end - SCALAR_FEATURE_COUNT:end] = scalar_weights

    def predict(self, dense: np.ndarray, lexical: dict[int, float]) -> np.ndarray:
        return self._predict(dense, *self._sparse_features(lexical))

    def _predict(self, dense: np.ndarray, indices: np.ndarray, values: np.ndarray) -> np.ndarray:
        return expit(_PRIORS + self.weights[:, :self.offset] @ dense + self.weights[:, indices] @ values)

    def reference_logits(self, dense: np.ndarray, lexical: sparse.csr_matrix) -> np.ndarray:
        w = self.weights[0]
        return _PRIORS[0] + dense @ w[:self.offset] + _LEXICAL_SCALE * (lexical @ w[self.offset:])

    def _sparse_features(self, lexical: dict[int, float]) -> tuple[np.ndarray, np.ndarray]:
        return (
            self.offset + np.fromiter(lexical, dtype=np.int32, count=len(lexical)),
            _LEXICAL_SCALE * np.fromiter(lexical.values(), dtype=np.float64, count=len(lexical)),
        )

    def update(self, dense: np.ndarray, lexical: dict[int, float], targets: np.ndarray) -> float:
        """Bound the immediate logit step, returning the pre-update direct prediction for the census."""
        indices, values = self._sparse_features(lexical)
        before = self._predict(dense, indices, values)
        norm_sq = dense @ dense + values @ values
        step = (targets - before) / (norm_sq + np.sqrt(self.counts))
        for i in np.flatnonzero(np.isfinite(targets)):
            self.weights[i, :self.offset] += step[i] * dense
            self.weights[i, indices] += step[i] * values
            self.counts[i] += 1
        return float(before[0])

    def fit(
        self, dense: np.ndarray, lexical: sparse.csr_matrix, targets: np.ndarray,
        sample_weight: np.ndarray, *, columns: tuple[int, ...] = (0, 1, 2),
    ) -> None:
        X = sparse.hstack((dense, _LEXICAL_SCALE * lexical), format="csr")
        for i in columns:
            mask = np.isfinite(targets[:, i])
            if not mask.any():
                self.weights[i].fill(0)
                continue
            self.weights[i] = _fit_logistic(X[mask], targets[mask, i], sample_weight[mask], _PRIORS[i], self.weights[i])


def _fit_logistic(X: sparse.csr_matrix, y: np.ndarray, sw: np.ndarray, prior: float, initial: np.ndarray) -> np.ndarray:
    def objective(w: np.ndarray) -> tuple[float, np.ndarray]:
        z = X @ w + prior
        loss = sw @ (np.logaddexp(0.0, z) - y * z) + 0.5 * (w @ w)
        return float(loss), X.T @ (sw * (expit(z) - y)) + w

    result = minimize(
        objective, initial, jac=True, method="L-BFGS-B", options={"maxiter": 220, "ftol": 1e-11},
    )
    if not result.success:
        raise RuntimeError(f"page regression did not converge: {result.message}")
    return result.x
