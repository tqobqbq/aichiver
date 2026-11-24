"""Dense online Bayesian logistic page model over a static multilingual encoder.

Features are ``[1, standardized embedding, 3·log1p(keyword score)]``. A fixed,
label-free reference sample of page embeddings gives the standardization
moments, so the model scores from its first page, and the yardstick of
``percentile``: the share of reference pages a page outranks under the current
weights. The Gaussian posterior gets one Laplace/Kalman step per label.

What the model has and has not learned is a property of the model, not of a
page: ``LabelCensus`` keeps, per block of labels, what the model expected of
the labeled pages against what the labels said.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import io
import math
from pathlib import Path

import numpy as np

from aichiver.infra.durable_fs import atomic_replace_bytes

ENCODER_TEXT_CHARS = 6000
ENCODER_MAX_TOKENS = 512
CHECKPOINT_VERSION = 2
CENSUS_BLOCK_LABELS = 200
CENSUS_STATUS_BLOCKS = 25
_CENSUS_FIELDS = ("labels", "positives", "expected", "flagged", "flagged_positives", "log_loss")
_UNBIASED_ARMS = ("random", "audit")


class PageEncoder:
    """L2-normalized static embeddings; a page without known tokens encodes to zeros."""

    def __init__(self, model_dir: Path) -> None:
        from model2vec import StaticModel

        if not (model_dir / "config.json").is_file():
            raise FileNotFoundError(f"page encoder files are missing in {model_dir}")
        self._model = StaticModel.from_pretrained(str(model_dir))
        # Loading parses an 18 MB tokenizer JSON and leaves ~0.5 GB of freed heap; return it.
        ctypes.CDLL(None).malloc_trim(0)
        self.dimension = int(self._model.dim)

    def embed(self, texts: list[str]) -> np.ndarray:
        vectors = np.asarray(self._model.encode(
            [text[:ENCODER_TEXT_CHARS] for text in texts], max_length=ENCODER_MAX_TOKENS,
        ), np.float64)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        return np.divide(vectors, norms, out=np.zeros_like(vectors), where=norms > 0)

    def raw_features(self, text: str, keyword_score: float) -> np.ndarray:
        """``[embedding, 3·log1p(keyword score)]`` before standardization."""
        return np.append(self.embed([text])[0], 3.0 * math.log1p(keyword_score))


@dataclass(frozen=True, slots=True)
class ModelParameters:
    prior_intercept: float
    prior_keyword_weight: float
    intercept_variance: float
    weight_variance_total: float


@dataclass(frozen=True, slots=True)
class PageScore:
    """Relevance probability at the posterior mean and the share of reference pages outranked."""

    p: float
    percentile: float


class LabelCensus:
    """Per block of labels and labeling arm: the model's estimate just before each label against the label.

    A block whose expected and observed positives still move apart, or whose
    surprises still fall, is a model that has not finished learning; a stable
    remainder is what these features cannot express. Random and audit labels
    are drawn without regard to the estimate, so their log loss is comparable
    over time.
    """

    def __init__(self, arms: tuple[str, ...]) -> None:
        self.arms = arms
        self.blocks = np.zeros((1, len(arms), len(_CENSUS_FIELDS)))

    def record(self, arm: str, p: float, target: float) -> None:
        if self.blocks[-1, :, 0].sum() >= CENSUS_BLOCK_LABELS:
            self.blocks = np.concatenate([self.blocks, np.zeros_like(self.blocks[:1])])
        flagged = p >= 0.5
        loss = -math.log(max(p if target else 1.0 - p, 1e-12))
        self.blocks[-1, self.arms.index(arm)] += (1.0, target, p, flagged, flagged * target, loss)

    def status(self) -> list[dict[str, object]]:
        first = max(0, len(self.blocks) - CENSUS_STATUS_BLOCKS)
        return [self._block(first + offset, block) for offset, block in enumerate(self.blocks[first:])]

    def _block(self, index: int, block: np.ndarray) -> dict[str, object]:
        labels, positives, _, flagged, flagged_positives, _ = block.sum(axis=0)
        unbiased = block[[self.arms.index(arm) for arm in _UNBIASED_ARMS]].sum(axis=0)
        return {
            "first_label": index * CENSUS_BLOCK_LABELS + 1,
            "labels": int(labels),
            "arms": {
                arm: {"labels": int(row[0]), "positives": int(row[1]), "expected_positives": round(float(row[2]), 3)}
                for arm, row in zip(self.arms, block, strict=True) if row[0]
            },
            "missed_positives": int(positives - flagged_positives),
            "false_alarms": int(flagged - flagged_positives),
            "unbiased_labels": int(unbiased[0]),
            "unbiased_log_loss": round(float(unbiased[5] / unbiased[0]), 4) if unbiased[0] else None,
            "verify_labels": int(flagged),
            "verify_precision": round(float(flagged_positives / flagged), 4) if flagged else None,
        }


class PageModel:
    """Not thread-safe; the learning runtime serializes every call."""

    def __init__(self, reference: np.ndarray, parameters: ModelParameters, arms: tuple[str, ...]) -> None:
        """``reference`` holds the embeddings of the label-free reference pages, one per row."""
        reference = np.asarray(reference, np.float64)
        self.center = reference.mean(axis=0)
        self.scale = np.maximum(reference.std(axis=0), 1e-6)
        self._reference = (reference - self.center) / self.scale
        d = reference.shape[1] + 2
        self.mean = np.zeros(d)
        self.mean[0], self.mean[-1] = parameters.prior_intercept, parameters.prior_keyword_weight
        self.variance = np.eye(d) * (parameters.weight_variance_total / (d - 1))
        self.variance[0, 0] = parameters.intercept_variance
        self.labels = 0
        self.census = LabelCensus(arms)
        self._reference_logits: np.ndarray | None = None

    def score(self, raw: np.ndarray) -> PageScore:
        logit = float(self._features(raw) @ self.mean)
        if self._reference_logits is None:
            # Reference pages carry no keyword feature: their rank needs embeddings only.
            self._reference_logits = np.sort(self.mean[0] + self._reference @ self.mean[1:-1])
        rank = np.searchsorted(self._reference_logits, logit) / len(self._reference_logits)
        return PageScore(_sigmoid(logit), float(rank))

    def update(self, raw: np.ndarray, target: float, arm: str) -> None:
        x = self._features(raw)
        sx = self.variance @ x
        s2 = float(x @ sx)
        p = _sigmoid(float(x @ self.mean))
        self.census.record(arm, p, target)
        h = p * (1.0 - p)
        gain = sx / (1.0 + h * s2)
        self.mean += (target - p) * gain
        self.variance -= h * np.outer(gain, sx)
        self.labels += 1
        self._reference_logits = None

    def _features(self, raw: np.ndarray) -> np.ndarray:
        x = np.empty(len(self.mean))
        x[0] = 1.0
        x[1:-1] = (raw[:-1] - self.center) / self.scale
        x[-1] = raw[-1]  # 3·log1p(keyword score) keeps its absolute meaning
        return x

    def save(self, path: Path) -> None:
        buffer = io.BytesIO()
        np.savez(
            buffer, version=CHECKPOINT_VERSION, mean=self.mean, variance=self.variance, labels=self.labels,
            center=self.center, census=self.census.blocks,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_replace_bytes(path, buffer.getvalue())

    @classmethod
    def load(cls, path: Path, reference: np.ndarray, parameters: ModelParameters, arms: tuple[str, ...]) -> PageModel:
        model = cls(reference, parameters, arms)
        if not path.exists():
            return model
        with np.load(path) as saved:
            if (int(saved["version"]) != CHECKPOINT_VERSION or saved["mean"].shape != model.mean.shape
                    or not np.array_equal(saved["center"], model.center)
                    or saved["census"].shape[1:] != model.census.blocks.shape[1:]):
                raise ValueError(f"page model checkpoint {path} does not match this encoder and reference sample")
            model.mean, model.variance = saved["mean"].copy(), saved["variance"].copy()
            model.labels, model.census.blocks = int(saved["labels"]), saved["census"].copy()
        return model

    def status(self) -> dict[str, object]:
        return {
            "labels": self.labels, "reference_pages": len(self._reference),
            "intercept": float(self.mean[0]), "keyword_weight": float(self.mean[-1]),
            "census": self.census.status(),
        }


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-value)) if value >= 0 else math.exp(value) / (1.0 + math.exp(value))


__all__ = ["LabelCensus", "ModelParameters", "PageEncoder", "PageModel", "PageScore"]
