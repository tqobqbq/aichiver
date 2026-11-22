from __future__ import annotations

import math

import numpy as np
import pytest

from aichiver.learning.page_model import ModelParameters, PageModel, _predictive

PARAMETERS = ModelParameters(
    prior_intercept=-2.0, intercept_variance=4.0, weight_variance_total=4.0,
    standardize_pages=20, percentile_window=100,
)


def _raw(rng: np.random.Generator, positive: bool, dimension: int = 6) -> np.ndarray:
    raw = rng.normal(size=dimension)
    raw[0] += 2.0 if positive else -2.0
    raw[-1] = 3.0 * math.log1p(4.0 if positive else 0.0)
    return raw


def _frozen(rng: np.random.Generator) -> PageModel:
    model = PageModel(6, PARAMETERS)
    for index in range(PARAMETERS.standardize_pages):
        model.score(_raw(rng, index % 2 == 0), observe=True)
    return model


def test_predictive_without_uncertainty_is_the_sigmoid_and_has_no_information() -> None:
    p, information = _predictive(1.5, 0.0)
    assert p == pytest.approx(1 / (1 + math.exp(-1.5)))
    assert information == pytest.approx(0.0, abs=1e-12)
    wide_p, wide_information = _predictive(0.0, 9.0)
    assert wide_p == pytest.approx(0.5)
    assert wide_information > 0.1


def test_cold_model_serves_the_prior_without_a_percentile() -> None:
    model = PageModel(6, PARAMETERS)
    score = model.score(np.ones(6), observe=True)
    assert score.percentile is None
    assert score.epistemic == pytest.approx(2.0)
    assert model.pages == 1 and not model.ready


def test_labels_before_freeze_are_replayed_once_the_scale_is_frozen() -> None:
    rng = np.random.default_rng(1)
    model = PageModel(6, PARAMETERS)
    for positive in (True, False, True):
        model.update(_raw(rng, positive), float(positive))
    assert len(model.pending_targets) == 3 and model.mean[1:].tolist() == [0.0] * 6

    for index in range(PARAMETERS.standardize_pages):
        model.score(_raw(rng, index % 2 == 0), observe=True)

    assert model.ready and model.pending_targets == [] and model.labels == 3
    assert np.abs(model.mean[1:]).sum() > 0


def test_updates_learn_the_direction_and_shrink_epistemic_uncertainty() -> None:
    rng = np.random.default_rng(2)
    model = _frozen(rng)
    positive, negative = _raw(rng, True), _raw(rng, False)
    before = model.score(positive, observe=False)
    for index in range(200):
        label = index % 2 == 0
        model.update(_raw(rng, label), float(label))
    after_positive = model.score(positive, observe=False)
    after_negative = model.score(negative, observe=False)

    assert after_positive.p > 0.8 > 0.2 > after_negative.p
    assert after_positive.epistemic < before.epistemic
    assert after_positive.mutual_information < before.mutual_information + 1e-9
    assert np.all(np.linalg.eigvalsh(model.variance) > 0)


def test_percentile_ranks_against_observed_pages_only() -> None:
    model = _frozen(np.random.default_rng(3))
    for value in np.linspace(-3, 3, 50):
        model.score(np.array([value, 0, 0, 0, 0, 0.0]), observe=True)
    size = model.ring_size
    low = model.score(np.array([-10, 0, 0, 0, 0, 0.0]), observe=False)
    high = model.score(np.array([10, 0, 0, 0, 0, 0.0]), observe=False)
    assert model.ring_size == size
    assert low.percentile <= high.percentile


def test_checkpoint_round_trip_restores_predictions_and_pending_labels(tmp_path) -> None:
    rng = np.random.default_rng(4)
    path = tmp_path / "page-model.npz"
    cold = PageModel(6, PARAMETERS)
    cold.update(_raw(rng, True), 1.0)
    cold.save(path)
    restored_cold = PageModel.load(path, 6, PARAMETERS)
    assert len(restored_cold.pending_targets) == 1 and not restored_cold.ready

    model = _frozen(rng)
    for index in range(30):
        model.update(_raw(rng, index % 3 == 0), float(index % 3 == 0))
    probe = _raw(rng, True)
    model.save(path)
    restored = PageModel.load(path, 6, PARAMETERS)

    assert restored.score(probe, observe=False) == model.score(probe, observe=False)
    assert restored.status() == model.status()
    with pytest.raises(ValueError, match="does not match"):
        PageModel.load(path, 7, PARAMETERS)


def test_missing_checkpoint_starts_from_the_prior(tmp_path) -> None:
    model = PageModel.load(tmp_path / "absent.npz", 6, PARAMETERS)
    assert model.mean[0] == PARAMETERS.prior_intercept and model.labels == 0
