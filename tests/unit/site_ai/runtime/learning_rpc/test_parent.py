from __future__ import annotations

import time

import pytest
from site_package_sdk import (
    FeatureVector,
    LearningLineageSnapshot,
    LearningPrediction,
)

from aichiver.site_ai.extensions.fast_feedback import BoundedFastFeedbackLane
from aichiver.site_ai.runtime.learning_rpc.codec import (
    decode_response,
    encode_request,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    CancelFastFeedbackRequest,
    CancelFastFeedbackResponse,
    LEARNING_RPC_MAX_REQUESTS,
    LearningRpcCodecError,
    PredictPageRequest,
    PredictPageResponse,
    ReserveFastFeedbackRequest,
    ReserveFastFeedbackResponse,
)
from aichiver.site_ai.runtime.learning_rpc.parent import LearningRpcParent


class _LaneHandler:
    def __init__(self, capacity: int = 1) -> None:
        self.lane = BoundedFastFeedbackLane(capacity=capacity, max_burst=1)

    def predict_page(
        self,
        features: FeatureVector,
        *,
        deadline: float,
    ) -> LearningPrediction:
        del features
        del deadline
        return LearningPrediction.unavailable()

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
        *,
        deadline: float,
    ) -> tuple[tuple[LearningPrediction, LearningPrediction], ...]:
        del deadline
        unavailable = LearningPrediction.unavailable
        return tuple((unavailable(), unavailable()) for _item in features)

    def status_lineage(self, *, deadline: float) -> LearningLineageSnapshot:
        del deadline
        return LearningLineageSnapshot()

    def reserve_fast_feedback(
        self,
        operation_owner: object,
        *,
        deadline: float,
    ) -> int | None:
        return self.lane.reserve_capacity_lease(
            operation_owner,
            deadline=deadline,
        )

    def commit_fast_feedback(
        self,
        operation_owner: object,
        reservation_tokens: tuple[int, ...],
        *,
        deadline: float | None = None,
    ) -> bool:
        return self.lane.commit_capacity_leases(
            operation_owner,
            reservation_tokens,
            deadline=deadline,
        )

    def cancel_fast_feedback(
        self,
        operation_owner: object,
        reservation_token: int,
        *,
        deadline: float | None = None,
    ) -> bool:
        return self.lane.cancel_capacity_lease(
            operation_owner,
            reservation_token,
            deadline=deadline,
        )


class _RetryingCancelHandler(_LaneHandler):
    def __init__(self) -> None:
        super().__init__()
        self.fail_cancel = True

    def cancel_fast_feedback(
        self,
        operation_owner: object,
        reservation_token: int,
        *,
        deadline: float | None = None,
    ) -> bool:
        if self.fail_cancel:
            return False
        return super().cancel_fast_feedback(
            operation_owner,
            reservation_token,
            deadline=deadline,
        )


class _LateReturningHandler(_LaneHandler):
    def predict_page(
        self,
        features: FeatureVector,
        *,
        deadline: float,
    ) -> LearningPrediction:
        del features
        _sleep_past(deadline)
        return LearningPrediction(
            expected_value=0.5,
            model_confidence=0.5,
            trust=0.5,
            model_lineage="late-lineage",
            feature_schema_version=1,
            calibration_contract="late-calibration",
            served_update_counter=0,
        )

    def reserve_fast_feedback(
        self,
        operation_owner: object,
        *,
        deadline: float,
    ) -> int | None:
        _sleep_past(deadline)
        return self.lane.reserve_capacity_lease(operation_owner)


def _handle(parent: LearningRpcParent, request: object) -> object:
    return decode_response(
        parent.handle(
            encode_request(request),  # type: ignore[arg-type]
            deadline=time.monotonic() + 5,
        )
    )


def _sleep_past(deadline: float) -> None:
    remaining = deadline - time.monotonic()
    if remaining > 0.0:
        time.sleep(remaining + 0.01)


def test_parent_request_limit_accepts_only_the_protocol_range() -> None:
    parent = LearningRpcParent(
        None,
        max_requests=LEARNING_RPC_MAX_REQUESTS,
    )
    assert parent.close() is True

    with pytest.raises(TypeError, match="integer"):
        LearningRpcParent(None, max_requests=True)
    with pytest.raises(ValueError, match=f"1..{LEARNING_RPC_MAX_REQUESTS}"):
        LearningRpcParent(
            None,
            max_requests=LEARNING_RPC_MAX_REQUESTS + 1,
        )


def test_parent_discards_a_prediction_returned_after_deadline() -> None:
    parent = LearningRpcParent(_LateReturningHandler())
    response = decode_response(
        parent.handle(
            encode_request(PredictPageRequest(1, FeatureVector((1,)))),
            deadline=time.monotonic() + 0.005,
        )
    )

    assert type(response) is PredictPageResponse
    assert response.prediction == LearningPrediction.unavailable()


def test_parent_cancels_a_reservation_returned_after_deadline() -> None:
    handler = _LateReturningHandler()
    parent = LearningRpcParent(handler)
    response = decode_response(
        parent.handle(
            encode_request(ReserveFastFeedbackRequest(1)),
            deadline=time.monotonic() + 0.005,
        )
    )

    assert type(response) is ReserveFastFeedbackResponse
    assert response.reservation_token is None
    assert handler.lane.lease_count == 0
    assert parent.close() is True


def test_two_operation_sessions_atomically_share_one_lane_slot() -> None:
    handler = _LaneHandler(capacity=1)
    first = LearningRpcParent(handler)
    second = LearningRpcParent(handler)

    first_response = _handle(first, ReserveFastFeedbackRequest(1))
    second_response = _handle(second, ReserveFastFeedbackRequest(1))

    assert first_response == ReserveFastFeedbackResponse(1, 1)
    assert second_response == ReserveFastFeedbackResponse(1, None)
    assert handler.lane.live_count == handler.lane.lease_count == 1
    first.close()
    second.close()
    assert handler.lane.live_count == 0


def test_foreign_session_cannot_cancel_another_operation_lease() -> None:
    handler = _LaneHandler()
    owner = LearningRpcParent(handler)
    foreign = LearningRpcParent(handler)
    response = _handle(owner, ReserveFastFeedbackRequest(1))
    assert type(response) is ReserveFastFeedbackResponse
    token = response.reservation_token
    assert token is not None

    cancellation = _handle(foreign, CancelFastFeedbackRequest(1, token))

    assert cancellation == CancelFastFeedbackResponse(1, False)
    assert handler.lane.lease_count == 1
    owner.close()
    foreign.close()
    assert handler.lane.live_count == 0


def test_known_commit_transfers_only_tokens_present_in_private_result() -> None:
    handler = _LaneHandler(capacity=2)
    parent = LearningRpcParent(handler)
    first = _handle(parent, ReserveFastFeedbackRequest(1))
    second = _handle(parent, ReserveFastFeedbackRequest(2))
    assert type(first) is ReserveFastFeedbackResponse
    assert type(second) is ReserveFastFeedbackResponse
    assert first.reservation_token is not None
    assert second.reservation_token is not None

    parent.complete_fast_feedback(
        (first.reservation_token,),
        known_commit=True,
        deadline=time.monotonic() + 5,
    )

    assert handler.lane.lease_count == 1
    assert handler.lane.committed_lease_count == 1
    assert handler.lane.cancel_committed_capacity_lease(
        first.reservation_token
    )
    assert handler.lane.live_count == 0


def test_rollback_and_malformed_private_tokens_cancel_every_lease() -> None:
    handler = _LaneHandler()
    parent = LearningRpcParent(handler)
    response = _handle(parent, ReserveFastFeedbackRequest(1))
    assert type(response) is ReserveFastFeedbackResponse
    assert response.reservation_token is not None

    with pytest.raises(LearningRpcCodecError, match="non-committed"):
        parent.complete_fast_feedback(
            (response.reservation_token,),
            known_commit=False,
            deadline=time.monotonic() + 5,
        )
    parent.close()
    assert handler.lane.live_count == 0

    another = LearningRpcParent(handler)
    _handle(another, ReserveFastFeedbackRequest(1))
    with pytest.raises(LearningRpcCodecError, match="stale or foreign"):
        another.complete_fast_feedback(
            (2**63 - 1,),
            known_commit=True,
            deadline=time.monotonic() + 5,
        )
    another.close()
    assert handler.lane.live_count == 0


def test_cancel_rpc_releases_own_lease_immediately() -> None:
    handler = _LaneHandler()
    parent = LearningRpcParent(handler)
    response = _handle(parent, ReserveFastFeedbackRequest(1))
    assert type(response) is ReserveFastFeedbackResponse
    assert response.reservation_token is not None

    cancelled = _handle(
        parent,
        CancelFastFeedbackRequest(2, response.reservation_token),
    )

    assert cancelled == CancelFastFeedbackResponse(2, True)
    assert handler.lane.live_count == 0
    parent.close()


def test_close_never_silently_forgets_a_failed_cancellation() -> None:
    handler = _RetryingCancelHandler()
    parent = LearningRpcParent(handler)
    response = _handle(parent, ReserveFastFeedbackRequest(1))
    assert type(response) is ReserveFastFeedbackResponse

    assert parent.close() is False
    assert handler.lane.live_count == 1
    handler.fail_cancel = False
    assert parent.close() is True
    assert handler.lane.live_count == 0


def test_unused_cancel_failure_happens_before_any_known_commit_transfer() -> None:
    handler = _RetryingCancelHandler()
    handler.lane = BoundedFastFeedbackLane(capacity=2, max_burst=1)
    parent = LearningRpcParent(handler)
    first = _handle(parent, ReserveFastFeedbackRequest(1))
    second = _handle(parent, ReserveFastFeedbackRequest(2))
    assert type(first) is ReserveFastFeedbackResponse
    assert type(second) is ReserveFastFeedbackResponse
    assert first.reservation_token is not None

    with pytest.raises(LearningRpcCodecError, match="could not be cancelled"):
        parent.complete_fast_feedback(
            (first.reservation_token,),
            known_commit=True,
            deadline=time.monotonic() + 5,
        )

    assert handler.lane.committed_lease_count == 0
    assert handler.lane.lease_count == 2
    handler.fail_cancel = False
    assert parent.close() is True
    assert handler.lane.live_count == 0
