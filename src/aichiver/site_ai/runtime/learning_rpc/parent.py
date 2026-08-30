"""Parent-side bounded dispatcher for one worker's learning socket."""

from __future__ import annotations

import math
import time

from site_package_sdk import LearningLineageSnapshot, LearningPrediction

from aichiver.feedback_limits import MAX_FAST_FEEDBACK_LANE_CAPACITY
from aichiver.site_ai.runtime.learning_rpc.codec import (
    decode_request,
    encode_response,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    CancelFastFeedbackRequest,
    CancelFastFeedbackResponse,
    LEARNING_RPC_FRAME_MAX_BYTES,
    LEARNING_RPC_MAX_REQUESTS,
    LearningRpcHandler,
    LearningRpcCodecError,
    PredictLinksBatchRequest,
    PredictLinksBatchResponse,
    PredictPageRequest,
    PredictPageResponse,
    ReserveFastFeedbackRequest,
    ReserveFastFeedbackResponse,
    StatusLineageRequest,
    StatusLineageResponse,
    unavailable_link_predictions,
    unavailable_prediction,
)


class LearningRpcParent:
    """Dispatch strict requests without allowing model failure to fail work."""

    __slots__ = (
        "_closed",
        "_handler",
        "_maximum",
        "_max_requests",
        "_operation_owner",
        "_requests_served",
        "_reservations",
    )

    def __init__(
        self,
        handler: LearningRpcHandler | None,
        *,
        maximum: int = LEARNING_RPC_FRAME_MAX_BYTES,
        max_requests: int = LEARNING_RPC_MAX_REQUESTS,
    ) -> None:
        if handler is not None:
            for name in (
                "predict_page",
                "predict_links_batch",
                "status_lineage",
                "reserve_fast_feedback",
                "commit_fast_feedback",
                "cancel_fast_feedback",
            ):
                if not callable(getattr(handler, name, None)):
                    raise TypeError(f"learning handler must define {name}()")
        if type(maximum) is not int or not 1 <= maximum <= 2**31 - 1:
            raise ValueError("learning RPC maximum must be a positive int32")
        if type(max_requests) is not int:
            raise TypeError("learning RPC request limit must be an integer")
        if not 1 <= max_requests <= LEARNING_RPC_MAX_REQUESTS:
            raise ValueError(
                "learning RPC request limit must be in "
                f"1..{LEARNING_RPC_MAX_REQUESTS}"
            )
        self._handler = handler
        self._maximum = maximum
        self._max_requests = max_requests
        self._requests_served = 0
        self._operation_owner = object()
        self._reservations: set[int] = set()
        self._closed = False

    @property
    def requests_served(self) -> int:
        return self._requests_served

    @property
    def maximum(self) -> int:
        return self._maximum

    def handle(self, payload: bytes, *, deadline: float) -> bytes:
        normalized_deadline = _deadline(deadline)
        if self._closed:
            raise LearningRpcCodecError("learning RPC session is closed")
        if self._requests_served >= self._max_requests:
            raise LearningRpcCodecError("learning RPC request limit was exhausted")
        request = decode_request(payload)
        self._requests_served += 1

        handler = self._handler
        if type(request) is PredictPageRequest:
            prediction = unavailable_prediction()
            if handler is not None and _before(normalized_deadline):
                try:
                    returned = handler.predict_page(
                        request.features,
                        deadline=normalized_deadline,
                    )
                    if (
                        _before(normalized_deadline)
                        and type(returned) is LearningPrediction
                    ):
                        prediction = returned
                except Exception:
                    pass
            response = PredictPageResponse(request.request_id, prediction)
        elif type(request) is PredictLinksBatchRequest:
            predictions = unavailable_link_predictions(len(request.features))
            if handler is not None and _before(normalized_deadline):
                try:
                    returned = handler.predict_links_batch(
                        request.features,
                        deadline=normalized_deadline,
                    )
                    candidate = PredictLinksBatchResponse(
                        request.request_id,
                        returned,
                    )
                    if (
                        _before(normalized_deadline)
                        and len(candidate.predictions) == len(request.features)
                    ):
                        predictions = candidate.predictions
                except Exception:
                    pass
            response = PredictLinksBatchResponse(request.request_id, predictions)
        elif type(request) is StatusLineageRequest:
            snapshot = LearningLineageSnapshot()
            if handler is not None and _before(normalized_deadline):
                try:
                    returned = handler.status_lineage(
                        deadline=normalized_deadline
                    )
                    if (
                        _before(normalized_deadline)
                        and type(returned) is LearningLineageSnapshot
                    ):
                        snapshot = returned
                except Exception:
                    pass
            response = StatusLineageResponse(request.request_id, snapshot)
        elif type(request) is ReserveFastFeedbackRequest:
            token: int | None = None
            if handler is not None and _before(normalized_deadline):
                try:
                    returned = handler.reserve_fast_feedback(
                        self._operation_owner,
                        deadline=normalized_deadline,
                    )
                    candidate = ReserveFastFeedbackResponse(
                        request.request_id,
                        returned,
                    )
                    token = candidate.reservation_token
                    if token is not None:
                        if token in self._reservations:
                            raise ValueError(
                                "learning handler reused a live reservation token"
                            )
                        self._reservations.add(token)
                        if not _before(normalized_deadline):
                            self._cancel_reservations((token,))
                            token = None
                except Exception:
                    token = None
            response = ReserveFastFeedbackResponse(request.request_id, token)
        elif type(request) is CancelFastFeedbackRequest:
            cancelled = False
            token = request.reservation_token
            if (
                handler is not None
                and token in self._reservations
                and _before(normalized_deadline)
            ):
                try:
                    returned = handler.cancel_fast_feedback(
                        self._operation_owner,
                        token,
                        deadline=normalized_deadline,
                    )
                    if type(returned) is bool:
                        if returned:
                            self._reservations.remove(token)
                        cancelled = returned and _before(normalized_deadline)
                except Exception:
                    pass
            response = CancelFastFeedbackResponse(
                request.request_id,
                cancelled,
            )
        else:
            raise AssertionError("learning request dispatch is not exhaustive")
        return encode_response(response, maximum=self._maximum)

    def complete_fast_feedback(
        self,
        reservation_tokens: tuple[int, ...],
        *,
        known_commit: bool,
        deadline: float,
    ) -> None:
        """Commit exactly the leases carried by one validated private result."""

        if type(known_commit) is not bool:
            raise TypeError("known_commit must be a boolean")
        normalized_deadline = _deadline(deadline)
        tokens = _reservation_tokens(reservation_tokens)
        if not known_commit and tokens:
            raise LearningRpcCodecError(
                "a non-committed operation cannot retain reservations"
            )
        if any(token not in self._reservations for token in tokens):
            raise LearningRpcCodecError(
                "private result contains a stale or foreign reservation"
            )
        if not _before(normalized_deadline):
            self._expire_reservations()
        retained = set(tokens)
        unused = tuple(
            token for token in self._reservations if token not in retained
        )
        if not self._cancel_reservations(unused):
            raise LearningRpcCodecError(
                "unused fast-feedback reservations could not be cancelled"
            )
        if not _before(normalized_deadline):
            self._expire_reservations()
        handler = self._handler
        if tokens:
            if handler is None:
                raise LearningRpcCodecError(
                    "private result retained a reservation without a handler"
                )
            try:
                committed = handler.commit_fast_feedback(
                    self._operation_owner,
                    tokens,
                    deadline=normalized_deadline,
                )
            except Exception as exc:
                raise LearningRpcCodecError(
                    "fast-feedback reservation commit failed"
                ) from exc
            if committed is not True:
                if not _before(normalized_deadline):
                    self._expire_reservations()
                raise LearningRpcCodecError(
                    "fast-feedback reservations are stale or foreign"
                )
            self._reservations.difference_update(tokens)
        self._closed = True
        if self._reservations:  # pragma: no cover - guarded above.
            raise RuntimeError("learning RPC reservation ownership is inconsistent")

    def _expire_reservations(self) -> None:
        if not self._cancel_reservations(tuple(self._reservations)):
            raise LearningRpcCodecError(
                "expired fast-feedback reservations could not be cancelled"
            )
        self._closed = True
        raise TimeoutError("learning operation deadline expired")

    def close(self) -> bool:
        """Cancel every lease that was not transferred by known COMMIT."""

        if self._closed and not self._reservations:
            return True
        self._closed = True
        return self._cancel_reservations(tuple(self._reservations))

    def _cancel_reservations(self, tokens: tuple[int, ...]) -> bool:
        handler = self._handler
        if handler is not None:
            for token in tokens:
                try:
                    cancelled = handler.cancel_fast_feedback(
                        self._operation_owner,
                        token,
                        deadline=None,
                    )
                except Exception:
                    continue
                if cancelled is True:
                    self._reservations.discard(token)
        return all(token not in self._reservations for token in tokens)


def _reservation_tokens(value: object) -> tuple[int, ...]:
    if type(value) is not tuple:
        raise TypeError("reservation_tokens must be a tuple")
    if len(value) > MAX_FAST_FEEDBACK_LANE_CAPACITY:
        raise LearningRpcCodecError("reservation token batch exceeds its bound")
    seen: set[int] = set()
    for token in value:
        if type(token) is not int or not 1 <= token <= 2**63 - 1:
            raise LearningRpcCodecError(
                "reservation tokens must be positive int64 values"
            )
        if token in seen:
            raise LearningRpcCodecError("reservation tokens must be unique")
        seen.add(token)
    return value  # type: ignore[return-value]


def _deadline(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("learning RPC deadline must be monotonic numeric time")
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("learning RPC deadline must be finite")
    return parsed


def _before(deadline: float) -> bool:
    return time.monotonic() < deadline


__all__ = ["LearningRpcParent"]
