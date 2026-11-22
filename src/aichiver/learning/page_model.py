"""Dense online Bayesian logistic page model over a static multilingual encoder.

Features are ``[1, standardized embedding, standardized profile zero-shot,
3·log1p(keyword score)]``. The Gaussian posterior gets one Laplace/Kalman step
per label; its logit standard deviation is the epistemic (not-yet-learned)
uncertainty. Standardization statistics are frozen after the first pages so
weights never chase a moving input scale; labels that arrive earlier are kept
with their raw vectors and replayed once at the freeze.
"""

from __future__ import annotations

from collections.abc import Sequence
import ctypes
from dataclasses import dataclass
import io
import math
from pathlib import Path

import numpy as np

from aichiver.infra.durable_fs import atomic_replace_bytes

ENCODER_TEXT_CHARS = 6000
ENCODER_MAX_TOKENS = 512
CHECKPOINT_VERSION = 1
_GH_NODES, _GH_WEIGHTS = np.polynomial.hermite_e.hermegauss(16)
_GH_WEIGHTS = _GH_WEIGHTS / _GH_WEIGHTS.sum()


class PageEncoder:
    """L2-normalized static embeddings; a page without known tokens encodes to zeros."""

    def __init__(self, model_dir: Path, profile_queries: Sequence[str]) -> None:
        from model2vec import StaticModel

        if not (model_dir / "config.json").is_file():
            raise FileNotFoundError(f"page encoder files are missing in {model_dir}")
        self._model = StaticModel.from_pretrained(str(model_dir))
        # Loading parses an 18 MB tokenizer JSON and leaves ~0.5 GB of freed heap; return it.
        ctypes.CDLL(None).malloc_trim(0)
        self._queries = self._encode(list(profile_queries))
        self.dimension = int(self._queries.shape[1])

    def raw_features(self, text: str, keyword_score: float) -> np.ndarray:
        """``[embedding, zero-shot, 3·log1p(keyword score)]`` before standardization."""
        embedding = self._encode([text[:ENCODER_TEXT_CHARS]])[0]
        zero_shot = float((self._queries @ embedding).max())
        return np.concatenate([embedding, (zero_shot, 3.0 * math.log1p(keyword_score))])

    def _encode(self, texts: list[str]) -> np.ndarray:
        vectors = np.asarray(self._model.encode(texts, max_length=ENCODER_MAX_TOKENS), np.float64)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        return np.divide(vectors, norms, out=np.zeros_like(vectors), where=norms > 0)


@dataclass(frozen=True, slots=True)
class ModelParameters:
    prior_intercept: float
    intercept_variance: float
    weight_variance_total: float
    standardize_pages: int
    percentile_window: int


@dataclass(frozen=True, slots=True)
class PageScore:
    """Posterior predictive value, epistemic logit sd and its mutual information."""

    p: float
    epistemic: float
    mutual_information: float
    percentile: float | None


class PageModel:
    """Not thread-safe; the learning runtime serializes every call."""

    def __init__(self, raw_dimension: int, parameters: ModelParameters) -> None:
        d = raw_dimension + 1
        self.parameters = parameters
        self.raw_dimension = raw_dimension
        self.mean = np.zeros(d)
        self.variance = np.eye(d) * (parameters.weight_variance_total / (d - 1))
        self.mean[0] = parameters.prior_intercept
        self.variance[0, 0] = parameters.intercept_variance
        self.pages = 0
        self.raw_mean = np.zeros(raw_dimension)
        self.raw_m2 = np.zeros(raw_dimension)
        self.frozen = False
        self.pending_raw: list[np.ndarray] = []
        self.pending_targets: list[float] = []
        self.labels = 0
        self.ring = np.empty(parameters.percentile_window)
        self.ring_size = 0
        self.ring_next = 0

    @property
    def ready(self) -> bool:
        """Ranking uses the model only after the input scale is frozen."""
        return self.frozen

    def score(self, raw: np.ndarray, *, observe: bool) -> PageScore:
        """Score one page; ``observe`` counts a fetched page toward scale and percentiles."""
        if observe and not self.frozen:
            self._observe_scale(raw)
        m, s2 = self._moments(raw)
        p, mi = _predictive(m, s2)
        percentile = None
        if self.frozen:
            window = self.ring[:self.ring_size]
            percentile = float((window < p).mean()) if self.ring_size else 0.5
            if observe:
                self.ring[self.ring_next] = p
                self.ring_next = (self.ring_next + 1) % len(self.ring)
                self.ring_size = min(self.ring_size + 1, len(self.ring))
        return PageScore(p, math.sqrt(s2), mi, percentile)

    def update(self, raw: np.ndarray, target: float) -> None:
        self.labels += 1
        if not self.frozen:
            self.pending_raw.append(raw)
            self.pending_targets.append(target)
            return
        self._update(self._standardized(raw), target)

    def _observe_scale(self, raw: np.ndarray) -> None:
        self.pages += 1
        delta = raw - self.raw_mean
        self.raw_mean += delta / self.pages
        self.raw_m2 += delta * (raw - self.raw_mean)
        if self.pages >= self.parameters.standardize_pages:
            self.frozen = True
            for pending, target in zip(self.pending_raw, self.pending_targets, strict=True):
                self._update(self._standardized(pending), target)
            self.pending_raw, self.pending_targets = [], []

    def _standardized(self, raw: np.ndarray) -> np.ndarray:
        scale = np.sqrt(self.raw_m2 / max(1, self.pages - 1)) + 1e-6
        x = np.empty(self.raw_dimension + 1)
        x[0] = 1.0
        x[1:-1] = (raw[:-1] - self.raw_mean[:-1]) / scale[:-1]
        x[-1] = raw[-1]  # 3·log1p(keyword score) keeps its absolute meaning
        return x

    def _moments(self, raw: np.ndarray) -> tuple[float, float]:
        if not self.frozen:
            return float(self.mean[0]), float(self.variance[0, 0])
        x = self._standardized(raw)
        return float(x @ self.mean), float(max(0.0, x @ self.variance @ x))

    def _update(self, x: np.ndarray, target: float) -> None:
        sx = self.variance @ x
        s2 = float(x @ sx)
        p = _sigmoid(float(x @ self.mean))
        h = p * (1.0 - p)
        gain = sx / (1.0 + h * s2)
        self.mean += (target - p) * gain
        self.variance -= h * np.outer(gain, sx)

    def save(self, path: Path) -> None:
        buffer = io.BytesIO()
        np.savez(
            buffer, version=CHECKPOINT_VERSION, mean=self.mean, variance=self.variance,
            pages=self.pages, raw_mean=self.raw_mean, raw_m2=self.raw_m2, frozen=self.frozen,
            pending_raw=np.asarray(self.pending_raw).reshape(-1, self.raw_dimension),
            pending_targets=np.asarray(self.pending_targets, float), labels=self.labels,
            ring=self.ring, ring_size=self.ring_size, ring_next=self.ring_next,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_replace_bytes(path, buffer.getvalue())

    @classmethod
    def load(cls, path: Path, raw_dimension: int, parameters: ModelParameters) -> PageModel:
        model = cls(raw_dimension, parameters)
        if not path.exists():
            return model
        with np.load(path) as saved:
            if int(saved["version"]) != CHECKPOINT_VERSION or saved["mean"].shape != model.mean.shape:
                raise ValueError(f"page model checkpoint {path} does not match this encoder")
            model.mean, model.variance = saved["mean"].copy(), saved["variance"].copy()
            model.pages, model.labels = int(saved["pages"]), int(saved["labels"])
            model.raw_mean, model.raw_m2 = saved["raw_mean"].copy(), saved["raw_m2"].copy()
            model.frozen = bool(saved["frozen"])
            model.pending_raw = list(saved["pending_raw"])
            model.pending_targets = [float(value) for value in saved["pending_targets"]]
            ring = saved["ring"]
            model.ring_size = min(int(saved["ring_size"]), len(model.ring))
            model.ring[:model.ring_size] = ring[:model.ring_size]
            model.ring_next = int(saved["ring_next"]) % len(model.ring)
        return model

    def status(self) -> dict[str, object]:
        return {
            "labels": self.labels, "pages": self.pages, "ready": self.frozen,
            "pending_labels": len(self.pending_targets),
            "standardize_pages": self.parameters.standardize_pages,
            "percentile_window": self.ring_size,
            "intercept": float(self.mean[0]), "keyword_weight": float(self.mean[-1]),
            "zero_shot_weight": float(self.mean[-2]),
        }


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-value)) if value >= 0 else math.exp(value) / (1.0 + math.exp(value))


def _entropy(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-12, 1 - 1e-12)
    return -(p * np.log(p) + (1 - p) * np.log(1 - p))


def _predictive(m: float, s2: float) -> tuple[float, float]:
    """Gauss–Hermite posterior predictive p and mutual information (epistemic entropy share)."""
    z = m + math.sqrt(s2) * _GH_NODES
    p = 1.0 / (1.0 + np.exp(-z))
    p_mean = float(p @ _GH_WEIGHTS)
    mutual_information = float(_entropy(np.array(p_mean)) - _entropy(p) @ _GH_WEIGHTS)
    return p_mean, max(0.0, mutual_information)


__all__ = ["ModelParameters", "PageEncoder", "PageModel", "PageScore"]
