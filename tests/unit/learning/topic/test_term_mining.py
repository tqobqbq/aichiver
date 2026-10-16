from __future__ import annotations

import json
import math
from dataclasses import asdict

import pytest

from aichiver.learning.topic.term_mining import (
    INSUFFICIENT_BACKGROUND_EXPOSURE,
    INSUFFICIENT_POSITIVE_EXPOSURE,
    INSUFFICIENT_POSITIVE_WEIGHT,
    LOW_RATE_LIFT,
    LOW_SUPPORT,
    QUALIFIED,
    TermEvidence,
    TermMiningParameters,
    decay_factor,
    exposure_increment,
    score_term,
    term_lifetime_units,
)


def _evidence(term: str = "マリア様がみてる", **values: float) -> TermEvidence:
    return TermEvidence(
        term=term,
        **{
            "positive_weight": 12.0,
            "background_weight": 1.0,
            "positive_exposure": 1024.0,
            "background_exposure": 1024.0,
            **values,
        },
    )


@pytest.mark.parametrize("half_life", [1.0, 17.0, 100_000.0])
def test_decay_halves_at_the_half_life(half_life: float) -> None:
    assert decay_factor(0, half_life) == 1.0
    assert decay_factor(int(half_life), half_life) == pytest.approx(0.5)
    assert decay_factor(int(half_life * 2), half_life) == pytest.approx(0.25)


def test_exposure_uses_the_end_of_the_block() -> None:
    assert exposure_increment(3, 1.0) == 1.75


@pytest.mark.parametrize("half_life", [1.0, 7.0, 100_000.0])
def test_batch_exposure_matches_an_independent_per_unit_update(half_life: float) -> None:
    single_step = 2 ** (-1 / half_life)
    exposure = 0.0
    for _ in range(31):
        exposure = exposure * single_step + 1

    assert exposure_increment(31, half_life) == pytest.approx(exposure)


@pytest.mark.parametrize("left,right", [(0, 9), (5, 7), (4096, 3), (4096, 4096)])
@pytest.mark.parametrize("half_life", [1.0, 128.0, 1e308])
def test_exposure_is_independent_of_batch_partition(
    left: int, right: int, half_life: float,
) -> None:
    combined = (
        exposure_increment(left, half_life) * decay_factor(right, half_life)
        + exposure_increment(right, half_life)
    )

    assert combined == pytest.approx(
        exposure_increment(left + right, half_life), rel=1e-12,
    )


def test_extreme_half_lives_do_not_break_empty_or_single_unit_inputs() -> None:
    for half_life in (5e-324, 1e308):
        assert exposure_increment(0, half_life) == 0.0
        assert exposure_increment(1, half_life) == 1.0
        assert decay_factor(0, half_life) == 1.0
    assert decay_factor(1, 5e-324) == 0.0
    assert exposure_increment(4096, 5e-324) == 1.0
    assert decay_factor(1, 1e308) == 1.0
    assert exposure_increment(4096, 1e308) == pytest.approx(4096)


@pytest.mark.parametrize("distance", [17, 22, 25, 37, 56])
def test_lifetime_does_not_prune_a_rounded_exact_threshold_early(distance: int) -> None:
    parameters = TermMiningParameters(half_life_units=100_000, prune_weight=0.5)
    support = decay_factor(distance, parameters.half_life_units)
    expected = 100_000 - distance

    assert support * decay_factor(expected, parameters.half_life_units) == 0.5
    assert term_lifetime_units(support, parameters, 2 ** 63 - 1) == expected
    assert support * decay_factor(expected + 1, parameters.half_life_units) < 0.5


@pytest.mark.parametrize("max_units", [0, 1, 257])
@pytest.mark.parametrize(
    "half_life,prune_weight,support",
    [
        (1.0, 0.5, 0.0),
        (1.0, 0.5, math.nextafter(0.5, 0.0)),
        (1.0, 0.5, 0.5),
        (0.3, 0.5, 8.0),
        (7.0, 0.5, 2.0),
        (1.0, 5e-324, 5e-323),
    ],
)
def test_lifetime_matches_exhaustive_retention_within_the_clock_limit(
    half_life: float, prune_weight: float, support: float, max_units: int,
) -> None:
    parameters = TermMiningParameters(
        half_life_units=half_life, prune_weight=prune_weight,
    )
    expected = max(
        (
            units for units in range(max_units + 1)
            if support * decay_factor(units, half_life) >= prune_weight
        ),
        default=-1,
    )

    assert term_lifetime_units(support, parameters, max_units) == expected


@pytest.mark.parametrize("support", [1.0, 1e308])
def test_lifetime_handles_subnormal_pruning_and_actual_decay_underflow(
    support: float,
) -> None:
    parameters = TermMiningParameters(half_life_units=1, prune_weight=5e-324)

    assert term_lifetime_units(support, parameters, 2 ** 63 - 1) == 1074


def test_lifetime_caps_a_half_life_whose_logarithmic_estimate_would_overflow() -> None:
    parameters = TermMiningParameters(half_life_units=1e308)
    limit = 2 ** 63 - 1

    assert term_lifetime_units(2.0, parameters, limit) == limit


def test_lifetime_allows_instant_decay_with_a_subnormal_half_life() -> None:
    parameters = TermMiningParameters(half_life_units=5e-324)

    assert term_lifetime_units(1.0, parameters, 2 ** 63 - 1) == 0


@pytest.mark.parametrize("half_life,support", [(1e18, 0.5), (2 ** 60, 1.0)])
def test_lifetime_finds_the_end_of_floating_point_plateaus(
    half_life: float, support: float,
) -> None:
    parameters = TermMiningParameters(half_life_units=half_life)
    lifetime = term_lifetime_units(support, parameters, 2 ** 63 - 1)

    assert lifetime > 0
    assert support * decay_factor(lifetime, half_life) >= parameters.prune_weight
    assert support * decay_factor(lifetime + 1, half_life) < parameters.prune_weight


def test_score_preserves_raw_values_and_reports_descriptive_smoothed_rates() -> None:
    evidence = _evidence()
    result = score_term(evidence, TermMiningParameters())

    assert result.term == evidence.term
    for name in ("positive_weight", "background_weight",
                 "positive_exposure", "background_exposure"):
        assert getattr(result, name) == getattr(evidence, name)
    assert result.positive_rate == pytest.approx(12.5 / 1025)
    assert result.background_rate == pytest.approx(1.5 / 1025)
    assert result.rate_lift == pytest.approx(12.5 / 1.5)
    assert result.score == pytest.approx(math.log2(12.5 / 1.5))
    assert result.qualified is True
    assert result.reason == QUALIFIED
    assert set(asdict(result)) == {
        "term", "positive_weight", "background_weight",
        "positive_exposure", "background_exposure",
        "positive_rate", "background_rate", "rate_lift", "score",
        "qualified", "reason",
    }


@pytest.mark.parametrize(
    "field,reason",
    [
        ("positive_exposure", INSUFFICIENT_POSITIVE_EXPOSURE),
        ("background_exposure", INSUFFICIENT_BACKGROUND_EXPOSURE),
    ],
)
@pytest.mark.parametrize("exposure", [0.0, 255.0, 256.0 - 1e-9])
def test_cold_start_leaves_comparison_rates_absent(
    field: str, reason: str, exposure: float,
) -> None:
    result = score_term(_evidence(**{field: exposure}), TermMiningParameters())

    assert result.qualified is False
    assert result.reason == reason
    assert result.positive_rate is None
    assert result.background_rate is None
    assert result.rate_lift is None
    assert result.score is None
    json.dumps(asdict(result), allow_nan=False)


def test_no_evidence_cannot_create_a_topic_association() -> None:
    result = score_term(TermEvidence("空", 0, 0, 0, 0), TermMiningParameters())

    assert result.qualified is False
    assert result.reason == LOW_SUPPORT
    assert result.score is None


def test_observed_zero_background_is_smoothed_after_sufficient_exposure() -> None:
    result = score_term(_evidence(background_weight=0), TermMiningParameters())

    assert result.qualified is True
    assert result.background_rate == pytest.approx(0.5 / 1025)
    assert result.rate_lift == pytest.approx(25)
    assert math.isfinite(result.score)


def test_rate_lift_accounts_for_different_corpus_exposure() -> None:
    evidence = _evidence(
        positive_weight=9.5,
        background_weight=0.5,
        positive_exposure=9999,
        background_exposure=999,
    )
    result = score_term(evidence, TermMiningParameters())

    assert result.rate_lift == 1
    assert result.score == 0
    assert result.qualified is False
    assert result.reason == LOW_RATE_LIFT


def test_swapping_corpora_reverses_the_log_association() -> None:
    evidence = _evidence(background_weight=4, background_exposure=2048)
    opposite = TermEvidence(
        evidence.term, evidence.background_weight, evidence.positive_weight,
        evidence.background_exposure, evidence.positive_exposure,
    )
    forward = score_term(evidence, TermMiningParameters())
    reverse = score_term(opposite, TermMiningParameters())

    assert forward.score == -reverse.score
    assert forward.rate_lift == pytest.approx(1 / reverse.rate_lift)
    assert forward.qualified is True
    assert reverse.reason == LOW_RATE_LIFT


def test_equal_and_below_threshold_support_are_not_rounded_together() -> None:
    params = TermMiningParameters()
    below = score_term(_evidence(positive_weight=3 - 1e-9), params)
    equal = score_term(_evidence(positive_weight=3, background_weight=0), params)

    assert below.reason == INSUFFICIENT_POSITIVE_WEIGHT
    assert equal.qualified is True


def test_exact_exposure_and_lift_thresholds_are_inclusive() -> None:
    params = TermMiningParameters()
    exposure = score_term(
        _evidence(positive_exposure=256, background_exposure=256), params,
    )
    lift = score_term(
        _evidence(
            positive_weight=4, background_weight=1,
            positive_exposure=511, background_exposure=511,
        ),
        params,
    )

    assert exposure.qualified is True
    assert lift.rate_lift == 3
    assert lift.qualified is True


@pytest.mark.parametrize(
    "positive,background,positive_exposure,background_exposure",
    [(4, 1, 415, 415), (8.5, 1.5, 623, 415)],
)
def test_exact_lift_threshold_survives_non_binary_exposure_denominators(
    positive: float, background: float,
    positive_exposure: float, background_exposure: float,
) -> None:
    result = score_term(
        _evidence(
            positive_weight=positive,
            background_weight=background,
            positive_exposure=positive_exposure,
            background_exposure=background_exposure,
        ),
        TermMiningParameters(),
    )

    assert result.rate_lift == 3
    assert result.qualified is True


@pytest.mark.parametrize(
    "positive,qualified",
    [(4.0, True), (math.nextafter(4.0, 0.0), False),
     (math.nextafter(4.0, math.inf), True)],
)
def test_one_ulp_boundary_is_compared_without_relaxing_the_lift_threshold(
    positive: float, qualified: bool,
) -> None:
    exposure = 415.0 + 2 ** -43
    result = score_term(
        _evidence(
            positive_weight=positive, background_weight=1,
            positive_exposure=exposure, background_exposure=exposure,
        ),
        TermMiningParameters(),
    )

    assert result.qualified is qualified
    assert result.reason == (QUALIFIED if qualified else LOW_RATE_LIFT)


def test_thresholds_measure_decayed_mass_instead_of_raw_event_counts() -> None:
    params = TermMiningParameters()
    three = exposure_increment(3, params.half_life_units)
    four = exposure_increment(4, params.half_life_units)
    first_exposure = exposure_increment(256, params.half_life_units)
    next_exposure = exposure_increment(257, params.half_life_units)

    assert three < params.min_positive_weight < four
    assert first_exposure < params.min_exposure_units < next_exposure
    assert score_term(
        _evidence(positive_weight=three), params,
    ).reason == INSUFFICIENT_POSITIVE_WEIGHT
    assert score_term(
        _evidence(positive_weight=four, background_weight=0), params,
    ).qualified is True


def test_aging_can_disqualify_a_previously_qualified_term() -> None:
    params = TermMiningParameters()
    evidence = _evidence(
        positive_weight=8, background_weight=0,
        positive_exposure=4096, background_exposure=4096,
    )
    factor = decay_factor(200_000, params.half_life_units)
    aged = TermEvidence(
        evidence.term,
        evidence.positive_weight * factor,
        evidence.background_weight * factor,
        evidence.positive_exposure * factor,
        evidence.background_exposure * factor,
    )

    assert score_term(evidence, params).qualified is True
    assert score_term(aged, params).reason == INSUFFICIENT_POSITIVE_WEIGHT


def test_extreme_finite_evidence_never_emits_infinity_or_nan() -> None:
    params = TermMiningParameters()
    evidence = _evidence(
        positive_weight=1e308, background_weight=0,
        positive_exposure=1e308, background_exposure=1e308,
    )
    result = score_term(evidence, params)

    assert result.qualified is True
    assert result.rate_lift is None
    assert math.isfinite(result.score)
    json.dumps(asdict(result), allow_nan=False)
