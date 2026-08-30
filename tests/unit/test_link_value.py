from __future__ import annotations

import math

import pytest

from aichiver.feedback_limits import (
    MAX_AGGREGATE_TOP_K,
    MAX_FROZEN_CHILD_VALUES,
)
from aichiver.link_value import (
    aggregate_one_hop,
    correct_one_hop_values,
    exact_expansion_weight,
    top_dominance,
    url_value,
    weak_expansion_weight,
)


PARAMETERS = {"top_k": 8, "power": 4.0, "saturation": 1.6}


def test_empty_one_hop_aggregate_is_zero() -> None:
    assert aggregate_one_hop((), **PARAMETERS) == 0.0


def test_high_values_dominate_and_one_to_three_high_values_saturate_quickly() -> None:
    one = aggregate_one_hop((1.0,), **PARAMETERS)
    two = aggregate_one_hop((1.0, 1.0), **PARAMETERS)
    three = aggregate_one_hop((1.0, 1.0, 1.0), **PARAMETERS)

    assert 0.79 < one < 0.81
    assert 0.95 < two < 0.97
    assert 0.99 < three < 1.0
    assert top_dominance(
        (0.9, *(0.1 for _index in range(20))),
        0,
        top_k=8,
        power=4.0,
    ) > 0.99


def test_many_low_values_cannot_fill_the_score_by_quantity() -> None:
    result = aggregate_one_hop((0.1 for _index in range(1_000)), **PARAMETERS)
    assert result < 0.01


def test_aggregate_is_order_independent_finite_and_bounded() -> None:
    values = (0.7, 0.7, 0.2, 0.4)
    forward = aggregate_one_hop(values, **PARAMETERS)
    backward = aggregate_one_hop(reversed(values), **PARAMETERS)

    assert forward == backward
    assert math.isfinite(forward)
    assert 0.0 <= forward <= 1.0


def test_value_inputs_are_safely_clamped_to_the_unit_interval() -> None:
    assert aggregate_one_hop((-5,), **PARAMETERS) == 0.0
    assert aggregate_one_hop((5,), **PARAMETERS) == aggregate_one_hop(
        (1.0,),
        **PARAMETERS,
    )
    assert url_value(-5, 0.5) == 0.5
    assert url_value(0.5, 5) == 1.0
    assert url_value(0.2, 0.3) == pytest.approx(0.44)


def test_correction_replaces_exactly_one_frozen_prediction() -> None:
    frozen = (0.9, 0.2)
    corrected_low = correct_one_hop_values(frozen, 0, 0.1)
    corrected_high = correct_one_hop_values(frozen, 0, 1.0)

    assert frozen == (0.9, 0.2)
    assert corrected_low == (0.1, 0.2)
    assert corrected_high == (1.0, 0.2)
    assert aggregate_one_hop(corrected_low, **PARAMETERS) < aggregate_one_hop(
        frozen,
        **PARAMETERS,
    )
    assert aggregate_one_hop(corrected_high, **PARAMETERS) > aggregate_one_hop(
        frozen,
        **PARAMETERS,
    )


def test_selected_prediction_dominance_uses_the_frozen_top_k_mass() -> None:
    values = (0.2, 0.9, 0.7)
    assert top_dominance(values, 0, top_k=3, power=4.0) == pytest.approx(
        0.2**4 / (0.9**4 + 0.7**4 + 0.2**4)
    )
    assert top_dominance((0.0, 0.0), 0, top_k=2, power=4.0) == 0.0


def test_weak_expansion_weight_combines_both_trusts_dominance_and_scale() -> None:
    assert weak_expansion_weight(0.8, 0.75, 0.5, 0.2) == pytest.approx(0.06)
    assert weak_expansion_weight(1.0, 1.0, 0.0, 0.2) == 0.0


def test_exact_expansion_weight_uses_only_conservative_label_trust() -> None:
    assert exact_expansion_weight(0.8) == 0.8
    assert exact_expansion_weight(0.8, 0.5, 0.9) == 0.5
    with pytest.raises(ValueError, match="requires label trust"):
        exact_expansion_weight()
    with pytest.raises(ValueError, match="0..1"):
        exact_expansion_weight(1.1)


@pytest.mark.parametrize(
    ("overrides", "message"),
    (
        ({"top_k": 0}, "top_k"),
        ({"top_k": MAX_AGGREGATE_TOP_K + 1}, "top_k"),
        ({"power": 1.0}, "power"),
        ({"power": float("nan")}, "finite"),
        ({"saturation": 0.0}, "saturation"),
    ),
)
def test_invalid_aggregate_contract_is_rejected(
    overrides: dict[str, object],
    message: str,
) -> None:
    parameters: dict[str, object] = dict(PARAMETERS)
    parameters.update(overrides)
    with pytest.raises((TypeError, ValueError), match=message):
        aggregate_one_hop((), **parameters)  # type: ignore[arg-type]


def test_invalid_correction_contract_is_rejected() -> None:
    with pytest.raises(TypeError, match="immutable tuple"):
        correct_one_hop_values([0.5], 0, 0.4)  # type: ignore[arg-type]
    with pytest.raises(IndexError, match="selected_index"):
        correct_one_hop_values((0.5,), 1, 0.4)
    with pytest.raises(ValueError, match="bounded"):
        correct_one_hop_values(
            (0.5,) * (MAX_FROZEN_CHILD_VALUES + 1),
            0,
            0.4,
        )


@pytest.mark.parametrize("value", (float("nan"), float("inf"), float("-inf")))
def test_non_finite_weak_weight_inputs_are_rejected(value: float) -> None:
    with pytest.raises(ValueError, match="finite"):
        weak_expansion_weight(1.0, value, 1.0, 0.2)
