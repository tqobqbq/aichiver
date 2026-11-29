from __future__ import annotations

import math

import numpy as np
import pytest

from aichiver.learning.page_model import CENSUS_BLOCK_LABELS, ModelParameters, PageModel
from aichiver.learning.reference import ReferenceSample
from aichiver.learning.topic.features import SCALAR_FEATURE_COUNT

PARAMETERS = ModelParameters(
    prior_intercept=-2.0,
    prior_keyword_weight=1.0,
    intercept_variance=4.0,
    weight_variance_total=4.0,
    reservoir_size=200,
    refit_every=25,
    lgbm_min_labels=60,
)
ARMS = ("warm", "value", "random", "audit", "manual")
DIM = 5


def _sample(rng: np.random.Generator, positive: bool, dimension: int = DIM) -> tuple[np.ndarray, np.ndarray, str]:
    emb = rng.normal(size=dimension)
    emb[0] += 2.2 if positive else -2.2
    emb /= max(np.linalg.norm(emb), 1e-8)
    scalars = np.zeros(SCALAR_FEATURE_COUNT, dtype=np.float64)
    if positive:
        scalars[0] = 2.5 * math.log1p(3.0)
        scalars[1] = 1.5 * math.log1p(2.0)
        scalars[4] = 0.25
        text = "リリアン女学園 山百合会 福沢祐巳 小笠原祥子 薔薇さまの物語"
    else:
        scalars[3] = math.log1p(1.0)
        text = "決算報告 半導体 株価 ニュース 通販 ショップ カート ログイン"
    return emb, scalars, text


def _reference(rng: np.random.Generator, pages: int = 200) -> ReferenceSample:
    embs = []
    texts = []
    for _ in range(pages):
        emb, _, txt = _sample(rng, False)
        embs.append(emb)
        texts.append(txt)
    return ReferenceSample(np.asarray(embs, dtype=np.float32), tuple(texts))


def test_unlabeled_model_scores_from_prior_and_decomposed_scalars() -> None:
    rng = np.random.default_rng(0)
    ref = _reference(rng)
    model = PageModel(DIM, PARAMETERS, ARMS, reference=ref)
    zeros = np.zeros(SCALAR_FEATURE_COUNT, dtype=np.float64)
    named_scalars = zeros.copy()
    named_scalars[0] = 2.5 * math.log1p(3.0)
    plain = model.score(model.center, zeros)
    named = model.score(model.center, named_scalars)
    assert plain.p == pytest.approx(1 / (1 + math.exp(2.0)))
    assert named.p == pytest.approx(1 / (1 + math.exp(2.0 - named_scalars[0])))
    assert (plain.percentile, named.percentile) == (0.0, 1.0)
    assert plain.fisher_info > 0.0


def test_online_reservoir_self_bootstraps_without_reference_file() -> None:
    rng = np.random.default_rng(1)
    model = PageModel(DIM, PARAMETERS, ARMS, reference=None)
    assert model.reference_mode == "online_reservoir"
    assert model.status()["reference_pages"] == 0

    for _ in range(64):
        emb, _, txt = _sample(rng, False)
        model.observe_unlabeled(emb)
    assert model.status()["reference_pages"] == 64

    for i in range(60):
        pos = i % 2 == 0
        emb, sc, txt = _sample(rng, pos)
        model.update(emb, sc, float(pos), "random", text=txt, propensity=0.5, apex_key=i % 20)

    pos_s = model.score(*_sample(rng, True))
    neg_s = model.score(*_sample(rng, False))
    assert pos_s.p > 0.75 > 0.25 > neg_s.p
    assert pos_s.percentile > 0.95 > neg_s.percentile
    assert model.status()["sparse_active"] is True


def test_dual_view_exact_map_lgbm_fusion_and_ipw_calibration(tmp_path) -> None:
    rng = np.random.default_rng(2)
    ref = _reference(rng, pages=200)
    model = PageModel(DIM, PARAMETERS, ARMS, reference=ref)
    # Train 100 labels with active oversampling (value arm heavy on positives) + unbiased random stream (~10% positive)
    for i in range(100):
        if i % 3 == 0:
            arm, prop = "random", 0.01
            pos = (i % 30 == 0)
        else:
            arm, prop = "value", 1.0
            pos = (i % 2 == 0)
        emb, sc, txt = _sample(rng, pos)
        model.update(emb, sc, float(pos), arm, text=txt, propensity=prop, apex_key=i % 25)

    status = model.status()
    assert status["sparse_active"] is True
    assert status["meta_model"] == "lgbm"
    assert math.isfinite(status["calib_shift"])
    assert np.all(np.linalg.eigvalsh(model.variance) > 0)

    pos_score = model.score(*_sample(rng, True))
    neg_score = model.score(*_sample(rng, False))
    assert pos_score.p > neg_score.p
    assert pos_score.percentile > 0.95 > neg_score.percentile

    # Checkpoint round-trip including LightGBM booster, sparse weights, calibration, and buffer
    path = tmp_path / "page-model.npz"
    probe = _sample(rng, True)
    model.save(path)
    restored = PageModel.load(path, DIM, PARAMETERS, ARMS, reference=ref)
    assert restored.score(*probe) == model.score(*probe)
    assert restored.status() == model.status()
    with pytest.raises(ValueError, match="does not match"):
        PageModel.load(path, DIM, PARAMETERS, ARMS, reference=ReferenceSample(ref.embeddings[:-1], ref.texts[:-1]))
    with pytest.raises(ValueError, match="does not match"):
        PageModel.load(path, DIM, PARAMETERS, ARMS[:-1], reference=ref)


def test_online_reservoir_checkpoint_round_trip(tmp_path) -> None:
    rng = np.random.default_rng(8)
    path = tmp_path / "reservoir-model.npz"
    model = PageModel(DIM, PARAMETERS, ARMS, reference=None)
    for _ in range(32):
        emb, _, _ = _sample(rng, False)
        model.observe_unlabeled(emb)
    for i in range(30):
        pos = i % 3 == 0
        emb, sc, txt = _sample(rng, pos)
        model.update(emb, sc, float(pos), "manual", text=txt, apex_key=i % 10)
    probe = _sample(rng, True)
    model.save(path)
    restored = PageModel.load(path, DIM, PARAMETERS, ARMS, reference=None)
    assert restored.score(*probe) == model.score(*probe)
    assert restored.status() == model.status()


def test_census_holds_estimate_before_each_label_by_block_and_arm() -> None:
    rng = np.random.default_rng(4)
    model = PageModel(DIM, PARAMETERS, ARMS, reference=_reference(rng))
    sample = _sample(rng, True)
    before = model.score(*sample).p
    model.update(*sample[:2], 1.0, "value", text=sample[2])
    for index in range(CENSUS_BLOCK_LABELS):
        pos = index % 4 == 0
        emb, sc, txt = _sample(rng, pos)
        model.update(emb, sc, float(pos), "random" if index % 2 else "audit", text=txt, propensity=0.05)
    first, second = model.status()["census"]

    assert (first["first_label"], first["labels"]) == (1, CENSUS_BLOCK_LABELS)
    assert (second["first_label"], second["labels"]) == (CENSUS_BLOCK_LABELS + 1, 1)
    assert first["arms"]["value"] == {"labels": 1, "positives": 1, "expected_positives": round(before, 3)}
    assert first["unbiased_labels"] == 99 and first["unbiased_log_loss"] > 0
    positives = sum(arm["positives"] for arm in first["arms"].values())
    assert first["missed_positives"] + first["verify_labels"] - first["false_alarms"] == positives
    assert second["unbiased_labels"] == 1 and second["verify_precision"] in {None, 0.0, 1.0}


def test_missing_checkpoint_starts_from_the_prior(tmp_path) -> None:
    model = PageModel.load(tmp_path / "absent.npz", DIM, PARAMETERS, ARMS, reference=None)
    assert (model.mean[0], model.mean[1 + DIM], model.labels) == (-2.0, 1.0, 0)


def test_reservoir_ranks_keyword_evidence_against_observed_keywords(tmp_path) -> None:
    model = PageModel(DIM, PARAMETERS, ARMS)
    emb = np.zeros(DIM)
    scalars = np.zeros(SCALAR_FEATURE_COUNT)
    for i in range(16):
        scalars[0] = i
        model.observe_unlabeled(emb, {}, scalars=scalars.copy())
    scalars[0] = 8
    assert model.score(emb, scalars).percentile == pytest.approx(8 / 17)
    model.save(tmp_path / "rank.npz")
    restored = PageModel.load(tmp_path / "rank.npz", DIM, PARAMETERS, ARMS)
    assert restored.score(emb, scalars) == model.score(emb, scalars)


def test_calibration_uses_only_random_prelabel_logits() -> None:
    model = PageModel(DIM, PARAMETERS, ARMS)
    # Keep the raw forecast fixed while independently sampled outcomes contradict it.
    for _ in range(15):
        model.mean[:] = 0.0
        model.update(np.zeros(DIM), np.zeros(SCALAR_FEATURE_COUNT), 1, "random")
    for _ in range(10):
        model.update(np.zeros(DIM), np.zeros(SCALAR_FEATURE_COUNT), 0, "audit")
    assert model.status()["calib_shift"] > 1.0
    assert model.status()["census"][0]["unbiased_labels"] == 15


def test_meta_requires_independent_training_hosts() -> None:
    rng = np.random.default_rng(11)
    model = PageModel(DIM, PARAMETERS, ARMS)
    for i in range(75):
        emb, scalars, txt = _sample(rng, i % 2 == 0)
        model.update(emb, scalars, float(i % 2 == 0), "value", text=txt, apex_key=1)
    assert model.status()["sparse_active"]
    assert model.status()["meta_model"] == "linear"


def test_fast_sparse_hash_samples_four_windows_and_disagreement_is_prior_aligned() -> None:
    from aichiver.learning.page_model import fast_sparse_hash

    tail_token = "リリアン女学園山百合会"
    long_text = ("导航菜单模板" * 1000) + tail_token
    vec = fast_sparse_hash(long_text)
    vec_without = fast_sparse_hash("导航菜单模板" * 1000)
    assert vec != vec_without

    rng = np.random.default_rng(19)
    ref = _reference(rng, pages=200)
    params = ModelParameters(
        prior_intercept=-6.5, prior_keyword_weight=1.0,
        intercept_variance=4.0, weight_variance_total=4.0,
        reservoir_size=200, refit_every=25, lgbm_min_labels=200,
    )
    model = PageModel(DIM, params, ARMS, reference=ref)
    for i in range(50):
        pos = i < 10
        emb, sc, txt = _sample(rng, pos)
        model.update(emb, sc, float(pos), "warm", text=txt, apex_key=i % 20)
    assert model.status()["sparse_active"] is True
    # An ordinary irrelevant page must have tiny prior-aligned disagreement (not ~0.20 base-rate bias)
    neg_score = model.score(*_sample(rng, False))
    assert neg_score.disagreement < 0.05


def test_two_parameter_calibration_shrinks_overconfident_audit_tail() -> None:
    rng = np.random.default_rng(23)
    ref = _reference(rng, pages=200)
    model = PageModel(DIM, PARAMETERS, ARMS, reference=ref)
    # 20 random negatives + 10 audit rows with mixed outcomes on high logits -> calib_scale < 1.0
    for i in range(20):
        emb, sc, txt = _sample(rng, False)
        model.update(emb, sc, 0.0, "random", text=txt, propensity=0.05, apex_key=i)
    for i in range(10):
        emb, sc, txt = _sample(rng, True)
        model.update(emb, sc, float(i < 4), "audit", text=txt, propensity=0.8, apex_key=100 + i)
    model._exact_refit()
    status = model.status()
    assert 0.40 <= status["calib_scale"] < 1.0
