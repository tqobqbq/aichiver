from __future__ import annotations

from collections.abc import Collection
from dataclasses import FrozenInstanceError, fields
import math
import random
from threading import Barrier, Event, Thread
import time

import pytest
from site_package_sdk import LearningPrediction

from aichiver.site_ai.extensions.fast_feedback import (
    FEATURE_INDEX_LIMIT,
    MAX_FAST_FEEDBACK_CANDIDATES,
    MAX_FEATURE_INDICES,
    MAX_FROZEN_CHILD_VALUES,
    BoundedFastFeedbackLane,
    FastFeedbackCandidate,
    FastFeedbackHistory,
    FastFeedbackReleaseReason,
    FastFeedbackSelectionBranch,
    FastFeedbackTicket,
    LanePushResult,
    OneHopParentFrame,
    OneHopSettlementKind,
    build_one_hop_parent_frame,
    decide_direct_update,
    decide_immediate_exact_one_hop,
    decide_parent_frame_one_hop,
    select_fast_feedback,
)


class _ScriptedRandom:
    def __init__(
        self,
        *,
        toss: float,
        replacements: tuple[int, ...] = (),
    ) -> None:
        self.toss = toss
        self.replacements = list(replacements)
        self.random_calls = 0
        self.randrange_stops: list[int] = []

    def random(self) -> float:
        self.random_calls += 1
        return self.toss

    def randrange(self, stop: int) -> int:
        self.randrange_stops.append(stop)
        if self.replacements:
            return self.replacements.pop(0)
        return stop - 1


def _prediction(
    *,
    lineage: str,
    expected_value: float = 0.6,
    trust: float = 0.7,
    counter: int = 11,
) -> LearningPrediction:
    return LearningPrediction(
        expected_value=expected_value,
        model_confidence=0.65,
        trust=trust,
        model_lineage=lineage,
        feature_schema_version=4,
        calibration_contract="calibration-1",
        served_update_counter=counter,
    )


def _frame(
    *,
    selected_index: int = 0,
    selected_top1: bool = True,
    dominance: float = 0.5,
    exact: bool = False,
    lineage: str = "lineage-1",
    prediction_trust: float = 0.8,
) -> OneHopParentFrame:
    values = (0.8, 0.3)
    return OneHopParentFrame(
        parent_features=(3, 7),
        frozen_child_values=values,
        selected_index=selected_index,
        selected_was_prediction_top1=selected_top1,
        top_dominance=dominance,
        served_expansion_prediction=_prediction(
            lineage=lineage,
            expected_value=0.55,
            trust=prediction_trust,
        ),
        exact_after_selected=exact,
        existing_exact_trust=0.25 if exact else None,
    )


def _ticket(
    number: int = 1,
    *,
    url_id: int | None = None,
    features: tuple[int, ...] | None = None,
    frame: OneHopParentFrame | None = None,
    lineage: str = "lineage-1",
    expansion_trust: float = 0.8,
) -> FastFeedbackTicket:
    return FastFeedbackTicket(
        url_id=number if url_id is None else url_id,
        attempt_id=number,
        current_features=(10 + number, 20 + number) if features is None else features,
        direct_prediction=_prediction(lineage=f"direct-{lineage}"),
        expansion_prediction=_prediction(
            lineage=lineage,
            expected_value=0.55,
            trust=expansion_trust,
        ),
        parent_frame=frame,
    )


def _push_with_lease(
    lane: BoundedFastFeedbackLane,
    ticket: FastFeedbackTicket,
    *,
    occupied_url_ids: Collection[int] = (),
) -> LanePushResult:
    owner = object()
    reservation_token = lane.reserve_capacity_lease(owner)
    assert reservation_token is not None
    assert lane.commit_capacity_leases(owner, (reservation_token,))
    return lane.push_reserved(
        reservation_token,
        ticket,
        occupied_url_ids=occupied_url_ids,
    )


def _candidates() -> tuple[FastFeedbackCandidate, ...]:
    return (
        FastFeedbackCandidate(0, FastFeedbackHistory.EXISTING_FETCHED),
        FastFeedbackCandidate(1, FastFeedbackHistory.NEW),
        FastFeedbackCandidate(2, FastFeedbackHistory.EXISTING_UNFETCHED),
        FastFeedbackCandidate(3, FastFeedbackHistory.EXISTING_UNFETCHED),
    )


def test_history_selector_remains_active_when_uniform_probability_is_zero() -> None:
    rng = _ScriptedRandom(toss=0.0, replacements=(0,))

    selected = select_fast_feedback(
        _candidates(),
        uniform_exploration_probability=0.0,
        lane_available=True,
        rng=rng,
    )

    assert selected is not None
    assert selected.candidate_index == 3
    assert selected.history is FastFeedbackHistory.EXISTING_UNFETCHED
    assert selected.branch is FastFeedbackSelectionBranch.HISTORY
    assert rng.random_calls == 1
    assert rng.randrange_stops == [2]


def test_uniform_selector_uses_one_toss_and_reservoir_over_all_classes() -> None:
    rng = _ScriptedRandom(toss=0.25, replacements=(0, 1, 2, 0))

    selected = select_fast_feedback(
        _candidates(),
        uniform_exploration_probability=1.0,
        lane_available=True,
        rng=rng,
    )

    assert selected is not None
    assert selected.candidate_index == 3
    assert selected.branch is FastFeedbackSelectionBranch.UNIFORM
    assert rng.random_calls == 1
    assert rng.randrange_stops == [1, 2, 3, 4]


def test_selector_is_empty_when_lane_or_candidate_set_is_empty() -> None:
    unavailable_rng = _ScriptedRandom(toss=0.0)
    assert (
        select_fast_feedback(
            _candidates(),
            uniform_exploration_probability=1.0,
            lane_available=False,
            rng=unavailable_rng,
        )
        is None
    )
    assert unavailable_rng.random_calls == 0

    empty_rng = _ScriptedRandom(toss=0.5)
    assert (
        select_fast_feedback(
            (),
            uniform_exploration_probability=0.0,
            lane_available=True,
            rng=empty_rng,
        )
        is None
    )
    assert empty_rng.random_calls == 1


def test_selector_rejects_unbounded_or_biasing_input() -> None:
    too_many = (
        FastFeedbackCandidate(index, FastFeedbackHistory.NEW)
        for index in range(MAX_FAST_FEEDBACK_CANDIDATES + 1)
    )
    with pytest.raises(ValueError, match="candidate batch exceeds"):
        select_fast_feedback(
            too_many,
            uniform_exploration_probability=1.0,
            lane_available=True,
            rng=random.Random(7),
        )

    with pytest.raises(ValueError, match="strictly increasing"):
        select_fast_feedback(
            (
                FastFeedbackCandidate(1, FastFeedbackHistory.NEW),
                FastFeedbackCandidate(1, FastFeedbackHistory.NEW),
            ),
            uniform_exploration_probability=0.0,
            lane_available=True,
            rng=random.Random(7),
        )


def test_ticket_and_frame_are_immutable_bounded_and_url_free() -> None:
    frame = _frame()
    ticket = _ticket(frame=frame)

    assert not hasattr(frame, "__dict__")
    assert not hasattr(ticket, "__dict__")
    with pytest.raises(FrozenInstanceError):
        frame.selected_index = 1  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        ticket.url_id = 9  # type: ignore[misc]

    frame_fields = {item.name for item in fields(OneHopParentFrame)}
    ticket_fields = {item.name for item in fields(FastFeedbackTicket)}
    assert frame_fields.isdisjoint(
        {"ancestor", "ancestors", "gamma", "parent_frame", "url", "dom", "html"}
    )
    assert ticket_fields.isdisjoint({"url", "dom", "html", "raw_text"})

    with pytest.raises(ValueError, match="exceeds"):
        _ticket(features=tuple(range(MAX_FEATURE_INDICES + 1)))
    with pytest.raises(ValueError, match="strictly increasing"):
        _ticket(features=(1, 1))
    with pytest.raises(ValueError, match="feature dimension"):
        _ticket(features=(FEATURE_INDEX_LIMIT,))
    with pytest.raises(ValueError, match="exceeds"):
        OneHopParentFrame(
            parent_features=(1,),
            frozen_child_values=(0.5,) * (MAX_FROZEN_CHILD_VALUES + 1),
            selected_index=0,
            selected_was_prediction_top1=True,
            top_dominance=1.0,
            served_expansion_prediction=_prediction(
                lineage="lineage-1",
                counter=0,
            ),
        )


def test_next_frame_uses_only_current_edge_and_never_copies_ancestor_frame() -> None:
    old_frame = _frame()
    parent = _ticket(4, features=(101, 202), frame=old_frame)

    next_frame = build_one_hop_parent_frame(
        parent,
        frozen_child_values=(0.9, 0.2),
        selected_index=0,
        selected_was_prediction_top1=True,
        top_dominance=0.9,
    )

    assert next_frame.parent_features == (101, 202)
    assert not hasattr(next_frame, "parent_frame")
    assert old_frame.parent_features not in next_frame.parent_features


def test_ticket_keeps_direct_and_expansion_family_contracts_independent() -> None:
    ticket = _ticket(frame=_frame(lineage="older-expansion-lineage"))

    assert ticket.direct_prediction.model_lineage == "direct-lineage-1"
    assert ticket.expansion_prediction.model_lineage == "lineage-1"
    assert (
        ticket.parent_frame.served_expansion_prediction.model_lineage
        == "older-expansion-lineage"
    )


def test_top1_marker_can_use_original_predictions_not_mixed_frozen_values() -> None:
    frame = OneHopParentFrame(
        parent_features=(3, 7),
        frozen_child_values=(0.2, 0.9),
        selected_index=0,
        selected_was_prediction_top1=True,
        top_dominance=0.5,
        served_expansion_prediction=_prediction(lineage="lineage-1"),
    )

    assert frame.selected_was_prediction_top1 is True


def test_parent_frame_keeps_only_bounded_canonical_grounded_child_values() -> None:
    frame = OneHopParentFrame(
        parent_features=(3, 7),
        frozen_child_values=(0.8, 0.3),
        selected_index=0,
        selected_was_prediction_top1=True,
        top_dominance=0.5,
        served_expansion_prediction=_prediction(lineage="lineage-1"),
        grounded_child_values=(0.9, 0.4),
    )
    assert frame.grounded_child_values == (0.9, 0.4)

    with pytest.raises(ValueError, match="descending"):
        OneHopParentFrame(
            parent_features=(3, 7),
            frozen_child_values=(0.8, 0.3),
            selected_index=0,
            selected_was_prediction_top1=True,
            top_dominance=0.5,
            served_expansion_prediction=_prediction(lineage="lineage-1"),
            grounded_child_values=(0.4, 0.9),
        )


def test_lane_capacity_covers_queue_in_flight_and_learning_settlement() -> None:
    lane = BoundedFastFeedbackLane(capacity=2, max_burst=1)
    first = _ticket(1, frame=_frame())
    second = _ticket(2)
    third = _ticket(3)
    assert _push_with_lease(lane, first) is LanePushResult.ACCEPTED
    assert _push_with_lease(lane, second) is LanePushResult.ACCEPTED
    assert lane.available is False
    assert lane.reserve_capacity_lease(object()) is None

    dispatch = lane.pop(ordinary_backlog=False)
    assert dispatch is not None
    assert lane.reserve_capacity_lease(object()) is None
    settlement = lane.begin_settlement(dispatch)
    assert lane.live_count == 2
    assert lane.frame_live_count == 1
    assert lane.reserve_capacity_lease(object()) is None

    with settlement as owned:
        assert owned is first
        assert settlement.release(FastFeedbackReleaseReason.COMPLETED_EXACT)
    assert lane.live_count == 1
    assert lane.frame_live_count == 0
    assert lane.available is True
    assert _push_with_lease(lane, third) is LanePushResult.ACCEPTED


def test_capacity_lease_is_operation_bound_and_converts_atomically() -> None:
    lane = BoundedFastFeedbackLane(capacity=1, max_burst=1)
    owner = object()
    foreign = object()

    token = lane.reserve_capacity_lease(owner)

    assert token == 1
    assert lane.live_count == lane.lease_count == 1
    assert lane.available is False
    assert lane.reserve_capacity_lease(foreign) is None
    assert lane.cancel_capacity_lease(foreign, token) is False
    assert lane.commit_capacity_leases(foreign, (token,)) is False
    assert lane.commit_capacity_leases(owner, (token,)) is True
    assert lane.committed_lease_count == 1
    assert lane.cancel_capacity_lease(owner, token) is False

    assert lane.push_reserved(token, _ticket(1)) is LanePushResult.ACCEPTED
    assert lane.lease_count == 0
    assert lane.queued_count == 1
    assert lane.live_count == 1


def test_capacity_lease_batch_commit_is_all_or_nothing() -> None:
    lane = BoundedFastFeedbackLane(capacity=2, max_burst=1)
    owner = object()
    foreign = object()
    first = lane.reserve_capacity_lease(owner)
    second = lane.reserve_capacity_lease(foreign)
    assert first is not None and second is not None

    assert lane.commit_capacity_leases(owner, (first, second)) is False
    assert lane.committed_lease_count == 0
    assert lane.cancel_capacity_lease(owner, first) is True
    assert lane.cancel_capacity_lease(foreign, second) is True
    assert lane.live_count == 0


def test_slots_one_concurrent_reservation_has_one_winner() -> None:
    lane = BoundedFastFeedbackLane(capacity=1, max_burst=1)
    barrier = Barrier(3)
    owners = (object(), object())
    results: list[tuple[object, int | None]] = []

    def reserve(owner: object) -> None:
        barrier.wait()
        results.append((owner, lane.reserve_capacity_lease(owner)))

    threads = tuple(Thread(target=reserve, args=(owner,)) for owner in owners)
    for thread in threads:
        thread.start()
    barrier.wait()
    for thread in threads:
        thread.join()

    winners = [(owner, token) for owner, token in results if token is not None]
    assert len(winners) == 1
    winner, token = winners[0]
    assert token is not None
    assert lane.cancel_capacity_lease(winner, token) is True
    assert lane.cancel_capacity_lease(winner, token) is True
    assert lane.live_count == 0


def test_reservation_deadline_cannot_create_a_late_lease() -> None:
    lane = BoundedFastFeedbackLane(capacity=1, max_burst=1)
    lock_entered = Event()
    release_lock = Event()

    def hold_lane_lock() -> None:
        with lane._lock:
            lock_entered.set()
            assert release_lock.wait(timeout=2)

    holder = Thread(target=hold_lane_lock)
    holder.start()
    assert lock_entered.wait(timeout=1)
    try:
        started = time.monotonic()
        assert lane.reserve_capacity_lease(
            object(),
            deadline=started + 0.02,
        ) is None
        assert time.monotonic() - started < 0.15
    finally:
        release_lock.set()
        holder.join(timeout=2)

    assert not holder.is_alive()
    assert lane.lease_count == 0


@pytest.mark.parametrize(
    "reason",
    [FastFeedbackReleaseReason.SHUTDOWN, FastFeedbackReleaseReason.ROLLOVER],
)
def test_clear_releases_uncommitted_and_committed_leases(
    reason: FastFeedbackReleaseReason,
) -> None:
    lane = BoundedFastFeedbackLane(capacity=2, max_burst=1)
    owner = object()
    first = lane.reserve_capacity_lease(owner)
    second = lane.reserve_capacity_lease(owner)
    assert first is not None and second is not None
    assert lane.commit_capacity_leases(owner, (second,)) is True

    lane.begin_drain()
    assert lane.clear(reason=reason) == 2
    assert lane.live_count == lane.lease_count == 0
    assert lane.release_counts()[reason.value] == 2
    lane.reopen()


def test_settlement_finally_releases_when_learning_raises() -> None:
    lane = BoundedFastFeedbackLane(capacity=1, max_burst=1)
    assert (
        _push_with_lease(lane, _ticket(1, frame=_frame()))
        is LanePushResult.ACCEPTED
    )
    dispatch = lane.pop(ordinary_backlog=False)
    assert dispatch is not None

    with pytest.raises(RuntimeError, match="model failed"):
        with lane.begin_settlement(dispatch):
            raise RuntimeError("model failed")

    assert lane.live_count == 0
    assert lane.frame_live_count == 0
    assert lane.release_counts()[FastFeedbackReleaseReason.LEARNING_FAILURE.value] == 1


def test_lane_shares_duplicate_guard_and_enforces_max_burst() -> None:
    lane = BoundedFastFeedbackLane(capacity=4, max_burst=2)
    assert (
        _push_with_lease(lane, _ticket(1), occupied_url_ids={9})
        is LanePushResult.ACCEPTED
    )
    assert _push_with_lease(
        lane,
        _ticket(2, url_id=9),
        occupied_url_ids={9},
    ) is (
        LanePushResult.DUPLICATE
    )
    assert (
        _push_with_lease(lane, _ticket(3, url_id=1))
        is LanePushResult.DUPLICATE
    )
    assert _push_with_lease(lane, _ticket(2)) is LanePushResult.ACCEPTED
    assert _push_with_lease(lane, _ticket(3)) is LanePushResult.ACCEPTED

    first = lane.pop(ordinary_backlog=True)
    second = lane.pop(ordinary_backlog=True)
    assert first is not None and second is not None
    assert lane.pop(ordinary_backlog=True) is None
    lane.note_ordinary_dispatch()
    assert lane.pop(ordinary_backlog=True) is not None


def test_owned_retry_uses_the_same_max_burst_gate_without_losing_ownership() -> None:
    lane = BoundedFastFeedbackLane(capacity=1, max_burst=1)
    assert _push_with_lease(lane, _ticket(1)) is LanePushResult.ACCEPTED
    dispatch = lane.pop(ordinary_backlog=True)
    assert dispatch is not None

    assert lane.permit_retry(dispatch, ordinary_backlog=True) is False
    assert lane.in_flight_count == lane.live_count == 1

    lane.note_ordinary_dispatch()
    assert lane.permit_retry(dispatch, ordinary_backlog=True) is True
    assert lane.consecutive_fast == 1
    assert lane.in_flight_count == lane.live_count == 1

    lane.release_in_flight(dispatch, FastFeedbackReleaseReason.FAILURE)


@pytest.mark.parametrize(
    "reason",
    [
        FastFeedbackReleaseReason.SKIPPED,
        FastFeedbackReleaseReason.DEFERRED,
        FastFeedbackReleaseReason.FAILURE,
        FastFeedbackReleaseReason.TIMEOUT,
        FastFeedbackReleaseReason.COMMIT_UNKNOWN,
        FastFeedbackReleaseReason.EXCLUDED,
        FastFeedbackReleaseReason.ROUTE_CANCELLED,
        FastFeedbackReleaseReason.INVALID_PAGE_VALUE,
    ],
)
def test_every_non_training_terminal_path_releases_frame(
    reason: FastFeedbackReleaseReason,
) -> None:
    lane = BoundedFastFeedbackLane(capacity=1, max_burst=1)
    assert (
        _push_with_lease(lane, _ticket(1, frame=_frame()))
        is LanePushResult.ACCEPTED
    )
    dispatch = lane.pop(ordinary_backlog=False)
    assert dispatch is not None

    lane.release_in_flight(dispatch, reason)

    assert lane.live_count == 0
    assert lane.frame_live_count == 0
    assert lane.release_counts()[reason.value] == 1


@pytest.mark.parametrize(
    "reason",
    [FastFeedbackReleaseReason.SHUTDOWN, FastFeedbackReleaseReason.ROLLOVER],
)
def test_drain_clear_and_reopen_release_finite_lane(
    reason: FastFeedbackReleaseReason,
) -> None:
    lane = BoundedFastFeedbackLane(capacity=3, max_burst=1)
    assert (
        _push_with_lease(lane, _ticket(1, frame=_frame()))
        is LanePushResult.ACCEPTED
    )
    assert _push_with_lease(lane, _ticket(2)) is LanePushResult.ACCEPTED
    owner = object()
    reservation_token = lane.reserve_capacity_lease(owner)
    assert reservation_token is not None
    assert lane.commit_capacity_leases(owner, (reservation_token,))

    lane.begin_drain()
    assert (
        lane.push_reserved(reservation_token, _ticket(3))
        is LanePushResult.CLOSED
    )
    assert lane.reserve_capacity_lease(object()) is None

    assert lane.clear(reason=reason) == 2
    assert lane.live_count == 0
    assert lane.frame_live_count == 0
    assert lane.release_counts()[reason.value] == 2
    lane.reopen()
    assert lane.accepting is True


def test_direct_update_requires_completed_known_commit_valid_y_and_contract() -> None:
    ticket = _ticket()
    common = {
        "page_value": 0.9,
        "page_value_trust": 0.8,
        "model_lineage": "direct-lineage-1",
        "feature_schema_version": 4,
        "calibration_contract": "calibration-1",
    }
    assert decide_direct_update(
        ticket,
        completed=False,
        known_commit=True,
        **common,
    ) is None
    assert decide_direct_update(
        ticket,
        completed=True,
        known_commit=False,
        **common,
    ) is None
    assert decide_direct_update(
        ticket,
        completed=True,
        known_commit=True,
        **{**common, "page_value": None},
    ) is None
    assert decide_direct_update(
        ticket,
        completed=True,
        known_commit=True,
        **{**common, "page_value_trust": 0.0},
    ) is None
    assert decide_direct_update(
        ticket,
        completed=True,
        known_commit=True,
        **{**common, "model_lineage": "different-direct-lineage"},
    ) is None

    decision = decide_direct_update(
        ticket,
        completed=True,
        known_commit=True,
        **common,
    )
    assert decision is not None
    assert decision.features == ticket.current_features
    assert decision.target_value == 0.9
    assert decision.sample_weight == 0.8
    assert decision.served_prediction is ticket.direct_prediction


def test_immediate_exact_one_hop_supports_confirmed_no_children_zero() -> None:
    decision = decide_immediate_exact_one_hop(
        _ticket(),
        completed=True,
        known_commit=True,
        exact_value=0.0,
        label_trust=0.8,
        model_lineage="lineage-1",
        feature_schema_version=4,
        calibration_contract="calibration-1",
    )

    assert decision.kind is OneHopSettlementKind.EXACT_UPDATE
    assert decision.target_value == 0.0
    assert decision.sample_weight == pytest.approx(0.8)
    assert decision.served_prediction is not None
    assert decision.updates_model is True


def _parent_decision(
    frame: OneHopParentFrame,
    **overrides: object,
):
    arguments: dict[str, object] = {
        "completed": True,
        "known_commit": True,
        "observed_direct_value": 0.4,
        "child_page_value_trust": 0.5,
        "corrected_aggregate": 0.7,
        "grounded_lower_bound": None,
        "lower_bound_saturated": False,
        "weak_expansion_scale": 0.1,
        "weak_expansion_min_weight": 0.01,
        "model_lineage": "lineage-1",
        "feature_schema_version": 4,
        "calibration_contract": "calibration-1",
    }
    arguments.update(overrides)
    return decide_parent_frame_one_hop(frame, **arguments)  # type: ignore[arg-type]


def test_exact_parent_frame_precedes_lower_bound_and_weak_paths() -> None:
    decision = _parent_decision(
        _frame(exact=True),
        lower_bound_saturated=True,
        grounded_lower_bound=0.6,
    )

    assert decision.kind is OneHopSettlementKind.EXACT_UPDATE
    assert decision.corrected_child_values == (0.4, 0.3)
    assert decision.target_value == 0.7
    assert decision.sample_weight == pytest.approx(0.25)


def test_exact_expansion_cold_start_ignores_served_model_trust() -> None:
    immediate = decide_immediate_exact_one_hop(
        _ticket(expansion_trust=0.0),
        completed=True,
        known_commit=True,
        exact_value=0.0,
        label_trust=0.8,
        model_lineage="lineage-1",
        feature_schema_version=4,
        calibration_contract="calibration-1",
    )
    parent = _parent_decision(
        _frame(exact=True, prediction_trust=0.0),
    )

    assert immediate.kind is OneHopSettlementKind.EXACT_UPDATE
    assert immediate.sample_weight == 0.8
    assert parent.kind is OneHopSettlementKind.EXACT_UPDATE
    assert parent.sample_weight == 0.25


def test_saturated_lower_bound_is_telemetry_only_not_scalar_training() -> None:
    decision = _parent_decision(
        _frame(),
        grounded_lower_bound=0.91,
        lower_bound_saturated=True,
    )

    assert decision.kind is OneHopSettlementKind.LOWER_BOUND_TELEMETRY
    assert decision.grounded_lower_bound == 0.91
    assert decision.target_value is None
    assert decision.sample_weight == 0.0
    assert decision.updates_model is False


def test_top1_correction_uses_bounded_weak_weight() -> None:
    decision = _parent_decision(_frame(dominance=0.5))

    assert decision.kind is OneHopSettlementKind.WEAK_TOP1_UPDATE
    assert decision.corrected_child_values == (0.4, 0.3)
    assert decision.target_value == 0.7
    assert decision.sample_weight == pytest.approx(0.1 * 0.8 * 0.5 * 0.5)


def test_weak_weight_minimum_is_inclusive_and_exact_samples_ignore_it() -> None:
    weight = 0.1 * 0.8 * 0.5 * 0.5

    at_boundary = _parent_decision(
        _frame(dominance=0.5),
        weak_expansion_min_weight=weight,
    )
    below_boundary = _parent_decision(
        _frame(dominance=0.5),
        weak_expansion_min_weight=math.nextafter(weight, math.inf),
    )
    exact = _parent_decision(
        _frame(exact=True),
        weak_expansion_scale=0.9,
        weak_expansion_min_weight=0.9,
    )

    assert at_boundary.kind is OneHopSettlementKind.WEAK_TOP1_UPDATE
    assert below_boundary.kind is OneHopSettlementKind.NO_UPDATE
    assert exact.kind is OneHopSettlementKind.EXACT_UPDATE


def test_zero_top_dominance_never_produces_a_weak_update() -> None:
    decision = _parent_decision(
        _frame(dominance=0.0),
        weak_expansion_min_weight=0.0,
    )

    assert decision.kind is OneHopSettlementKind.NO_UPDATE


def test_non_top1_or_incompatible_frame_never_updates_expansion() -> None:
    non_top = _frame(selected_index=1, selected_top1=False)
    assert _parent_decision(non_top).kind is OneHopSettlementKind.NO_UPDATE
    assert _parent_decision(
        _frame(),
        model_lineage="new-lineage",
    ).kind is OneHopSettlementKind.NO_UPDATE
    assert _parent_decision(
        _frame(),
        known_commit=False,
    ).kind is OneHopSettlementKind.NO_UPDATE
