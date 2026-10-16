from __future__ import annotations

import math
import random

import pytest

from tests.helpers.learning_features import link_features
from site_package_sdk import LearningPrediction

from aichiver.crawl.frontier.fast_feedback import (
    FastFeedbackCandidate,
    FastFeedbackHistory,
    FastFeedbackTicket,
    OneHopParentFrame,
    OneHopSettlementKind,
    decide_immediate_exact_one_hop,
    decide_parent_frame_one_hop,
    select_fast_feedback,
)


class _ScriptedRandom:
    def __init__(self, *tosses: float, pick: int = 0) -> None:
        self.tosses = list(tosses)
        self.pick = pick
        self.stops: list[int] = []

    def random(self) -> float:
        return self.tosses.pop(0)

    def randrange(self, stop: int) -> int:
        self.stops.append(stop)
        return self.pick


def _prediction(*, trust: float = 0.8) -> LearningPrediction:
    return LearningPrediction(0.55, 0.65, trust, "lineage-1", 4, "calibration-1", 11)


def _frame(
    *, selected_top1: bool = True, dominance: float = 0.5, exact: bool = False, prediction_trust: float = 0.8,
) -> OneHopParentFrame:
    return OneHopParentFrame(
        parent_features=link_features(3, 7),
        frozen_child_values=(0.8, 0.3),
        selected_index=0,
        selected_was_prediction_top1=selected_top1,
        top_dominance=dominance,
        served_expansion_prediction=_prediction(trust=prediction_trust),
        exact_after_selected=exact,
        existing_exact_trust=0.25 if exact else None,
    )


def _ticket(*, expansion_trust: float = 0.8) -> FastFeedbackTicket:
    return FastFeedbackTicket(
        url_id=1, current_features=link_features(11, 21),
        direct_prediction=_prediction(), expansion_prediction=_prediction(trust=expansion_trust),
    )


_CANDIDATES = (
    FastFeedbackCandidate(0, FastFeedbackHistory.EXISTING_FETCHED),
    FastFeedbackCandidate(1, FastFeedbackHistory.NEW),
    FastFeedbackCandidate(2, FastFeedbackHistory.EXISTING_UNFETCHED),
    FastFeedbackCandidate(3, FastFeedbackHistory.EXISTING_UNFETCHED),
)


def _select(rng, *, fast: float = 0.5, uniform: float = 0.0, candidates=_CANDIDATES) -> int | None:
    return select_fast_feedback(
        candidates, fast_feedback_probability=fast, uniform_exploration_probability=uniform, rng=rng,
    )


def test_history_selection_samples_only_the_highest_class() -> None:
    rng = _ScriptedRandom(0.0, 0.5, pick=1)

    assert _select(rng) == 3
    assert rng.stops == [2]


def test_exploration_samples_uniformly_over_every_candidate() -> None:
    rng = _ScriptedRandom(0.0, 0.0, pick=0)

    assert _select(rng, uniform=0.5) == 0
    assert rng.stops == [4]


@pytest.mark.parametrize("toss", (0.5, 0.999))
def test_outer_gate_rejects_at_and_above_its_probability(toss: float) -> None:
    assert _select(_ScriptedRandom(toss)) is None


def test_empty_candidates_and_zero_probability_never_select() -> None:
    assert _select(_ScriptedRandom(), candidates=()) is None
    assert _select(_ScriptedRandom(0.0), fast=0.0, uniform=1.0) is None


def test_seeded_selection_is_reproducible() -> None:
    first = [_select(random.Random(7)) for _ in range(5)]
    assert first == [_select(random.Random(7)) for _ in range(5)]


def test_immediate_exact_one_hop_supports_a_confirmed_zero_and_ignores_model_trust() -> None:
    decision = decide_immediate_exact_one_hop(_ticket(expansion_trust=0.0), exact_value=0.0, label_trust=0.8)

    assert decision.kind is OneHopSettlementKind.EXACT_UPDATE
    assert (decision.target_value, decision.sample_weight) == (0.0, 0.8)
    untrusted = decide_immediate_exact_one_hop(_ticket(), exact_value=0.4, label_trust=0.0)
    assert untrusted.kind is OneHopSettlementKind.NO_UPDATE and not untrusted.updates_model


def _parent(frame: OneHopParentFrame, **overrides: object):
    arguments = {
        "child_page_value_trust": 0.5, "corrected_aggregate": 0.7, "lower_bound_saturated": False,
        "weak_expansion_scale": 0.1, "weak_expansion_min_weight": 0.01,
    } | overrides
    return decide_parent_frame_one_hop(frame, **arguments)


def test_exact_parent_frame_precedes_the_lower_bound_and_ignores_model_trust() -> None:
    decision = _parent(_frame(exact=True, prediction_trust=0.0), lower_bound_saturated=True)

    assert decision.kind is OneHopSettlementKind.EXACT_UPDATE
    assert (decision.target_value, decision.sample_weight) == (0.7, 0.25)


def test_saturated_lower_bound_is_telemetry_only() -> None:
    decision = _parent(_frame(), lower_bound_saturated=True)

    assert decision.kind is OneHopSettlementKind.LOWER_BOUND_TELEMETRY
    assert decision.target_value is None and not decision.updates_model


def test_top1_correction_uses_the_bounded_weak_weight_with_an_inclusive_minimum() -> None:
    weight = 0.1 * 0.8 * 0.5 * 0.5

    decision = _parent(_frame(), weak_expansion_min_weight=weight)
    assert decision.kind is OneHopSettlementKind.WEAK_TOP1_UPDATE
    assert decision.sample_weight == pytest.approx(weight)
    above = _parent(_frame(), weak_expansion_min_weight=math.nextafter(weight, math.inf))
    assert above.kind is OneHopSettlementKind.NO_UPDATE


def test_non_top1_or_zero_dominance_never_updates_expansion() -> None:
    assert _parent(_frame(selected_top1=False)).kind is OneHopSettlementKind.NO_UPDATE
    assert _parent(_frame(dominance=0.0), weak_expansion_min_weight=0.0).kind is OneHopSettlementKind.NO_UPDATE
