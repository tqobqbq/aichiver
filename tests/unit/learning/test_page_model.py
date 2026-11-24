from __future__ import annotations

import math

import numpy as np
import pytest

from aichiver.learning.page_model import CENSUS_BLOCK_LABELS, ModelParameters, PageModel

PARAMETERS = ModelParameters(
    prior_intercept=-2.0, prior_keyword_weight=1.0, intercept_variance=4.0, weight_variance_total=4.0,
)
ARMS = ("warm", "value", "random", "audit", "manual")


def _raw(rng: np.random.Generator, positive: bool, dimension: int = 5) -> np.ndarray:
    raw = rng.normal(size=dimension + 1)
    raw[0] += 2.0 if positive else -2.0
    raw[-1] = 3.0 * math.log1p(4.0 if positive else 0.0)
    return raw


def _reference(rng: np.random.Generator, pages: int = 400) -> np.ndarray:
    return np.array([_raw(rng, False)[:-1] for _ in range(pages)])


def _model(rng: np.random.Generator) -> PageModel:
    return PageModel(_reference(rng), PARAMETERS, ARMS)


def test_unlabeled_model_scores_from_the_prior_and_the_keyword_feature() -> None:
    model = _model(np.random.default_rng(0))
    plain = model.score(np.append(model.center, 0.0))
    named = model.score(np.append(model.center, 3.0 * math.log1p(3.0)))
    assert plain.p == pytest.approx(1 / (1 + math.exp(2.0)))
    assert named.p == pytest.approx(1 / (1 + math.exp(2.0 - 3.0 * math.log1p(3.0))))
    # Every reference page carries the prior logit; a keyword lifts a page above all of them.
    assert (plain.percentile, named.percentile) == (0.0, 1.0)


def test_labels_teach_the_direction_and_rank_against_the_reference_pages() -> None:
    rng = np.random.default_rng(2)
    model = _model(rng)
    for index in range(200):
        label = index % 2 == 0
        model.update(_raw(rng, label), float(label), "random")
    positive, negative = model.score(_raw(rng, True)), model.score(_raw(rng, False))

    assert positive.p > 0.8 > 0.2 > negative.p
    assert positive.percentile > 0.99 > negative.percentile
    assert np.all(np.linalg.eigvalsh(model.variance) > 0)


def test_percentile_ignores_the_keyword_feature_of_reference_pages() -> None:
    rng = np.random.default_rng(3)
    model = _model(rng)
    for index in range(100):
        model.update(_raw(rng, index % 2 == 0), float(index % 2 == 0), "warm")
    embedding = _raw(rng, False)[:-1]
    assert model.score(np.append(embedding, 5.0)).percentile >= model.score(np.append(embedding, 0.0)).percentile
    logits = model.mean[0] + (np.array([embedding]) - model.center) / model.scale @ model.mean[1:-1]
    assert model.score(np.append(embedding, 0.0)).p == pytest.approx(1 / (1 + math.exp(-logits[0])))


def test_census_holds_the_estimate_before_each_label_by_block_and_arm() -> None:
    rng = np.random.default_rng(4)
    model = _model(rng)
    raw = _raw(rng, True)
    before = model.score(raw).p
    model.update(raw, 1.0, "value")
    for index in range(CENSUS_BLOCK_LABELS):
        model.update(_raw(rng, index % 4 == 0), float(index % 4 == 0), "random" if index % 2 else "audit")
    first, second = model.status()["census"]

    assert (first["first_label"], first["labels"]) == (1, CENSUS_BLOCK_LABELS)
    assert (second["first_label"], second["labels"]) == (CENSUS_BLOCK_LABELS + 1, 1)
    assert first["arms"]["value"] == {"labels": 1, "positives": 1, "expected_positives": round(before, 3)}
    assert first["unbiased_labels"] == CENSUS_BLOCK_LABELS - 1 and first["unbiased_log_loss"] > 0
    positives = sum(arm["positives"] for arm in first["arms"].values())
    assert first["missed_positives"] + first["verify_labels"] - first["false_alarms"] == positives
    assert second["unbiased_labels"] == 1 and second["verify_precision"] in {None, 0.0, 1.0}


def test_checkpoint_round_trip_restores_predictions_and_census(tmp_path) -> None:
    rng = np.random.default_rng(5)
    path = tmp_path / "page-model.npz"
    reference = _reference(rng)
    model = PageModel(reference, PARAMETERS, ARMS)
    for index in range(30):
        model.update(_raw(rng, index % 3 == 0), float(index % 3 == 0), "manual")
    probe = _raw(rng, True)
    model.save(path)
    restored = PageModel.load(path, reference, PARAMETERS, ARMS)

    assert restored.score(probe) == model.score(probe)
    assert restored.status() == model.status()
    with pytest.raises(ValueError, match="does not match"):
        PageModel.load(path, reference[:-1], PARAMETERS, ARMS)
    with pytest.raises(ValueError, match="does not match"):
        PageModel.load(path, reference, PARAMETERS, ARMS[:-1])


def test_missing_checkpoint_starts_from_the_prior(tmp_path) -> None:
    model = PageModel.load(tmp_path / "absent.npz", _reference(np.random.default_rng(6)), PARAMETERS, ARMS)
    assert (model.mean[0], model.mean[-1], model.labels) == (-2.0, 1.0, 0)
