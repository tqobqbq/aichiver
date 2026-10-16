"""Decay and descriptive association for an open pool of original text terms.

Evidence contains occurrence weights and effective grapheme exposure from the
same pool-entry period. It carries no pages, document identities or run history.
The smoothed rates and their log ratio describe this evidence; they are neither
significance tests nor probabilities that a term belongs to the topic.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction


QUALIFIED = "qualified"
LOW_SUPPORT = "low_support"
INSUFFICIENT_POSITIVE_WEIGHT = "insufficient_positive_weight"
INSUFFICIENT_POSITIVE_EXPOSURE = "insufficient_positive_exposure"
INSUFFICIENT_BACKGROUND_EXPOSURE = "insufficient_background_exposure"
LOW_RATE_LIFT = "low_rate_lift"

_SMOOTHING_WEIGHT = 0.5
_SMOOTHING_EXPOSURE = 1.0
_LOG_TWO = math.log(2.0)


@dataclass(frozen=True, slots=True)
class TermMiningParameters:
    half_life_units: float = 100_000.0
    prune_weight: float = 0.5
    min_positive_weight: float = 3.0
    min_exposure_units: float = 256.0
    min_rate_lift: float = 3.0


@dataclass(frozen=True, slots=True)
class TermEvidence:
    term: str
    positive_weight: float
    background_weight: float
    positive_exposure: float
    background_exposure: float


@dataclass(frozen=True, slots=True)
class TermScore:
    term: str
    positive_weight: float
    background_weight: float
    positive_exposure: float
    background_exposure: float
    positive_rate: float | None
    background_rate: float | None
    rate_lift: float | None
    score: float | None
    qualified: bool
    reason: str


def decay_factor(units: int, half_life_units: float) -> float:
    """Return the remaining fraction after non-negative effective graphemes."""

    if units == 0:
        return 1.0
    return math.exp(units * _decay_step(half_life_units))


def exposure_increment(units: int, half_life_units: float) -> float:
    """Sum one unit per position, decayed to the end of this input block.

    expm1 preserves the geometric sum when one-step decay rounds to one.
    The last position contributes one, including for very short half-lives.
    """

    if units == 0:
        return 0.0
    step = _decay_step(half_life_units)
    return math.expm1(units * step) / math.expm1(step)


def term_lifetime_units(
    support: float,
    parameters: TermMiningParameters,
    max_units: int,
) -> int:
    """Return the last retained clock offset, capped at max_units.

    Already pruned support returns -1. The logarithmic estimate is verified
    against the actual decay, including equality and floating-point plateaus.
    A bounded binary search handles estimates outside the adjacent integers.
    """

    weight = support
    upper = max_units
    if weight < parameters.prune_weight:
        return -1

    def retained(units: int) -> bool:
        return weight * decay_factor(units, parameters.half_life_units) >= (
            parameters.prune_weight
        )

    if retained(upper):
        return upper
    lower = 0
    estimate = parameters.half_life_units * (
        math.log2(weight) - math.log2(parameters.prune_weight)
    )
    if math.isfinite(estimate):
        guess = min(upper - 1, max(0, round(estimate)))
        if retained(guess):
            lower = guess
            if not retained(guess + 1):
                return guess
        else:
            upper = guess
            if retained(guess - 1):
                return guess - 1
    while lower + 1 < upper:
        middle = (lower + upper) // 2
        if retained(middle):
            lower = middle
        else:
            upper = middle
    return lower


def score_term(
    evidence: TermEvidence,
    parameters: TermMiningParameters,
) -> TermScore:
    """Score one entry period, leaving unobserved comparison rates absent.

    Both sides need the configured effective exposure before rates are shown.
    A fixed half-occurrence and one exposure unit smooth the descriptive rates.
    score is their base-two log ratio. An unrepresentable linear ratio is
    absent while its finite log ratio remains available.
    """

    positive_rate = background_rate = rate_lift = score = None
    if min(evidence.positive_exposure, evidence.background_exposure) >= (
        parameters.min_exposure_units
    ):
        positive_rate = (evidence.positive_weight + _SMOOTHING_WEIGHT) / (
            evidence.positive_exposure + _SMOOTHING_EXPOSURE
        )
        background_rate = (evidence.background_weight + _SMOOTHING_WEIGHT) / (
            evidence.background_exposure + _SMOOTHING_EXPOSURE
        )
        score = math.log2(positive_rate) - math.log2(background_rate)
        numerator = (evidence.positive_weight + _SMOOTHING_WEIGHT) * (
            evidence.background_exposure + _SMOOTHING_EXPOSURE
        )
        denominator = (evidence.background_weight + _SMOOTHING_WEIGHT) * (
            evidence.positive_exposure + _SMOOTHING_EXPOSURE
        )
        # Cross products avoid two rounded divisions moving an exact threshold.
        ratio = (
            numerator / denominator
            if math.isfinite(numerator) and math.isfinite(denominator)
            else positive_rate / background_rate
        )
        if math.isfinite(ratio) and ratio > 0:
            rate_lift = ratio

    if evidence.positive_weight + evidence.background_weight < parameters.prune_weight:
        reason = LOW_SUPPORT
    elif evidence.positive_weight < parameters.min_positive_weight:
        reason = INSUFFICIENT_POSITIVE_WEIGHT
    elif evidence.positive_exposure < parameters.min_exposure_units:
        reason = INSUFFICIENT_POSITIVE_EXPOSURE
    elif evidence.background_exposure < parameters.min_exposure_units:
        reason = INSUFFICIENT_BACKGROUND_EXPOSURE
    elif _below_rate_lift(evidence, parameters.min_rate_lift, rate_lift, score):
        reason = LOW_RATE_LIFT
    else:
        reason = QUALIFIED

    return TermScore(
        term=evidence.term,
        positive_weight=evidence.positive_weight,
        background_weight=evidence.background_weight,
        positive_exposure=evidence.positive_exposure,
        background_exposure=evidence.background_exposure,
        positive_rate=positive_rate,
        background_rate=background_rate,
        rate_lift=rate_lift,
        score=score,
        qualified=reason == QUALIFIED,
        reason=reason,
    )


def _below_rate_lift(
    evidence: TermEvidence,
    minimum: float,
    ratio: float | None,
    score: float | None,
) -> bool:
    if ratio is None:
        boundary = math.log2(minimum)
        if abs(score - boundary) > 8 * math.ulp(boundary):
            return score < boundary
    elif abs(ratio - minimum) > 8 * math.ulp(minimum):
        return ratio < minimum
    # The narrow band triggers exact comparison, not threshold relaxation.
    # Even adding the smoothing half can round away a one-ULP difference.
    numerator = (Fraction(evidence.positive_weight) + Fraction(1, 2)) * (
        Fraction(evidence.background_exposure) + 1
    )
    denominator = (Fraction(evidence.background_weight) + Fraction(1, 2)) * (
        Fraction(evidence.positive_exposure) + 1
    )
    return numerator < Fraction(minimum) * denominator


def _decay_step(half_life_units: float) -> float:
    return -_LOG_TWO / half_life_units


__all__ = [
    "INSUFFICIENT_BACKGROUND_EXPOSURE",
    "INSUFFICIENT_POSITIVE_EXPOSURE",
    "INSUFFICIENT_POSITIVE_WEIGHT",
    "LOW_RATE_LIFT",
    "LOW_SUPPORT",
    "QUALIFIED",
    "TermEvidence",
    "TermMiningParameters",
    "TermScore",
    "decay_factor",
    "exposure_increment",
    "score_term",
    "term_lifetime_units",
]
