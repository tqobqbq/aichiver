from __future__ import annotations

import math

import pytest

from aichiver.learning.model.ftrl import HashedFtrlModel
from aichiver.learning.model.schemas import HTML_LINK_EXTRACTOR_SCHEMA


def _model(**state: object) -> HashedFtrlModel:
    return HashedFtrlModel(feature_schema=HTML_LINK_EXTRACTOR_SCHEMA, **state)


def _state(model: HashedFtrlModel) -> tuple[object, ...]:
    return (
        dict(model.z),
        dict(model.n),
        dict(model.feature_observations),
        model.update_count,
        model.correct_count,
        model.absolute_error_sum,
    )


def test_sample_weight_scales_the_ftrl_gradient_once() -> None:
    model = _model()

    prediction = model.update((7,), 1.0, sample_weight=2.0)

    assert prediction == pytest.approx(0.5)
    assert model.z == {7: pytest.approx(-1.0)}
    assert model.n == {7: pytest.approx(1.0)}
    assert model.feature_observations == {7: 1}
    assert model.update_count == 1
    assert model.absolute_error_sum == pytest.approx(0.5)
    assert model.predict_with_confidence((7,)).prequential_mae == pytest.approx(0.5)


def test_zero_sample_weight_is_a_complete_no_op() -> None:
    model = _model()
    model.update((3,), 0.0)
    before = _state(model)
    prediction_before = model.predict((3, 9))

    returned = model.update((3, 9), 1.0, sample_weight=0.0)

    assert returned == pytest.approx(prediction_before)
    assert _state(model) == before


@pytest.mark.parametrize("weight", (True, False, "1", None, object()))
def test_sample_weight_rejects_non_numeric_values_without_mutation(weight: object) -> None:
    model = _model()

    with pytest.raises(TypeError, match="sample_weight must be a number"):
        model.update((1,), 1.0, sample_weight=weight)  # type: ignore[arg-type]

    assert _state(model) == ({}, {}, {}, 0, 0, 0.0)


@pytest.mark.parametrize(
    "weight",
    (-1.0, float("nan"), float("inf"), float("-inf")),
)
def test_sample_weight_rejects_invalid_numeric_values_without_mutation(
    weight: float,
) -> None:
    model = _model()

    with pytest.raises(ValueError, match="sample_weight"):
        model.update((1,), 1.0, sample_weight=weight)

    assert _state(model) == ({}, {}, {}, 0, 0, 0.0)


def test_overflowing_weight_rejects_the_whole_update_before_telemetry_changes() -> None:
    model = _model()
    model.update((2,), 0.0)
    before = _state(model)

    with pytest.raises(ValueError, match="too large"):
        model.update((2, 4), 1.0, sample_weight=1e308)

    assert _state(model) == before


def test_new_accumulator_overflow_is_rejected_atomically() -> None:
    model = _model(n={7: 1.7e308})
    before = _state(model)

    with pytest.raises(ValueError, match="too large"):
        model.update((7,), 1.0, sample_weight=1e154)

    assert _state(model) == before
    assert math.isfinite(model.n[7])
