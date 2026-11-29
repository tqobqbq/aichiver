"""Dual-view calibrated online page model: dense semantic + sparse lexical + LightGBM meta-fusion.

Architecture:
  1. Dense view: static multilingual embedding (no 512-token truncation) + 6 decomposed
     keyword/negative/density/structure scalars, updated immediately via Laplace/Kalman step
     and periodically corrected via host-deweighted Exact-MAP L-BFGS-B + exact Hessian inverse.
  2. Sparse lexical view: signed xxhash features over stride-2 char 3-grams + adaptive
     MeCab/ICU + confirmed-domain-trie tokens (32,768 dims), trained with L2 logistic
     regression and aligned on the same reference population as the dense view.
  3. LightGBM meta-fusion: once ``labels >= lgbm_min_labels``, fits a shallow regularized
     GBDT over 3-fold host-grouped OOF ``[z_dense, z_sparse_adj, *scalars]`` and blends
     smoothly with the linear dual-view logit so tail percentiles stay strictly monotonic.
  4. Online self-bootstrapping reservoir (default) or optional bootstrap reference sample:
     tracks standardization moments and aligned reference logits for ``percentile``.
  5. Intercept calibration from predictions made before independently sampled labels arrived.
"""

from __future__ import annotations

from collections import Counter
import ctypes
from dataclasses import dataclass
import io
import math
from pathlib import Path
import random

import numpy as np
from scipy import sparse as sp
from scipy.optimize import brentq, minimize, minimize_scalar
import xxhash

from aichiver.infra.durable_fs import atomic_replace_bytes
from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.learning.reference import ReferenceSample
from aichiver.learning.topic.features import SCALAR_FEATURE_COUNT, features_from_readable_text
from aichiver.learning.topic.term_proposals import sparse_lexical_tokens

ENCODER_TEXT_CHARS = 24_000
ENCODER_WINDOW_LIMIT = 8_000
SPARSE_DIM = 32_768
SPARSE_MAX_CHARS = 4_096
MAX_LABEL_BUFFER = 4_000
CHECKPOINT_VERSION = 4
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
    lgbm_min_labels: int = 200


@dataclass(frozen=True, slots=True)
class PageScore:
    """Calibrated relevance probability, aligned reference percentile, and active-learning signals."""

    p: float
    percentile: float
    fisher_info: float = 0.0
    disagreement: float = 0.0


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
class _LabeledRow:
    emb: np.ndarray  # float16 (dim,)
    scalars: np.ndarray  # float32 (SCALAR_FEATURE_COUNT,)
    sparse: dict[int, float]
    target: float
    arm_idx: int
    propensity: float
    prelabel_logit: float
    apex_key: int | None


class PageModel:
    """Dual-view calibrated online page model. Not thread-safe; runtime serializes every call."""

    def __init__(
        self,
        dimension: int,
        parameters: ModelParameters,
        arms: tuple[str, ...],
        *,
        reference: ReferenceSample | None = None,
        reference_vocabulary: KeywordMatcherSnapshot | None = None,
        seed: int = 1,
    ) -> None:
        self.dimension = int(dimension)
        self.parameters = parameters
        self.arms = tuple(arms)
        self._seed = int(seed)
        self._rng = random.Random(self._seed)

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
        self.labels = 0
        self.census = LabelCensus(self.arms)

        # Reference standardization & background population (bootstrap OR online reservoir)
        self._res_embs: list[np.ndarray] = []
        self._res_scalars: list[np.ndarray] = []
        self._res_sparse: list[dict[int, float]] = []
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
            self._reference = (raw - self.center) / self.scale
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

        # Sparse lexical second view
        self._sp_w: np.ndarray | None = None
        self._sp_b: float = 0.0
        self._sp_ref_mean: float = 0.0
        self._sp_ref_scale: float = 1.0
        self._sp_blend: float = 0.0
        self._ref_Xsp_csr: sp.csr_matrix | None = None
        self._sp_idf: np.ndarray | None = None

        # LightGBM meta-fusion booster (activates once labels >= lgbm_min_labels)
        self._lgb_booster = None

        # Calibration & convergence telemetry
        self._calib_scale: float = 1.0
        self._calib_shift: float = 0.0
        self._last_delta_w: float = 1.0
        self._buffer: list[_LabeledRow] = []
        self._reference_logits: np.ndarray | None = None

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
        *, scalars: np.ndarray | None = None,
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
        should_refresh = False
        if len(self._res_embs) < cap:
            self._res_embs.append(emb)
            self._res_sparse.append(sp_vec)
            self._res_scalars.append(sc)
            n = len(self._res_embs)
            should_refresh = (n in _RESERVOIR_MILESTONES) or (n == cap)
        else:
            slot = self._rng.randrange(self._res_seen)
            if slot < cap:
                self._res_embs[slot] = emb
                self._res_sparse[slot] = sp_vec
                self._res_scalars[slot] = sc
                self._ref_Xsp_csr = None
                self._sp_idf = None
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
        self._ref_Xsp_csr = None
        self._sp_idf = None
        self._reference_logits = None
        if self._buffer:
            self._exact_refit()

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
            raw_csr = _dicts_to_csr([
                fast_sparse_hash(t, confirmed_terms=self._bootstrap_terms) for t in self._bootstrap_texts
            ], SPARSE_DIM)
        else:
            return None
        n_ref = raw_csr.shape[0]
        if n_ref >= 16 and raw_csr.nnz > 0:
            df = np.bincount(raw_csr.indices, minlength=SPARSE_DIM)
            idf = np.log((n_ref + 1.0) / (df + 1.0)) + 1.0
            self._sp_idf = idf / float(np.mean(idf))
            self._ref_Xsp_csr = _apply_idf_csr(raw_csr, self._sp_idf)
        else:
            self._sp_idf = None
            self._ref_Xsp_csr = raw_csr
        return self._ref_Xsp_csr

    def _ensure_reference_logits(self) -> np.ndarray:
        if self._reference_logits is not None:
            return self._reference_logits
        n_ref = self._reference_size
        if n_ref == 0:
            self._reference_logits = np.empty(0, dtype=np.float64)
            return self._reference_logits
        if self._reference_mode == "bootstrap":
            reference, scalars = self._reference, self._bootstrap_scalars
        else:
            reference = (np.asarray(self._res_embs[:n_ref]) - self.center) / self.scale
            scalars = np.asarray(self._res_scalars[:n_ref])
        z_ref_dense = self.mean[0] + reference @ self.mean[1 : 1 + self.dimension] + scalars @ self.mean[1 + self.dimension :]
        if self._sp_w is not None:
            ref_csr = self._ensure_ref_sparse_csr()
            if ref_csr is not None and ref_csr.shape[0] == n_ref:
                z_sp_raw = np.asarray(ref_csr @ self._sp_w, dtype=np.float64) + self._sp_b
                z_ref_sp_adj = (z_sp_raw - self._sp_ref_mean) / self._sp_ref_scale
                z_ref_sp_adj[ref_csr.getnnz(axis=1) == 0] = 0.0
            else:
                z_ref_sp_adj = np.zeros(n_ref, dtype=np.float64)
        else:
            z_ref_sp_adj = np.zeros(n_ref, dtype=np.float64)
        z_ref_linear = z_ref_dense + self._sp_blend * z_ref_sp_adj
        if self._lgb_booster is not None:
            meta_ref = np.column_stack([
                z_ref_dense,
                z_ref_sp_adj,
                scalars,
            ])
            p_meta = np.clip(self._lgb_booster.predict(meta_ref, num_threads=1), 1e-6, 1.0 - 1e-6)
            z_meta = np.log(p_meta / (1.0 - p_meta))
            z_ref = 0.5 * z_ref_linear + 0.5 * z_meta
        else:
            z_ref = z_ref_linear
        self._reference_logits = np.sort(z_ref)
        return self._reference_logits

    def _score_internal(
        self,
        embedding: np.ndarray,
        scalars: np.ndarray,
        sparse_vec: dict[int, float],
    ) -> tuple[np.ndarray, float, float, float, float]:
        """Return ``(x, z_fused, p_cal, fisher_info, disagreement)``."""
        x = self._features(embedding, scalars)
        z_dense = float(x @ self.mean)
        p_dense = _sigmoid(z_dense)
        s2 = max(0.0, float(x @ (self.variance @ x)))
        h = p_dense * (1.0 - p_dense)
        fisher_info = (h * s2) / (1.0 + h * s2)

        if self._sp_w is not None and sparse_vec:
            if self._sp_idf is None and self._reference_size >= 16:
                self._ensure_ref_sparse_csr()
            z_sp_raw = _sparse_dot(self._sp_w, sparse_vec, self._sp_idf) + self._sp_b
            z_sp_adj = (z_sp_raw - self._sp_ref_mean) / self._sp_ref_scale
            p_sparse = _sigmoid(float(self.mean[0]) + 1.5 * z_sp_adj)
            disagreement = abs(p_dense - p_sparse)
        else:
            z_sp_adj = 0.0
            z_emb_only = float(x[: 1 + self.dimension] @ self.mean[: 1 + self.dimension])
            disagreement = abs(_sigmoid(z_emb_only) - p_dense)

        z_linear = z_dense + self._sp_blend * z_sp_adj
        if self._lgb_booster is not None:
            meta_row = np.empty((1, 2 + SCALAR_FEATURE_COUNT), dtype=np.float64)
            meta_row[0, 0] = z_dense
            meta_row[0, 1] = z_sp_adj
            meta_row[0, 2:] = scalars
            p_meta = float(np.clip(self._lgb_booster.predict(meta_row, num_threads=1)[0], 1e-6, 1.0 - 1e-6))
            z_meta = math.log(p_meta / (1.0 - p_meta))
            z_fused = 0.5 * z_linear + 0.5 * z_meta
        else:
            z_fused = z_linear

        p_cal = _sigmoid(self._calib_scale * z_fused + self._calib_shift)
        return x, z_fused, p_cal, fisher_info, disagreement

    def score(
        self,
        embedding: np.ndarray,
        scalars: np.ndarray,
        text: str = "",
        *,
        confirmed_terms: tuple[str, ...] = (),
        sparse_vec: dict[int, float] | None = None,
    ) -> PageScore:
        sp_vec = fast_sparse_hash(text, confirmed_terms=confirmed_terms) if sparse_vec is None else sparse_vec
        _, z_fused, p_cal, fisher_info, disagreement = self._score_internal(embedding, scalars, sp_vec)
        ref_logits = self._ensure_reference_logits()
        if len(ref_logits) == 0:
            percentile = 0.0
        elif self._reference_mode == "online_reservoir":
            percentile = float(np.searchsorted(ref_logits, z_fused) / (len(ref_logits) + 1))
        else:
            percentile = float(np.searchsorted(ref_logits, z_fused) / len(ref_logits))
        return PageScore(p=p_cal, percentile=percentile, fisher_info=fisher_info, disagreement=disagreement)

    def update(
        self,
        embedding: np.ndarray,
        scalars: np.ndarray,
        target: float,
        arm: str,
        *,
        text: str = "",
        confirmed_terms: tuple[str, ...] = (),
        sparse_vec: dict[int, float] | None = None,
        propensity: float = 1.0,
        apex_key: int | None = None,
    ) -> None:
        sp_vec = fast_sparse_hash(text, confirmed_terms=confirmed_terms) if sparse_vec is None else sparse_vec
        x, prelabel_logit, p_cal, _, _ = self._score_internal(embedding, scalars, sp_vec)
        self.census.record(arm, p_cal, target, propensity)

        # Immediate 1-step Laplace update on dense posterior
        sx = self.variance @ x
        s2 = max(0.0, float(x @ sx))
        p_dense = _sigmoid(float(x @ self.mean))
        h = p_dense * (1.0 - p_dense)
        gain = sx / (1.0 + h * s2)
        self.mean += (target - p_dense) * gain
        self.variance -= h * np.outer(gain, sx)
        self.labels += 1
        self._reference_logits = None

        row = _LabeledRow(
            emb=np.asarray(embedding, dtype=np.float16),
            scalars=np.asarray(scalars, dtype=np.float32),
            sparse=sp_vec,
            target=float(target),
            arm_idx=self.arms.index(arm),
            propensity=float(propensity),
            prelabel_logit=prelabel_logit,
            apex_key=apex_key,
        )
        if len(self._buffer) < MAX_LABEL_BUFFER:
            self._buffer.append(row)
        else:
            self._buffer.pop(0)
            self._buffer.append(row)

        refit_every = self.parameters.refit_every
        if len(self._buffer) >= refit_every and self.labels % refit_every == 0:
            self._exact_refit()

    def _exact_refit(self) -> None:
        """Host-deweighted Exact-MAP dense + sparse lexical LR + LightGBM meta + IPW calibration."""
        n = len(self._buffer)
        embs = np.asarray([r.emb for r in self._buffer], dtype=np.float64)
        scalars = np.asarray([r.scalars for r in self._buffer], dtype=np.float64)
        y = np.asarray([r.target for r in self._buffer], dtype=np.float64)
        X = np.empty((n, len(self.mean)), dtype=np.float64)
        X[:, 0] = 1.0
        X[:, 1 : 1 + self.dimension] = (embs - self.center) / self.scale
        X[:, 1 + self.dimension :] = scalars
        sw = _host_weights([r.apex_key for r in self._buffer])

        w_prev = self.mean.copy()
        w_new, cov_new = _fit_dense_map(X, y, sw, self._prior_mean, self._prior_prec, w_init=w_prev)
        self.mean = w_new
        self.variance = cov_new
        self._last_delta_w = float(np.linalg.norm(w_new - w_prev) / max(1.0, np.linalg.norm(w_new)))

        n_pos = int(y.sum())
        n_neg = n - n_pos
        ref_csr = self._ensure_ref_sparse_csr()
        X_sp = _apply_idf_csr(_dicts_to_csr([r.sparse for r in self._buffer], SPARSE_DIM), self._sp_idf)
        if n_pos >= 6 and n_neg >= 20 and X_sp.nnz > 0:
            sp_w, sp_b = _fit_sparse_lr(X_sp, y, sw, reg=1.0 / 3.0)
            self._sp_w = sp_w
            self._sp_b = sp_b
            if ref_csr is not None and ref_csr.shape[0] >= 16:
                ref_logits = np.asarray(ref_csr @ sp_w, dtype=np.float64) + sp_b
            else:
                ref_logits = np.asarray(X_sp[y < 0.5] @ sp_w, dtype=np.float64) + sp_b
            self._sp_ref_mean = float(np.mean(ref_logits))
            self._sp_ref_scale = max(float(np.std(ref_logits)), 0.5)
            self._sp_blend = min(0.8, 0.3 + 0.5 * min(1.0, n_pos / 30.0))
        else:
            self._sp_w = None
            self._sp_blend = 0.0

        if n >= self.parameters.lgbm_min_labels and n_pos >= 10 and n_neg >= 20:
            self._fit_lgbm_meta(X, X_sp, scalars, y, sw)
        else:
            self._lgb_booster = None

        self._fit_calibration()
        self._reference_logits = None

    def _fit_lgbm_meta(
        self,
        X: np.ndarray,
        X_sp: sp.csr_matrix,
        scalars: np.ndarray,
        y: np.ndarray,
        sw: np.ndarray,
    ) -> None:
        import lightgbm as lgb

        n = len(y)
        folds = _host_folds([r.apex_key for r in self._buffer], k=3)
        z_dense_oof = np.zeros(n, dtype=np.float64)
        z_sp_oof = np.zeros(n, dtype=np.float64)
        for fold in range(3):
            val = folds == fold
            tr = ~val
            if not np.any(val) or y[tr].sum() < 3 or (tr.sum() - y[tr].sum()) < 3:
                self._lgb_booster = None
                return
            w_f, _ = _fit_dense_map(X[tr], y[tr], sw[tr], self._prior_mean, self._prior_prec, w_init=self._prior_mean)
            z_dense_oof[val] = X[val] @ w_f
            if self._sp_w is not None and X_sp[tr].nnz > 0:
                sp_wf, sp_bf = _fit_sparse_lr(X_sp[tr], y[tr], sw[tr], reg=1.0 / 3.0)
                raw_sp = np.asarray(X_sp[val] @ sp_wf, dtype=np.float64) + sp_bf
                ref = self._ensure_ref_sparse_csr()
                population = ref if ref is not None and ref.shape[0] >= 16 else X_sp[tr & (y < 0.5)]
                reference_logits = population @ sp_wf + sp_bf
                z_sp_oof[val] = (raw_sp - reference_logits.mean()) / max(reference_logits.std(), 0.5)
                z_sp_oof[val & (X_sp.getnnz(axis=1) == 0)] = 0.0

        meta = np.column_stack([z_dense_oof, z_sp_oof, scalars])
        dataset = lgb.Dataset(meta, label=y, weight=sw, free_raw_data=True)
        params = {
            "objective": "binary",
            "metric": "binary_logloss",
            "boosting_type": "gbdt",
            "num_leaves": 7,
            "max_depth": 3,
            "min_data_in_leaf": max(10, min(20, n // 15)),
            "learning_rate": 0.05,
            "feature_fraction": 0.9,
            "bagging_fraction": 0.85,
            "bagging_freq": 1,
            "lambda_l2": 5.0,
            "n_jobs": 2,
            "verbosity": -1,
            "seed": self._seed,
        }
        self._lgb_booster = lgb.train(params, dataset, num_boost_round=60)

    def _fit_calibration(self) -> None:
        rows = [r for r in self._buffer if self.arms[r.arm_idx] == "random"]
        weights = np.array([1.0 / r.propensity for r in rows])
        effective_n = weights.sum() ** 2 / (weights @ weights) if rows else 0.0
        if effective_n < 15:
            self._calib_scale = 1.0
            self._calib_shift = 0.0
            return
        weights *= effective_n / weights.sum()
        logits = np.array([r.prelabel_logit for r in rows], dtype=np.float64)
        targets = np.array([r.target for r in rows], dtype=np.float64)

        def solve_shift(scale: float) -> float:
            scaled = scale * logits

            def gradient(shift: float) -> float:
                return float(weights @ (_sigmoid_array(scaled + shift) - targets) + shift)

            return float(brentq(gradient, -effective_n, effective_n))

        shift = solve_shift(1.0)
        scale = 1.0
        # Fit regularized temperature scale on informative random + audit prelabel logits
        # to curb high-confidence overconfidence while keeping RANDOM base-rate exact.
        cal_rows = [
            r for r in self._buffer
            if self.arms[r.arm_idx] in ("random", "audit") and abs(r.prelabel_logit) > 0.5
        ]
        if len(cal_rows) >= 6:
            cal_y = np.array([r.target for r in cal_rows], dtype=np.float64)
            if 0.0 < cal_y.sum() < len(cal_y):
                cal_z = np.array([r.prelabel_logit for r in cal_rows], dtype=np.float64)
                cal_w = np.ones(len(cal_rows), dtype=np.float64)

                def temp_obj(a: float) -> float:
                    z = np.clip(a * cal_z + shift, -30.0, 30.0)
                    return float(np.sum(cal_w * (np.logaddexp(0.0, z) - cal_y * z)) + 2.0 * (a - 1.0) ** 2)

                res = minimize_scalar(temp_obj, bounds=(0.40, 1.25), method="bounded")
                if res.success and math.isfinite(float(res.x)):
                    scale = float(res.x)
                    shift = solve_shift(scale)

        self._calib_scale = scale
        self._calib_shift = shift

    def save(self, path: Path) -> None:
        buf_embs = (
            np.asarray([r.emb for r in self._buffer], dtype=np.float16)
            if self._buffer else np.zeros((0, self.dimension), dtype=np.float16)
        )
        buf_scalars = (
            np.asarray([r.scalars for r in self._buffer], dtype=np.float32)
            if self._buffer else np.zeros((0, SCALAR_FEATURE_COUNT), dtype=np.float32)
        )
        buf_targets = np.asarray([r.target for r in self._buffer], dtype=np.float32)
        buf_arms = np.asarray([r.arm_idx for r in self._buffer], dtype=np.uint8)
        buf_props = np.asarray([r.propensity for r in self._buffer], dtype=np.float32)
        buf_apex = np.asarray([-1 if r.apex_key is None else int(r.apex_key) for r in self._buffer], dtype=np.int64)
        buf_sp = _dicts_to_csr([r.sparse for r in self._buffer], SPARSE_DIM)

        res_embs = (
            np.asarray(self._res_embs, dtype=np.float32)
            if self._res_embs else np.zeros((0, self.dimension), dtype=np.float32)
        )
        res_sp = _dicts_to_csr(self._res_sparse, SPARSE_DIM)

        lgb_bytes = (
            self._lgb_booster.model_to_string().encode("utf-8")
            if self._lgb_booster is not None else b""
        )

        buffer = io.BytesIO()
        np.savez(
            buffer,
            version=CHECKPOINT_VERSION,
            dimension=self.dimension,
            reference_mode=np.frombuffer(self._reference_mode.encode("ascii"), dtype=np.uint8),
            mean=self.mean,
            variance=self.variance,
            labels=self.labels,
            center=self.center,
            scale=self.scale,
            census=self.census.blocks,
            calib_scale=self._calib_scale,
            calib_shift=self._calib_shift,
            last_delta_w=self._last_delta_w,
            has_sparse=int(self._sp_w is not None),
            sp_w=np.zeros(0, dtype=np.float64) if self._sp_w is None else self._sp_w,
            sp_b=self._sp_b,
            sp_ref_mean=self._sp_ref_mean,
            sp_ref_scale=self._sp_ref_scale,
            sp_blend=self._sp_blend,
            lgb_model=np.frombuffer(lgb_bytes, dtype=np.uint8),
            res_embs=res_embs,
            res_seen=self._res_seen,
            res_rng=np.array(self._rng.getstate()[1], dtype=np.uint32),
            res_active_count=self._reference_size,
            res_scalars=np.asarray(self._res_scalars, dtype=np.float32),
            res_logits=np.array([]) if self._reference_logits is None else self._reference_logits,
            res_sp_indptr=res_sp.indptr,
            res_sp_indices=res_sp.indices,
            res_sp_data=res_sp.data,
            buf_embs=buf_embs,
            buf_scalars=buf_scalars,
            buf_targets=buf_targets,
            buf_arms=buf_arms,
            buf_props=buf_props,
            buf_logits=np.array([r.prelabel_logit for r in self._buffer]),
            buf_apex=buf_apex,
            buf_sp_indptr=buf_sp.indptr,
            buf_sp_indices=buf_sp.indices,
            buf_sp_data=buf_sp.data.astype(np.float32),
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_replace_bytes(path, buffer.getvalue())

    @classmethod
    def load(
        cls,
        path: Path,
        dimension: int,
        parameters: ModelParameters,
        arms: tuple[str, ...],
        *,
        reference: ReferenceSample | None = None,
        reference_vocabulary: KeywordMatcherSnapshot | None = None,
        seed: int = 1,
    ) -> PageModel:
        model = cls(dimension, parameters, arms, reference=reference, reference_vocabulary=reference_vocabulary, seed=seed)
        if not path.exists():
            return model
        with np.load(path) as saved:
            if (
                int(saved["version"]) != CHECKPOINT_VERSION
                or int(saved["dimension"]) != model.dimension
                or saved["mean"].shape != model.mean.shape
                or saved["census"].shape[1:] != model.census.blocks.shape[1:]
            ):
                raise ValueError(f"page model checkpoint {path} does not match this encoder and policy")
            saved_mode = saved["reference_mode"].tobytes().decode("ascii")
            if saved_mode != model._reference_mode:
                raise ValueError(f"page model checkpoint {path} reference mode {saved_mode!r} != {model._reference_mode!r}")
            if model._reference_mode == "bootstrap" and not np.array_equal(saved["center"], model.center):
                raise ValueError(f"page model checkpoint {path} does not match this bootstrap reference sample")

            model.mean = saved["mean"].copy()
            model.variance = saved["variance"].copy()
            model.labels = int(saved["labels"])
            model.center = saved["center"].copy()
            model.scale = saved["scale"].copy()
            model.census.blocks = saved["census"].copy()
            model._calib_scale = float(saved["calib_scale"]) if "calib_scale" in saved else 1.0
            model._calib_shift = float(saved["calib_shift"])
            model._last_delta_w = float(saved["last_delta_w"])

            if int(saved["has_sparse"]):
                model._sp_w = saved["sp_w"].copy()
                model._sp_b = float(saved["sp_b"])
                model._sp_ref_mean = float(saved["sp_ref_mean"])
                model._sp_ref_scale = float(saved["sp_ref_scale"])
                model._sp_blend = float(saved["sp_blend"])

            lgb_raw = saved["lgb_model"].tobytes()
            if lgb_raw:
                import lightgbm as lgb
                model._lgb_booster = lgb.Booster(model_str=lgb_raw.decode("utf-8"))

            if model._reference_mode == "online_reservoir":
                res_embs = saved["res_embs"]
                model._res_seen = int(saved["res_seen"])
                model._rng.setstate((3, tuple(map(int, saved["res_rng"])), None))
                model._reference_size = int(saved["res_active_count"])
                model._res_embs = [row.astype(np.float32) for row in res_embs]
                model._res_scalars = list(saved["res_scalars"])
                model._res_sparse = _csr_arrays_to_dicts(
                    saved["res_sp_indptr"], saved["res_sp_indices"], saved["res_sp_data"],
                )
                if len(saved["res_logits"]):
                    model._reference_logits = saved["res_logits"]

            buf_embs = saved["buf_embs"]
            buf_scalars = saved["buf_scalars"]
            buf_targets = saved["buf_targets"]
            buf_arms = saved["buf_arms"]
            buf_props = saved["buf_props"]
            buf_logits = saved["buf_logits"]
            buf_apex = saved["buf_apex"]
            buf_sparse = _csr_arrays_to_dicts(
                saved["buf_sp_indptr"], saved["buf_sp_indices"], saved["buf_sp_data"],
            )
            model._buffer = [
                _LabeledRow(
                    emb=buf_embs[i].copy(),
                    scalars=buf_scalars[i].copy(),
                    sparse=buf_sparse[i],
                    target=float(buf_targets[i]),
                    arm_idx=int(buf_arms[i]),
                    propensity=float(buf_props[i]),
                    prelabel_logit=float(buf_logits[i]),
                    apex_key=None if int(buf_apex[i]) < 0 else int(buf_apex[i]),
                )
                for i in range(len(buf_targets))
            ]
        return model

    def status(self) -> dict[str, object]:
        return {
            "labels": self.labels,
            "reference_pages": self._reference_size,
            "reference_mode": self._reference_mode,
            "intercept": float(self.mean[0]),
            "keyword_weight": float(self.mean[1 + self.dimension]),
            "calib_scale": round(self._calib_scale, 4),
            "calib_shift": round(self._calib_shift, 4),
            "delta_w": round(self._last_delta_w, 4),
            "sparse_active": self._sp_w is not None,
            "meta_model": "lgbm" if self._lgb_booster is not None else "linear",
            "census": self.census.status(),
        }


def _host_weights(apex_keys: list[int | None]) -> np.ndarray:
    counts = Counter(k for k in apex_keys if k is not None)
    sw = np.array([1.0 if k is None else 1.0 / math.sqrt(counts[k]) for k in apex_keys], dtype=np.float64)
    mean = float(sw.mean()) if len(sw) else 1.0
    return sw / mean if mean > 0 else sw


def _host_folds(apex_keys: list[int | None], k: int = 3) -> np.ndarray:
    """Assign observations to k balanced host-grouped folds."""
    groups: dict[int, list[int]] = {}
    synthetic = -1
    for i, key in enumerate(apex_keys):
        gid = synthetic if key is None else int(key)
        if key is None:
            synthetic -= 1
        groups.setdefault(gid, []).append(i)
    folds = np.zeros(len(apex_keys), dtype=np.int32)
    sizes = [0] * k
    for gid, idxs in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        target = min(range(k), key=lambda f: sizes[f])
        for i in idxs:
            folds[i] = target
        sizes[target] += len(idxs)
    return folds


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
        p = _sigmoid_array(z)
        diff = w - prior_mean
        loss = float(np.sum(sw * (np.logaddexp(0.0, z) - y * z)) + 0.5 * np.sum(prior_prec * diff * diff))
        grad = X.T @ (sw * (p - y)) + prior_prec * diff
        return loss, grad

    res = minimize(obj_grad, w_init, jac=True, method="L-BFGS-B", options={"maxiter": 80, "ftol": 1e-9})
    w_map = np.asarray(res.x, dtype=np.float64)
    z = np.clip(X @ w_map, -30.0, 30.0)
    p = _sigmoid_array(z)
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
        p = _sigmoid_array(z)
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


def _dicts_to_csr(vecs: list[dict[int, float]], dim: int) -> sp.csr_matrix:
    indptr = [0]
    indices: list[int] = []
    data: list[float] = []
    for vec in vecs:
        if vec:
            indices.extend(vec.keys())
            data.extend(vec.values())
        indptr.append(len(indices))
    return sp.csr_matrix(
        (np.asarray(data, dtype=np.float64), np.asarray(indices, dtype=np.int32), np.asarray(indptr, dtype=np.int32)),
        shape=(len(vecs), dim),
    )


def _csr_arrays_to_dicts(indptr: np.ndarray, indices: np.ndarray, data: np.ndarray) -> list[dict[int, float]]:
    rows: list[dict[int, float]] = []
    for i in range(len(indptr) - 1):
        s, e = int(indptr[i]), int(indptr[i + 1])
        rows.append({int(indices[j]): float(data[j]) for j in range(s, e)})
    return rows


def _sigmoid(value: float) -> float:
    return 1.0 / (1.0 + math.exp(-value)) if value >= 0 else math.exp(value) / (1.0 + math.exp(value))


def _sigmoid_array(values: np.ndarray) -> np.ndarray:
    out = np.empty_like(values, dtype=np.float64)
    pos = values >= 0
    out[pos] = 1.0 / (1.0 + np.exp(-values[pos]))
    exp_v = np.exp(values[~pos])
    out[~pos] = exp_v / (1.0 + exp_v)
    return out


__all__ = [
    "CHECKPOINT_VERSION",
    "ENCODER_TEXT_CHARS",
    "LabelCensus",
    "ModelParameters",
    "PageEncoder",
    "PageModel",
    "PageScore",
    "SPARSE_DIM",
    "fast_sparse_hash",
]
