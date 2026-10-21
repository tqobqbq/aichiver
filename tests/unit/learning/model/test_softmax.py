from __future__ import annotations

import math

import pytest

from aichiver.learning.model.ftrl import SparseFtrlModel
from aichiver.learning.model.families import ModelFamilyName, create_model_family
from aichiver.learning.model.schemas import PAGE_EXTRACTOR_SCHEMA
from aichiver.learning.model.softmax import SparseSoftmaxFtrlModel
from tests.helpers.learning_features import link_features, page_features


def _softmax() -> SparseSoftmaxFtrlModel:
    return SparseSoftmaxFtrlModel(tuple(
        SparseFtrlModel(feature_schema=PAGE_EXTRACTOR_SCHEMA) for _ in range(3)
    ))


def test_softmax_uses_joint_cross_entropy_gradient_for_soft_target() -> None:
    model = _softmax()
    key, = page_features(1)
    probabilities = model.update((key,), (0.2, 0.7, 0.1), sample_weight=0.5)

    assert probabilities == pytest.approx((1 / 3, 1 / 3, 1 / 3))
    for coordinate, target in zip(model.coordinates, (0.2, 0.7, 0.1), strict=True):
        gradient = 0.5 * (1 / 3 - target)
        assert coordinate.z[key] == pytest.approx(gradient)
        assert coordinate.n[key] == pytest.approx(gradient * gradient)
    assert math.fsum(model.predict((key,))) == pytest.approx(1.0)


def test_direct_model_distinguishes_weak_relevance_from_uncertain_strong_relevance() -> None:
    family = create_model_family(ModelFamilyName.PAGE_DIRECT, member_count=1, alpha=0.5)
    for _ in range(160):
        family.update(page_features(1, 11), (0.0, 1.0, 0.0))
        family.update(page_features(2, 22), (0.4, 0.0, 0.6))

    weak = family.predict(page_features(1, 11))
    mixed = family.predict(page_features(2, 22))
    assert weak.class_probabilities[1] > 0.9
    assert weak.mean_expected_value > 0.95
    assert mixed.mean_expected_value == pytest.approx(0.4, abs=0.07)
    assert mixed.class_probabilities[0] > mixed.class_probabilities[1]


def test_soft_feedback_trains_link_model_without_independent_evidence_or_calibration() -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_DIRECT)
    features = link_features(1, 2)
    before = family.predict(features)
    for _ in range(80):
        served = family.predict(features)
        family.update(features, (0.0, 1.0, 0.0), sample_weight=0.2,
                      served_prediction=served, independent_label=False)

    after = family.predict(features)
    report = family.calibration.report()
    assert after.class_probabilities[1] > before.class_probabilities[1]
    assert after.mean_expected_value > before.mean_expected_value
    assert after.model_confidence == after.trust == after.evidence_count == 0
    assert report["total_updates"] == report["soft_updates"] == 80
    assert report["independent_updates"] == 0
    assert report["reward"]["count"] == report["direction"]["count"] == report["classes"]["count"] == 0
    assert report["reward_unpaired_updates"] == report["direction_unpaired_updates"] == 0

    family.update(features, (0.0, 1.0, 0.0), served_prediction=after)
    report = family.calibration.report()
    assert report["independent_updates"] == report["classes"]["count"] == 1
    assert report["classes"]["log_loss"] == pytest.approx(-math.log(after.class_probabilities[1]))
    assert report["reward"]["mae"] == pytest.approx(1 - after.mean_expected_value)


@pytest.mark.parametrize("target", [1.0, (1.0, 0.0), (0.2, 0.2, 0.2), (-0.1, 0.1, 1.0),
                                    (float("nan"), 0.0, 1.0), (True, 0.0, 0.0)])
def test_invalid_class_targets_do_not_mutate_models(target) -> None:
    family = create_model_family(ModelFamilyName.PAGE_DIRECT)
    with pytest.raises(ValueError):
        family.update(page_features(1), target)
    assert family.update_counter == family.ensemble.feature_count == 0
    assert family.calibration.report()["total_updates"] == 0


def test_one_hop_remains_scalar_and_keeps_soft_feedback_out_of_calibration() -> None:
    family = create_model_family(ModelFamilyName.HTML_LINK_ONE_HOP_EXPANSION)
    before = family.predict(link_features(1))
    for _ in range(30):
        family.update(link_features(1), 0.8, independent_label=False)
    after = family.predict(link_features(1))
    assert after.class_probabilities is None
    assert after.mean_expected_value > before.mean_expected_value
    assert after.trust == after.model_confidence == 0.0


def test_softmax_overflow_rejects_all_classes_before_mutation() -> None:
    model = _softmax()
    with pytest.raises(ValueError, match="too large"):
        model.update(page_features(1), (1.0, 0.0, 0.0), sample_weight=1e308)
    assert model.update_count == 0
    assert all(not coordinate.z and not coordinate.n for coordinate in model.coordinates)
