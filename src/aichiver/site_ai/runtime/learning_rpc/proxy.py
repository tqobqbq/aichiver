"""Child proxy for read-only learning plus host-private capacity leases."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
import math
import socket
from threading import Lock
import time

from site_package_sdk import (
    FeatureVector,
    LearningLineageSnapshot,
    LearningPrediction,
)

from aichiver.site_ai.runtime.learning_rpc.codec import (
    FrameBuffer,
    decode_response,
    encode_request,
    frame_payload,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    CancelFastFeedbackRequest,
    CancelFastFeedbackResponse,
    LEARNING_RPC_BATCH_MAX_ITEMS,
    LEARNING_RPC_FRAME_MAX_BYTES,
    LEARNING_RPC_READ_CHUNK_BYTES,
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


class LearningRpcProxy:
    """Serialize bounded calls over one operation-local learning socket."""

    __slots__ = (
        "_deadline",
        "_endpoint",
        "_lock",
        "_maximum",
        "_request_id",
        "_status_snapshot",
    )

    def __init__(
        self,
        endpoint: socket.socket | None,
        *,
        deadline: float,
        maximum: int = LEARNING_RPC_FRAME_MAX_BYTES,
    ) -> None:
        if endpoint is not None and not isinstance(endpoint, socket.socket):
            raise TypeError("learning RPC endpoint must be a socket or None")
        if isinstance(deadline, bool) or not isinstance(deadline, (int, float)):
            raise TypeError("learning RPC deadline must be monotonic numeric time")
        normalized_deadline = float(deadline)
        if not math.isfinite(normalized_deadline):
            raise ValueError("learning RPC deadline must be finite")
        if type(maximum) is not int or not 1 <= maximum <= 2**31 - 1:
            raise ValueError("learning RPC maximum must be a positive int32")
        self._endpoint = endpoint
        self._deadline = normalized_deadline
        self._maximum = maximum
        self._request_id = 0
        self._lock = Lock()
        self._status_snapshot: LearningLineageSnapshot | None = None

    @classmethod
    def from_fd(
        cls,
        descriptor: int,
        *,
        deadline: float,
        maximum: int = LEARNING_RPC_FRAME_MAX_BYTES,
    ) -> LearningRpcProxy:
        if type(descriptor) is not int or descriptor < 0:
            raise ValueError("learning RPC descriptor must be non-negative")
        endpoint = socket.socket(fileno=descriptor)
        endpoint.set_inheritable(False)
        return cls(endpoint, deadline=deadline, maximum=maximum)

    def predict_page(self, features: FeatureVector) -> LearningPrediction:
        if type(features) is not FeatureVector:
            raise TypeError("page prediction features must be FeatureVector")
        with self._lock:
            request_id = self._next_request_id()
            if request_id is None:
                return unavailable_prediction()
            response = self._exchange(PredictPageRequest(request_id, features))
            if (
                type(response) is not PredictPageResponse
                or response.request_id != request_id
                or not self._active()
            ):
                self.close()
                return unavailable_prediction()
            return response.prediction

    def predict_links_batch(
        self,
        features: Iterable[FeatureVector],
    ) -> list[tuple[LearningPrediction, LearningPrediction]]:
        batch = _bounded_feature_batch(features)
        with self._lock:
            request_id = self._next_request_id()
            if request_id is None:
                return list(unavailable_link_predictions(len(batch)))
            response = self._exchange(PredictLinksBatchRequest(request_id, batch))
            if (
                type(response) is not PredictLinksBatchResponse
                or response.request_id != request_id
                or len(response.predictions) != len(batch)
            ):
                self.close()
                return list(unavailable_link_predictions(len(batch)))
            predictions = list(response.predictions)
            if not self._active():
                return list(unavailable_link_predictions(len(batch)))
            return predictions

    def status_lineage(self) -> LearningLineageSnapshot:
        unavailable = LearningLineageSnapshot()
        with self._lock:
            if not self._active():
                return unavailable
            if self._status_snapshot is not None:
                return self._status_snapshot if self._active() else unavailable
            request_id = self._next_request_id()
            if request_id is None:
                return unavailable
            response = self._exchange(StatusLineageRequest(request_id))
            if (
                type(response) is not StatusLineageResponse
                or response.request_id != request_id
                or not self._active()
            ):
                self.close()
                return unavailable
            snapshot = response.snapshot
            self._status_snapshot = snapshot
            if not self._active():
                self._status_snapshot = None
                return unavailable
            return snapshot

    def reserve_fast_feedback(self) -> int | None:
        """Host-private atomic lane reservation; absent from the public SDK."""

        with self._lock:
            request_id = self._next_request_id()
            if request_id is None:
                return None
            response = self._exchange(ReserveFastFeedbackRequest(request_id))
            if (
                type(response) is not ReserveFastFeedbackResponse
                or response.request_id != request_id
                or not self._active()
            ):
                self.close()
                return None
            return response.reservation_token

    def cancel_fast_feedback(self, reservation_token: int) -> bool:
        """Host-private best-effort release for an unused operation lease."""

        _reservation_token(reservation_token)
        with self._lock:
            request_id = self._next_request_id()
            if request_id is None:
                return False
            response = self._exchange(
                CancelFastFeedbackRequest(request_id, reservation_token)
            )
            if (
                type(response) is not CancelFastFeedbackResponse
                or response.request_id != request_id
                or not self._active()
            ):
                self.close()
                return False
            return response.cancelled

    def close(self) -> None:
        endpoint = self._endpoint
        self._endpoint = None
        if endpoint is not None:
            try:
                endpoint.close()
            except OSError:
                pass

    def _next_request_id(self) -> int | None:
        if not self._active():
            return None
        if self._request_id >= 2**63 - 1:
            self.close()
            return None
        self._request_id += 1
        return self._request_id

    def _exchange(self, request: object) -> object | None:
        endpoint = self._endpoint
        if endpoint is None:
            return None
        try:
            encoded = encode_request(request, maximum=self._maximum)  # type: ignore[arg-type]
            endpoint.settimeout(self._remaining())
            endpoint.sendall(frame_payload(encoded, maximum=self._maximum))
            frames = FrameBuffer(self._maximum)
            while True:
                endpoint.settimeout(self._remaining())
                chunk = endpoint.recv(LEARNING_RPC_READ_CHUNK_BYTES)
                if not chunk:
                    frames.finish()
                    raise EOFError("learning RPC response ended before a frame")
                decoded = frames.feed(chunk)
                if not decoded:
                    continue
                if len(decoded) != 1 or frames.incomplete:
                    raise LearningRpcCodecError(
                        "learning RPC returned multiple or trailing frames"
                    )
                response = decode_response(decoded[0])
                if not self._active():
                    return None
                return response
        except (EOFError, OSError, TimeoutError, LearningRpcCodecError):
            self.close()
            return None

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("learning RPC operation deadline expired")
        return remaining

    def _active(self) -> bool:
        if self._endpoint is None or time.monotonic() >= self._deadline:
            self._status_snapshot = None
            self.close()
            return False
        return True


class ReadOnlyLearningFacade:
    """Package-visible projection of one operation-local learning proxy."""

    __slots__ = ("__source",)

    def __init__(self, source: LearningRpcProxy) -> None:
        if type(source) is not LearningRpcProxy:
            raise TypeError("read-only learning facade requires LearningRpcProxy")
        self.__source = source

    def predict_page(self, features: FeatureVector) -> LearningPrediction:
        return self.__source.predict_page(features)

    def predict_links_batch(
        self,
        features: Iterable[FeatureVector],
    ) -> list[tuple[LearningPrediction, LearningPrediction]]:
        return self.__source.predict_links_batch(features)

    def status_lineage(self) -> LearningLineageSnapshot:
        return self.__source.status_lineage()


class FastFeedbackLeasePort:
    """Host-private capacity projection of the same underlying RPC proxy."""

    __slots__ = ("__source",)

    def __init__(self, source: LearningRpcProxy) -> None:
        if type(source) is not LearningRpcProxy:
            raise TypeError("fast-feedback lease port requires LearningRpcProxy")
        self.__source = source

    def reserve(self) -> int | None:
        return self.__source.reserve_fast_feedback()

    def cancel(self, reservation_token: int) -> bool:
        return self.__source.cancel_fast_feedback(reservation_token)


class _UnavailableLearning:
    """Immutable package-facing learning value for disabled operations."""

    __slots__ = ()

    def predict_page(self, features: FeatureVector) -> LearningPrediction:
        if type(features) is not FeatureVector:
            raise TypeError("page prediction features must be FeatureVector")
        return unavailable_prediction()

    def predict_links_batch(
        self,
        features: Iterable[FeatureVector],
    ) -> list[tuple[LearningPrediction, LearningPrediction]]:
        batch = _bounded_feature_batch(features)
        return list(unavailable_link_predictions(len(batch)))

    @staticmethod
    def status_lineage() -> LearningLineageSnapshot:
        return _UNAVAILABLE_LINEAGE


class _UnavailableFastFeedbackLeases:
    """Immutable host-private lease value for disabled operations."""

    __slots__ = ()

    @staticmethod
    def reserve() -> None:
        return None

    @staticmethod
    def cancel(reservation_token: int) -> bool:
        _reservation_token(reservation_token)
        return False


_UNAVAILABLE_LINEAGE = LearningLineageSnapshot()
UNAVAILABLE_LEARNING = _UnavailableLearning()
UNAVAILABLE_FAST_FEEDBACK_LEASES = _UnavailableFastFeedbackLeases()


_CURRENT_PROXY: ContextVar[LearningRpcProxy | None] = ContextVar(
    "aichiver_operation_learning_rpc_proxy",
    default=None,
)


@contextmanager
def bind_learning_proxy(proxy: LearningRpcProxy) -> Iterator[None]:
    if type(proxy) is not LearningRpcProxy:
        raise TypeError("bound learning proxy must be LearningRpcProxy")
    token = _CURRENT_PROXY.set(proxy)
    try:
        yield
    finally:
        _CURRENT_PROXY.reset(token)


def current_learning_proxy() -> LearningRpcProxy | None:
    return _CURRENT_PROXY.get()


def _bounded_feature_batch(
    value: Iterable[FeatureVector],
) -> tuple[FeatureVector, ...]:
    try:
        iterator = iter(value)
    except TypeError as exc:
        raise TypeError("link features must be iterable") from exc
    result: list[FeatureVector] = []
    for index, item in enumerate(iterator):
        if index >= LEARNING_RPC_BATCH_MAX_ITEMS:
            raise ValueError(
                f"link feature batch exceeds {LEARNING_RPC_BATCH_MAX_ITEMS} items"
            )
        if type(item) is not FeatureVector:
            raise TypeError("link feature batch items must be FeatureVector")
        result.append(item)
    return tuple(result)


def _reservation_token(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("reservation_token must be a positive int64")
    return value


__all__ = [
    "FastFeedbackLeasePort",
    "LearningRpcProxy",
    "ReadOnlyLearningFacade",
    "UNAVAILABLE_FAST_FEEDBACK_LEASES",
    "UNAVAILABLE_LEARNING",
    "bind_learning_proxy",
    "current_learning_proxy",
]
