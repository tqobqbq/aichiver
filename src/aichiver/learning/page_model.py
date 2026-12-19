"""Three logistic page predictions with dense and lexical views for active sampling.

D drives admission, percentile and verification. Strong relevance is D times
the conditional strength probability. Discovery is independent of both.
The auxiliary views supply Fisher information and disagreement only.
"""

from __future__ import annotations

import ctypes
import io
import math
import random
from array import array
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import xxhash
from scipy import sparse as sp
from scipy.optimize import minimize
from scipy.special import expit

from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.page_targets import (
    SPARSE_DIM,
    PageRegressions,
    PageTargets,
    dense_features,
)
from aichiver.learning.reference import ReferenceSample
from aichiver.learning.topic.features import (
    SCALAR_FEATURE_COUNT,
    features_from_readable_text,
)
from aichiver.learning.topic.sections import SECTION_FEATURE_COUNT, section_features
from aichiver.learning.topic.term_proposals import sparse_lexical_tokens

ENCODER_TEXT_CHARS = 24_000
ENCODER_WINDOW_LIMIT = 8_000
SPARSE_MAX_CHARS = 4_096
MAX_LABEL_BUFFER = 4_000
CHECKPOINT_VERSION = 5
CENSUS_BLOCK_LABELS = 200
CENSUS_STATUS_BLOCKS = 25
_CENSUS_FIELDS = ("labels", "positives", "expected", "flagged", "flagged_positives", "weighted_loss", "weight")
_RESERVOIR_MILESTONES = frozenset((16, 64, 256, 512, 1024))


def _windowed_text(text: str) -> str:
    """Keep full text up to 8k chars; spread four 2k windows over longer pages (up to 24k)."""
    if len(text) <= ENCODER_WINDOW_LIMIT:
        return text
    bounded = text[:ENCODER_TEXT_CHARS]
    n = len(bounded)
    w = ENCODER_WINDOW_LIMIT // 4
    starts = (0, (n - w) // 3, 2 * (n - w) // 3, n - w)
    return "\n".join(bounded[s : s + w] for s in starts)


class PageEncoder:
    """L2-normalized static embeddings without 512-token truncation."""

    def __init__(self, model_dir: Path) -> None:
        from model2vec import StaticModel

        if not (model_dir / "config.json").is_file():
            raise FileNotFoundError(f"page encoder files are missing in {model_dir}")
        self._model = StaticModel.from_pretrained(str(model_dir))
        # Loading parses an 18 MB tokenizer JSON and leaves ~0.5 GB of freed heap; return it.
        ctypes.CDLL(None).malloc_trim(0)
        self.dimension = int(self._model.dim)
        digest = xxhash.xxh3_128(self._model.embedding)
        digest.update((model_dir / "tokenizer.json").read_bytes())
        self.fingerprint = digest.hexdigest()

    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float64)
        prepared = [_windowed_text(text) for text in texts]
        vectors = np.asarray(self._model.encode(prepared, max_length=None), np.float64)
        norms = np.linalg.norm(vectors, axis=1, keepdims=True)
        return np.divide(vectors, norms, out=np.zeros_like(vectors), where=norms > 0)

    def encode(self, text: str) -> np.ndarray:
        return self.embed([text])[0]


def _sparse_windowed_text(text: str, max_chars: int) -> str:
    """Keep full text up to max_chars; spread 4 uniform windows over longer pages (up to 24k)."""
    if len(text) <= max_chars:
        return text
    bounded = text[:ENCODER_TEXT_CHARS]
    n = len(bounded)
    w = max(1, max_chars // 4)
    if n <= 4 * w:
        return bounded[:max_chars]
    starts = (0, (n - w) // 3, 2 * (n - w) // 3, n - w)
    return "\n".join(bounded[s : s + w] for s in starts)


def fast_sparse_hash(
    text: str,
    *,
    confirmed_terms: tuple[str, ...] = (),
    max_chars: int = SPARSE_MAX_CHARS,
) -> dict[int, float]:
    """L2-normalized signed xxhash over 4-window stride-1 char 3-grams + adaptive tokens (log1p TF)."""
    bounded = _sparse_windowed_text(text, max_chars)
    if not bounded:
        return {}
    counts: dict[int, float] = {}
    mask = SPARSE_DIM - 1
    n = len(bounded)
    if n >= 3:
        for gram, tf in Counter(bounded[i : i + 3] for i in range(n - 2)).items():
            h = xxhash.xxh32_intdigest(gram)
            idx = h & mask
            w = math.log1p(tf)
            counts[idx] = counts.get(idx, 0.0) + (w if (h & 0x80000000) else -w)
    toks = sparse_lexical_tokens(bounded, confirmed_terms=confirmed_terms, max_chars=len(bounded))
    if toks:
        for tok, tf in Counter(toks).items():
            h = xxhash.xxh32_intdigest(f"t:{tok}")
            idx = h & mask
            w = 2.0 * math.log1p(tf)
            counts[idx] = counts.get(idx, 0.0) + (w if (h & 0x80000000) else -w)
    norm_sq = sum(v * v for v in counts.values())
    if norm_sq <= 0.0:
        return {}
    inv = 1.0 / math.sqrt(norm_sq)
    return {idx: val * inv for idx, val in counts.items() if val != 0.0}


@dataclass(frozen=True, slots=True)
class ModelParameters:
    prior_intercept: float
    prior_keyword_weight: float
    intercept_variance: float
    weight_variance_total: float
    reservoir_size: int = 2000
    refit_every: int = 25


@dataclass(frozen=True, slots=True)
class PageScore:
    """Direct relevance, its reference percentile and auxiliary probabilities."""

    p: float
    percentile: float
    fisher_info: float = 0.0
    disagreement: float = 0.0
    strong: float = 0.0
    discovery: float = 0.0


class LabelCensus:
    """Per block of labels and labeling arm: the model's estimate just before each label against the label."""

    def __init__(self, arms: tuple[str, ...]) -> None:
        self.arms = arms
        self.blocks = np.zeros((1, len(arms), len(_CENSUS_FIELDS)))

    def record(self, arm: str, p: float, target: float, propensity: float = 1.0) -> None:
        if self.blocks[-1, :, 0].sum() >= CENSUS_BLOCK_LABELS:
            self.blocks = np.concatenate([self.blocks, np.zeros_like(self.blocks[:1])])
        flagged = p >= 0.5
        loss = -math.log(max(p if target else 1.0 - p, 1e-12))
        weight = 1.0 / propensity if arm == "random" else 1.0
        self.blocks[-1, self.arms.index(arm)] += (1, target, p, flagged, flagged * target, weight * loss, weight)

    def status(self) -> list[dict[str, object]]:
        first = max(0, len(self.blocks) - CENSUS_STATUS_BLOCKS)
        return [self._block(first + offset, block) for offset, block in enumerate(self.blocks[first:])]

    def _block(self, index: int, block: np.ndarray) -> dict[str, object]:
        labels, positives, _, flagged, flagged_positives, _, _ = block.sum(axis=0)
        unbiased = block[self.arms.index("random")] if "random" in self.arms else np.zeros(len(_CENSUS_FIELDS))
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
            "unbiased_log_loss": round(float(unbiased[5] / unbiased[6]), 4) if unbiased[6] else None,
            "verify_labels": int(flagged),
            "verify_precision": round(float(flagged_positives / flagged), 4) if flagged else None,
        }


@dataclass(slots=True)
class LabeledPage:
    """One bounded feature vector shared by the three outcomes. No text is retained."""

    embedding: np.ndarray
    scalars: np.ndarray
    sections: np.ndarray
    lexical: sp.csr_matrix
    targets: np.ndarray
    apex_key: int | None
    capture_id: int | None

    @classmethod
    def encode(
        cls, embedding: np.ndarray, scalars: np.ndarray, sections: np.ndarray, sparse_vec: dict[int, float],
        targets: PageTargets, *, apex_key: int | None, capture_id: int | None,
    ) -> LabeledPage:
        return cls(
            embedding.astype(np.float32), scalars.astype(np.float32), sections.astype(np.float32),
            _dicts_to_csr([sparse_vec], SPARSE_DIM).astype(np.float32), targets.array(), apex_key, capture_id,
        )


class PageModel:
    """Online page model. Not thread-safe; runtime serializes every call."""

    def __init__(
        self,
        dimension: int,
        parameters: ModelParameters,
        arms: tuple[str, ...],
        *,
        reference: ReferenceSample | None = None,
        reference_vocabulary: KeywordMatcherSnapshot | None = None,
        encoder_fingerprint: str = "",
        seed: int = 1,
    ) -> None:
        self.dimension = int(dimension)
        self.parameters = parameters
        self.arms = tuple(arms)
        self._rng = random.Random(seed)
        self._signature = xxhash.xxh3_128_hexdigest(f"{encoder_fingerprint}:{reference_vocabulary!r}")
        self.pretrained_path: Path | None = None

        d = 1 + self.dimension + SCALAR_FEATURE_COUNT
        self._prior_mean = np.zeros(d, dtype=np.float64)
        self._prior_mean[0] = parameters.prior_intercept
        kw = parameters.prior_keyword_weight
        if kw > 0.0:
            self._prior_mean[1 + self.dimension :] = np.array(
                [kw, 0.7 * kw, 0.7 * kw, -0.5, 0.2, 0.0], dtype=np.float64,
            )
        self._prior_prec = np.empty(d, dtype=np.float64)
        self._prior_prec[0] = 1.0 / parameters.intercept_variance
        self._prior_prec[1 : 1 + self.dimension] = self.dimension / parameters.weight_variance_total
        self._prior_prec[1 + self.dimension :] = 0.35

        self.mean = self._prior_mean.copy()
        self.variance = np.diag(1.0 / self._prior_prec)
        self.regressions = PageRegressions(self.dimension)
        self.regressions.set_cold_start(self._prior_mean[0], self._prior_mean[1 + self.dimension:])
        self._buffer: list[LabeledPage] = []
        self._last_delta_w = 1.0
        self._reference_probabilities: np.ndarray | None = None
        self._reference_dense: np.ndarray | None = None
        self._ref_Xsp_csr: sp.csr_matrix | None = None
        self._sp_idf: np.ndarray | None = None
        self._sp_w: np.ndarray | None = None
        self._sp_b = self._sp_ref_mean = 0.0
        self._sp_ref_scale = 1.0
        self._base_vocabulary = reference_vocabulary
        self.census = LabelCensus(self.arms)

        # Reference standardization & background population (bootstrap OR online reservoir)
        self._res_embs: list[np.ndarray] = []
        self._res_scalars: list[np.ndarray] = []
        self._res_sparse: list[dict[int, float]] = []
        self._res_sections: list[np.ndarray] = []
        self._res_seen = 0
        self._bootstrap_texts: tuple[str, ...] = ()
        self._bootstrap_terms = () if reference_vocabulary is None else reference_vocabulary.confirmed_dictionary
        self._reference_size = 0
        if reference is not None:
            raw = np.asarray(reference.embeddings, np.float64)
            if raw.ndim != 2 or raw.shape[1] != self.dimension or len(raw) < 2:
                raise ValueError("reference sample embeddings do not match encoder dimension")
            self._reference_mode = "bootstrap"
            self.center = raw.mean(axis=0)
            self.scale = np.maximum(raw.std(axis=0), 1e-4)
            self._reference = raw
            self._bootstrap_texts = tuple(reference.texts)
            self._reference_size = len(raw)
            self._bootstrap_scalars = np.stack([
                features_from_readable_text(text, reference_vocabulary).scalar_features() for text in reference.texts
            ])
        else:
            self._reference_mode = "online_reservoir"
            self.center = np.zeros(self.dimension, dtype=np.float64)
            self.scale = np.full(self.dimension, 1.0 / math.sqrt(max(self.dimension, 1)), dtype=np.float64)
            self._reference = np.empty((0, self.dimension), dtype=np.float64)

    @property
    def labels(self) -> int:
        return int(self.regressions.counts[0])

    @property
    def last_delta_w(self) -> float:
        return self._last_delta_w

    @property
    def reference_mode(self) -> str:
        return self._reference_mode

    def observe_unlabeled(
        self,
        embedding: np.ndarray,
        sparse_vec: dict[int, float] | None = None,
        *, scalars: np.ndarray | None = None, sections: np.ndarray | None = None,
    ) -> None:
        """Feed a committed fetched page into the online self-bootstrapping reservoir."""
        if self._reference_mode != "online_reservoir":
            return
        emb = np.asarray(embedding, dtype=np.float32)
        if emb.shape != (self.dimension,):
            return
        self._res_seen += 1
        cap = self.parameters.reservoir_size
        sp_vec = {} if sparse_vec is None else sparse_vec
        sc = np.zeros(SCALAR_FEATURE_COUNT, np.float32) if scalars is None else np.asarray(scalars, np.float32)
        layout = np.zeros(SECTION_FEATURE_COUNT, np.float32) if sections is None else sections.astype(np.float32)
        should_refresh = False
        if len(self._res_embs) < cap:
            self._res_embs.append(emb)
            self._res_sparse.append(sp_vec)
            self._res_scalars.append(sc)
            self._res_sections.append(layout)
            n = len(self._res_embs)
            should_refresh = (n in _RESERVOIR_MILESTONES) or (n == cap)
        else:
            slot = self._rng.randrange(self._res_seen)
            if slot < cap:
                self._res_embs[slot] = emb
                self._res_sparse[slot] = sp_vec
                self._res_scalars[slot] = sc
                self._res_sections[slot] = layout
                self._invalidate_reference()
            should_refresh = (self._res_seen % cap == 0)
        if should_refresh:
            self._refresh_reservoir()

    def _refresh_reservoir(self) -> None:
        if len(self._res_embs) < 2:
            return
        raw = np.asarray(self._res_embs, dtype=np.float64)
        self.center = raw.mean(axis=0)
        self.scale = np.maximum(raw.std(axis=0), 1e-4)
        self._reference_size = len(raw)
        self._invalidate_reference()
        if self.labels:
            self._fit_sampling_views()

    def _invalidate_reference(self) -> None:
        self._reference_dense = self._ref_Xsp_csr = self._sp_idf = self._reference_probabilities = None

    def _features(self, embedding: np.ndarray, scalars: np.ndarray) -> np.ndarray:
        x = np.empty(len(self.mean), dtype=np.float64)
        x[0] = 1.0
        x[1 : 1 + self.dimension] = (embedding - self.center) / self.scale
        x[1 + self.dimension :] = scalars
        return x

    def _ensure_ref_sparse_csr(self) -> sp.csr_matrix | None:
        if self._ref_Xsp_csr is not None:
            return self._ref_Xsp_csr
        if self._reference_mode == "online_reservoir":
            if not self._res_sparse:
                return None
            raw_csr = _dicts_to_csr(self._res_sparse[:self._reference_size], SPARSE_DIM)
        elif self._bootstrap_texts:
            raw_csr = _dicts_to_csr(
                (fast_sparse_hash(t, confirmed_terms=self._bootstrap_terms) for t in self._bootstrap_texts), SPARSE_DIM,
            )
        else:
            return None
        n_ref = raw_csr.shape[0]
        if n_ref >= 16 and raw_csr.nnz > 0:
            df = np.bincount(raw_csr.indices, minlength=SPARSE_DIM)
            idf = np.log((n_ref + 1.0) / (df + 1.0)) + 1.0
            self._sp_idf = idf / float(np.mean(idf))
        self._ref_Xsp_csr = raw_csr
        return self._ref_Xsp_csr

    def prepare_reference(self) -> np.ndarray:
        """Build the reference distribution at startup, before a page request holds the model lock."""
        if self._reference_probabilities is not None:
            return self._reference_probabilities
        n = self._reference_size
        if not n:
            return np.empty(0)
        if self._reference_dense is None:
            if self._reference_mode == "bootstrap":
                sections = np.stack([section_features(t, self._base_vocabulary) for t in self._bootstrap_texts])
                self._reference_dense = dense_features(self._reference, self._bootstrap_scalars, sections)
            else:
                self._reference_dense = dense_features(
                    np.asarray(self._res_embs[:n]), np.asarray(self._res_scalars[:n]), np.asarray(self._res_sections[:n]),
                )
        logits = self.regressions.reference_logits(self._reference_dense, self._ensure_ref_sparse_csr())
        self._reference_probabilities = np.sort(expit(logits))
        return self._reference_probabilities

    def _sampling_signals(
        self, embedding: np.ndarray, scalars: np.ndarray, sparse_vec: dict[int, float],
    ) -> tuple[float, float]:
        x = self._features(embedding, scalars)
        p_dense = float(expit(x @ self.mean))
        s2 = max(0.0, float(x @ (self.variance @ x)))
        h = p_dense * (1.0 - p_dense)
        fisher = (h * s2) / (1.0 + h * s2)
        if self._sp_w is not None and sparse_vec:
            if self._sp_idf is None and self._reference_size >= 16:
                self._ensure_ref_sparse_csr()
            z_sp = _sparse_dot(self._sp_w, sparse_vec, self._sp_idf) + self._sp_b
            z_adj = (z_sp - self._sp_ref_mean) / self._sp_ref_scale
            other = float(expit(self.mean[0] + 1.5 * z_adj))
        else:
            end = 1 + self.dimension
            other = float(expit(x[:end] @ self.mean[:end]))
        return fisher, abs(p_dense - other)

    def score(
        self, embedding: np.ndarray, scalars: np.ndarray, text: str = "", *,
        sections: np.ndarray | None = None, sparse_vec: dict[int, float] | None = None,
    ) -> PageScore:
        if sparse_vec is None:
            sparse_vec = fast_sparse_hash(text, confirmed_terms=self._bootstrap_terms)
        if sections is None:
            sections = section_features(text, self._base_vocabulary)
        dense = dense_features(embedding, scalars, sections)
        d, c, u = self.regressions.predict(dense, sparse_vec)
        fisher, disagreement = self._sampling_signals(embedding, scalars, sparse_vec)
        ref = self.prepare_reference()
        denominator = len(ref) + int(self._reference_mode == "online_reservoir")
        percentile = float(np.searchsorted(ref, d) / denominator) if denominator else 0.0
        return PageScore(float(d), percentile, fisher, disagreement, strong=float(d * c), discovery=float(u))

    def fit(self, pages: list[LabeledPage]) -> None:
        """Fit a fresh model on a chronological, deduplicated export. No simulated online census."""
        if not 0 < len(pages) <= MAX_LABEL_BUFFER:
            raise ValueError(f"expected between 1 and {MAX_LABEL_BUFFER} labeled pages")
        self._buffer = pages.copy()
        targets = np.stack([page.targets for page in pages])
        self.regressions.counts = np.isfinite(targets).sum(axis=0)
        self._exact_refit(initial=True)

    def update(
        self, embedding: np.ndarray, scalars: np.ndarray, targets: PageTargets, arm: str, *,
        text: str = "", sections: np.ndarray | None = None, sparse_vec: dict[int, float] | None = None,
        propensity: float = 1.0, apex_key: int | None = None, capture_id: int | None = None,
    ) -> None:
        if targets.direct is None and targets.discovery is None:
            return
        if sparse_vec is None:
            sparse_vec = fast_sparse_hash(text, confirmed_terms=self._bootstrap_terms)
        if sections is None:
            sections = section_features(text, self._base_vocabulary)
        row = LabeledPage.encode(
            embedding, scalars, sections, sparse_vec, targets, apex_key=apex_key, capture_id=capture_id,
        )
        # A correction replaces the capture's evidence, including masks, instead of voting twice.
        if capture_id is not None:
            for index, previous in enumerate(self._buffer):
                if previous.capture_id == capture_id:
                    self._buffer[index] = row
                    old_mask = np.isfinite(previous.targets)
                    new_mask = np.isfinite(row.targets)
                    self.regressions.counts -= old_mask
                    self.regressions.counts += new_mask
                    self._exact_refit(tuple(np.flatnonzero(old_mask | new_mask)))
                    return
        self._buffer.append(row)
        if len(self._buffer) > MAX_LABEL_BUFFER:
            self._buffer.pop(0)
        dense = dense_features(embedding, scalars, sections)
        before = self.regressions.update(dense, sparse_vec, row.targets)
        if targets.direct is not None:
            self.census.record(arm, before, targets.direct, propensity)
            self._reference_probabilities = None
            x = self._features(embedding, scalars)
            sx = self.variance @ x
            p = float(expit(x @ self.mean))
            h = p * (1.0 - p)
            gain = sx / (1.0 + h * max(0.0, float(x @ sx)))
            self.mean += (targets.direct - p) * gain
            self.variance -= h * np.outer(gain, sx)

        due = np.isfinite(row.targets) & (self.regressions.counts % self.parameters.refit_every == 0)
        if due.any():
            self._exact_refit(tuple(np.flatnonzero(due)))

    def _exact_refit(self, columns: tuple[int, ...] = (0, 1, 2), *, initial: bool = False) -> None:
        rows = self._buffer
        dense = dense_features(
            np.stack([r.embedding for r in rows]), np.stack([r.scalars for r in rows]),
            np.stack([r.sections for r in rows]),
        )
        lexical = sp.vstack([r.lexical for r in rows], format="csr", dtype=np.float64)
        targets = np.stack([r.targets for r in rows])
        hosts = [r.apex_key for r in rows]
        if initial and self.labels > self.parameters.refit_every:
            # Seed the adaptive sampling rate with the change over the last full interval.
            stop = np.flatnonzero(np.isfinite(targets[:, 0]))[-self.parameters.refit_every]
            self.regressions.fit(
                dense[:stop], lexical[:stop], targets[:stop], _host_weights(hosts[:stop]), columns=(0,),
            )
        previous = self.regressions.weights[0].copy()
        self.regressions.fit(dense, lexical, targets, _host_weights(hosts), columns=columns)
        if 0 in columns:
            if not self.labels:
                self.regressions.set_cold_start(self._prior_mean[0], self._prior_mean[1 + self.dimension:])
            current = self.regressions.weights[0]
            self._last_delta_w = float(np.linalg.norm(current - previous) / max(1.0, np.linalg.norm(current)))
            self._reference_probabilities = None
            self._fit_sampling_views()

    def _fit_sampling_views(self) -> None:
        """Only direct labels inform Fisher information and dense/lexical disagreement."""
        rows = [r for r in self._buffer if np.isfinite(r.targets[0])]
        self._sp_w = None
        if not rows:
            self.mean = self._prior_mean.copy()
            self.variance = np.diag(1.0 / self._prior_prec)
            return
        X = np.stack([self._features(r.embedding, r.scalars) for r in rows])
        y = np.array([r.targets[0] for r in rows])
        sw = _host_weights([r.apex_key for r in rows])
        self.mean, self.variance = _fit_dense_map(X, y, sw, self._prior_mean, self._prior_prec, w_init=self.mean)
        if y.sum() < 6 or len(y) - y.sum() < 20:
            return
        ref = self._ensure_ref_sparse_csr()
        lexical = sp.vstack([r.lexical for r in rows], format="csr", dtype=np.float64)
        if not lexical.nnz:
            return
        X_sp = _apply_idf_csr(lexical, self._sp_idf)
        self._sp_w, self._sp_b = _fit_sparse_lr(X_sp, y, sw, reg=1.0 / 3.0)
        background = _apply_idf_csr(ref, self._sp_idf) if ref is not None and ref.shape[0] >= 16 else X_sp[y < 0.5]
        logits = background @ self._sp_w + self._sp_b
        self._sp_ref_mean = float(logits.mean())
        self._sp_ref_scale = max(float(logits.std()), 0.5)

    def save(self, path: Path, *, compressed: bool = False) -> None:
        rows = self._buffer
        buf_sp = sp.vstack([r.lexical for r in rows], format="csr") if rows else sp.csr_matrix((0, SPARSE_DIM))
        res_sp = _dicts_to_csr(self._res_sparse, SPARSE_DIM)
        buffer = io.BytesIO()
        write = np.savez_compressed if compressed else np.savez
        write(
            buffer, version=CHECKPOINT_VERSION, dimension=self.dimension, signature=self._signature,
            reference_mode=self._reference_mode, arms=self.arms,
            weights=self.regressions.weights, counts=self.regressions.counts, last_delta_w=self._last_delta_w,
            mean=self.mean, variance=self.variance, center=self.center, scale=self.scale,
            census=self.census.blocks,
            sp_w=np.array([]) if self._sp_w is None else self._sp_w,
            sp_b=self._sp_b, sp_ref_mean=self._sp_ref_mean, sp_ref_scale=self._sp_ref_scale,
            res_embs=np.asarray(self._res_embs), res_seen=self._res_seen,
            res_rng=np.array(self._rng.getstate()[1], dtype=np.uint32), res_active_count=self._reference_size,
            res_scalars=np.asarray(self._res_scalars), res_sections=np.asarray(self._res_sections),
            res_sp_indptr=res_sp.indptr, res_sp_indices=res_sp.indices, res_sp_data=res_sp.data,
            buf_embs=np.asarray([r.embedding for r in rows]), buf_scalars=np.asarray([r.scalars for r in rows]),
            buf_sections=np.asarray([r.sections for r in rows]), buf_targets=np.asarray([r.targets for r in rows]),
            buf_apex=np.array([-1 if r.apex_key is None else r.apex_key for r in rows], dtype=np.int64),
            buf_capture=np.array([-1 if r.capture_id is None else r.capture_id for r in rows], dtype=np.int64),
            buf_sp_indptr=buf_sp.indptr, buf_sp_indices=buf_sp.indices, buf_sp_data=buf_sp.data,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_replace_bytes(path, buffer.getvalue())

    @classmethod
    def load(
        cls, path: Path, dimension: int, parameters: ModelParameters, arms: tuple[str, ...], *,
        reference: ReferenceSample | None = None, reference_vocabulary: KeywordMatcherSnapshot | None = None,
        encoder_fingerprint: str = "", pretrained: Path | None = None, seed: int = 1,
    ) -> PageModel:
        model = cls(
            dimension, parameters, arms, reference=reference, reference_vocabulary=reference_vocabulary,
            encoder_fingerprint=encoder_fingerprint, seed=seed,
        )
        initial = not path.exists()
        if initial:
            if pretrained is None or not pretrained.is_file():
                return model
            path = pretrained
        with np.load(path, allow_pickle=False) as saved:
            if initial and str(saved["signature"]) != model._signature:
                return model
            if (
                int(saved["version"]) != CHECKPOINT_VERSION or int(saved["dimension"]) != model.dimension
                or str(saved["signature"]) != model._signature or tuple(saved["arms"]) != model.arms
                or saved["weights"].shape != model.regressions.weights.shape
            ):
                raise ValueError(f"page model checkpoint {path} does not match the topic, encoder or policy")
            same_reference = (
                str(saved["reference_mode"]) == model._reference_mode
                and (model._reference_mode == "online_reservoir" or np.array_equal(saved["center"], model.center))
            )
            if not initial and not same_reference:
                raise ValueError(f"page model checkpoint {path} does not match this reference sample")
            model.pretrained_path = path if initial else None
            model.regressions.weights = saved["weights"]
            model.regressions.counts = saved["counts"]
            model._last_delta_w = float(saved["last_delta_w"])
            model.census.blocks = saved["census"]
            embs, scalars, sections = saved["buf_embs"], saved["buf_scalars"], saved["buf_sections"]
            targets, apex, capture = saved["buf_targets"], saved["buf_apex"], saved["buf_capture"]
            lexical = sp.csr_matrix(
                (saved["buf_sp_data"], saved["buf_sp_indices"], saved["buf_sp_indptr"]),
                shape=(len(embs), SPARSE_DIM),
            )
            model._buffer = [
                LabeledPage(
                    embs[i], scalars[i], sections[i], lexical.getrow(i), targets[i],
                    None if apex[i] == -1 else int(apex[i]), None if capture[i] == -1 else int(capture[i]),
                )
                for i in range(len(embs))
            ]
            if not same_reference:
                # The three regressions use raw features. Only the auxiliary sampling views are standardized.
                model._fit_sampling_views()
                return model
            model.mean, model.variance = saved["mean"], saved["variance"]
            model._sp_w = saved["sp_w"] if saved["sp_w"].size else None
            model._sp_b = float(saved["sp_b"])
            model._sp_ref_mean = float(saved["sp_ref_mean"])
            model._sp_ref_scale = float(saved["sp_ref_scale"])
            if model._reference_mode == "online_reservoir":
                model.center, model.scale = saved["center"], saved["scale"]
                model._res_seen = int(saved["res_seen"])
                model._rng.setstate((3, tuple(map(int, saved["res_rng"])), None))
                model._reference_size = int(saved["res_active_count"])
                model._res_embs = list(saved["res_embs"])
                model._res_scalars = list(saved["res_scalars"])
                model._res_sections = list(saved["res_sections"])
                model._res_sparse = _csr_arrays_to_dicts(
                    saved["res_sp_indptr"], saved["res_sp_indices"], saved["res_sp_data"],
                )
        return model

    def status(self) -> dict[str, object]:
        d, c, u = map(int, self.regressions.counts)
        return {
            "labels": d,
            "target_counts": {"direct": d, "strong_given_direct": c, "discovery": u},
            "reference_pages": self._reference_size,
            "reference_mode": self._reference_mode,
            "delta_w": round(self._last_delta_w, 4),
            "sparse_active": self._sp_w is not None,
            "kind": "independent_logistic",
            "census": self.census.status(),
        }


def _host_weights(apex_keys: list[int | None]) -> np.ndarray:
    counts = Counter(k for k in apex_keys if k is not None)
    sw = np.array([1.0 if k is None else 1.0 / math.sqrt(counts[k]) for k in apex_keys], dtype=np.float64)
    mean = float(sw.mean()) if len(sw) else 1.0
    return sw / mean if mean > 0 else sw


def _fit_dense_map(
    X: np.ndarray,
    y: np.ndarray,
    sw: np.ndarray,
    prior_mean: np.ndarray,
    prior_prec: np.ndarray,
    *,
    w_init: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    def obj_grad(w: np.ndarray) -> tuple[float, np.ndarray]:
        z = np.clip(X @ w, -30.0, 30.0)
        p = expit(z)
        diff = w - prior_mean
        loss = float(np.sum(sw * (np.logaddexp(0.0, z) - y * z)) + 0.5 * np.sum(prior_prec * diff * diff))
        grad = X.T @ (sw * (p - y)) + prior_prec * diff
        return loss, grad

    res = minimize(obj_grad, w_init, jac=True, method="L-BFGS-B", options={"maxiter": 80, "ftol": 1e-9})
    w_map = np.asarray(res.x, dtype=np.float64)
    z = np.clip(X @ w_map, -30.0, 30.0)
    p = expit(z)
    h = sw * p * (1.0 - p)
    hess = (X.T * h) @ X
    hess[np.diag_indices_from(hess)] += prior_prec
    try:
        cov = np.linalg.inv(hess)
    except np.linalg.LinAlgError:
        cov = np.linalg.pinv(hess)
    return w_map, cov


def _fit_sparse_lr(
    X_sp: sp.csr_matrix,
    y: np.ndarray,
    sw: np.ndarray,
    *,
    reg: float,
) -> tuple[np.ndarray, float]:
    active = np.unique(X_sp.indices)
    if len(active) == 0:
        return np.zeros(SPARSE_DIM, dtype=np.float64), 0.0
    X_sub = X_sp[:, active].tocsr()
    m = len(active)

    def obj_grad(params: np.ndarray) -> tuple[float, np.ndarray]:
        b = params[0]
        w = params[1:]
        z = np.clip(np.asarray(X_sub @ w, dtype=np.float64) + b, -30.0, 30.0)
        p = expit(z)
        loss = float(np.sum(sw * (np.logaddexp(0.0, z) - y * z)) + 0.5 * reg * float(w @ w))
        err = sw * (p - y)
        grad = np.empty(m + 1, dtype=np.float64)
        grad[0] = float(np.sum(err))
        grad[1:] = np.asarray(X_sub.T @ err, dtype=np.float64) + reg * w
        return loss, grad

    x0 = np.zeros(m + 1, dtype=np.float64)
    pos_rate = float(np.clip(np.average(y, weights=sw), 1e-4, 1.0 - 1e-4))
    x0[0] = math.log(pos_rate / (1.0 - pos_rate))
    res = minimize(obj_grad, x0, jac=True, method="L-BFGS-B", options={"maxiter": 60, "ftol": 1e-7})
    full_w = np.zeros(SPARSE_DIM, dtype=np.float64)
    full_w[active] = res.x[1:]
    return full_w, float(res.x[0])


def _apply_idf_csr(X: sp.csr_matrix, idf: np.ndarray | None) -> sp.csr_matrix:
    if idf is None or X.nnz == 0:
        return X
    out = X.copy()
    out.data = out.data * idf[out.indices]
    return out


def _sparse_dot(w: np.ndarray, vec: dict[int, float], idf: np.ndarray | None = None) -> float:
    if idf is None:
        return float(sum(w[idx] * val for idx, val in vec.items()))
    return float(sum(w[idx] * val * idf[idx] for idx, val in vec.items()))


def _dicts_to_csr(vecs: Iterable[dict[int, float]], dim: int) -> sp.csr_matrix:
    indptr = [0]
    indices = array("i")
    data = array("d")
    for vec in vecs:
        if vec:
            indices.extend(vec.keys())
            data.extend(vec.values())
        indptr.append(len(indices))
    return sp.csr_matrix(
        (np.asarray(data, dtype=np.float64), np.asarray(indices, dtype=np.int32), np.asarray(indptr, dtype=np.int32)),
        shape=(len(indptr) - 1, dim),
    )


def _csr_arrays_to_dicts(indptr: np.ndarray, indices: np.ndarray, data: np.ndarray) -> list[dict[int, float]]:
    rows: list[dict[int, float]] = []
    for i in range(len(indptr) - 1):
        s, e = int(indptr[i]), int(indptr[i + 1])
        rows.append({int(indices[j]): float(data[j]) for j in range(s, e)})
    return rows


__all__ = [
    "CHECKPOINT_VERSION",
    "ENCODER_TEXT_CHARS",
    "SPARSE_DIM",
    "LabelCensus",
    "LabeledPage",
    "ModelParameters",
    "PageEncoder",
    "PageModel",
    "PageScore",
    "fast_sparse_hash",
]
