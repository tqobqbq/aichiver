from __future__ import annotations

import pytest

from aichiver.fixed_point import (
    clamp_fixed_point,
    clamp_unit_interval,
    normalize_one_hop_score,
    normalize_url_score,
    normalize_url_uncertainty,
    require_exact_int,
    require_finite_number,
    require_unit_interval,
    unit_to_url_score,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    ((-32_768, 0.0), (-1, 0.0), (0, 0.0), (50, 0.5), (100, 1.0), (32_767, 1.0)),
)
def test_persisted_scores_are_clamped_only_at_formula_boundaries(
    value: int,
    expected: float,
) -> None:
    assert normalize_url_score(value) == expected
    assert normalize_url_uncertainty(value) == expected


def test_unknown_one_hop_is_distinct_from_known_zero() -> None:
    assert normalize_one_hop_score(None) is None
    assert normalize_one_hop_score(0) == 0.0
    assert normalize_one_hop_score(-32_768) == 0.0
    assert normalize_one_hop_score(32_767) == 1.0


def test_fixed_point_rounds_once_and_clamps_to_inclusive_bounds() -> None:
    assert clamp_fixed_point(-10.0, minimum=0, maximum=100) == 0
    assert clamp_fixed_point(4.4, minimum=0, maximum=100) == 4
    assert clamp_fixed_point(4.6, minimum=0, maximum=100) == 5
    assert clamp_fixed_point(1_000.0, minimum=0, maximum=100) == 100


@pytest.mark.parametrize(
    ("value", "expected"),
    ((-1.0, 0), (0.0, 0), (0.5, 50), (1.0, 100), (2.0, 100)),
)
def test_unit_values_use_one_canonical_persisted_score_conversion(
    value: float,
    expected: int,
) -> None:
    assert unit_to_url_score(value) == expected


def test_unit_interval_clamps_finite_values_and_rejects_non_finite_values() -> None:
    assert clamp_unit_interval(-2) == 0.0
    assert clamp_unit_interval(0.25) == 0.25
    assert clamp_unit_interval(2) == 1.0
    for value in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError, match="finite"):
            clamp_unit_interval(value)


@pytest.mark.parametrize("value", (True, 1.5, "10"))
def test_score_normalization_requires_exact_integers(value: object) -> None:
    with pytest.raises(TypeError, match="integer"):
        normalize_url_score(value)  # type: ignore[arg-type]


def test_fixed_point_rejects_invalid_bounds_and_non_finite_values() -> None:
    with pytest.raises(ValueError, match="minimum"):
        clamp_fixed_point(1, minimum=2, maximum=1)
    with pytest.raises(ValueError, match="finite"):
        clamp_fixed_point(float("nan"), minimum=0, maximum=1)
    with pytest.raises(ValueError, match="finite"):
        clamp_fixed_point(10**400, minimum=0, maximum=1)


def test_numeric_contracts_reject_boolean_and_non_finite_inputs() -> None:
    assert require_exact_int(3, label="count") == 3
    assert require_finite_number(3, label="weight") == 3.0
    assert require_unit_interval(0.25, label="trust") == 0.25
    with pytest.raises(TypeError, match="count must be an integer"):
        require_exact_int(True, label="count")
    with pytest.raises(ValueError, match="weight must be finite"):
        require_finite_number(10**400, label="weight")
    with pytest.raises(ValueError, match=r"trust must be in 0\.\.1"):
        require_unit_interval(1.1, label="trust")
