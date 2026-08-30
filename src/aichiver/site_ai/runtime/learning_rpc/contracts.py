"""Typed, bounded contracts for operation-local learning RPC."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol, TypeAlias

from site_package_sdk import (
    FeatureVector,
    LearningLineageSnapshot,
    LearningPrediction,
)


LEARNING_RPC_VERSION = 1
LEARNING_RPC_FRAME_MAX_BYTES = 1 * 1024 * 1024
LEARNING_RPC_BATCH_MAX_ITEMS = 256
LEARNING_RPC_MAX_REQUESTS = 1_024
LEARNING_RPC_READ_CHUNK_BYTES = 64 * 1024

LearningRpcMethod: TypeAlias = Literal[
    "predict_page",
    "predict_links_batch",
    "status_lineage",
    "reserve_fast_feedback",
    "cancel_fast_feedback",
]
LinkPredictionPair: TypeAlias = tuple[LearningPrediction, LearningPrediction]


class LearningRpcCodecError(ValueError):
    """A learning RPC value or frame is malformed or exceeds a hard bound."""


class LearningPredictionHandler(Protocol):
    """Coordinator-owned read-only prediction/status surface."""

    def predict_page(
        self,
        features: FeatureVector,
        *,
        deadline: float,
    ) -> LearningPrediction: ...

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
        *,
        deadline: float,
    ) -> tuple[LinkPredictionPair, ...]: ...

    def status_lineage(self, *, deadline: float) -> LearningLineageSnapshot: ...


class FastFeedbackLeaseHandler(Protocol):
    """Host-private operation lease surface, never exposed by the SDK."""

    def reserve_fast_feedback(
        self,
        operation_owner: object,
        *,
        deadline: float,
    ) -> int | None: ...

    def commit_fast_feedback(
        self,
        operation_owner: object,
        reservation_tokens: tuple[int, ...],
        *,
        deadline: float | None = None,
    ) -> bool: ...

    def cancel_fast_feedback(
        self,
        operation_owner: object,
        reservation_token: int,
        *,
        deadline: float | None = None,
    ) -> bool: ...


class LearningRpcHandler(
    LearningPredictionHandler,
    FastFeedbackLeaseHandler,
    Protocol,
):
    """Parent-server composition of public reads and host-private leases."""


@dataclass(frozen=True, slots=True)
class PredictPageRequest:
    request_id: int
    features: FeatureVector

    def __post_init__(self) -> None:
        _request_id(self.request_id)
        if type(self.features) is not FeatureVector:
            raise TypeError("page prediction features must be FeatureVector")

    @property
    def method(self) -> LearningRpcMethod:
        return "predict_page"


@dataclass(frozen=True, slots=True)
class PredictLinksBatchRequest:
    request_id: int
    features: tuple[FeatureVector, ...]

    def __post_init__(self) -> None:
        _request_id(self.request_id)
        _feature_batch(self.features)

    @property
    def method(self) -> LearningRpcMethod:
        return "predict_links_batch"


@dataclass(frozen=True, slots=True)
class StatusLineageRequest:
    request_id: int

    def __post_init__(self) -> None:
        _request_id(self.request_id)

    @property
    def method(self) -> LearningRpcMethod:
        return "status_lineage"


@dataclass(frozen=True, slots=True)
class ReserveFastFeedbackRequest:
    request_id: int

    def __post_init__(self) -> None:
        _request_id(self.request_id)

    @property
    def method(self) -> LearningRpcMethod:
        return "reserve_fast_feedback"


@dataclass(frozen=True, slots=True)
class CancelFastFeedbackRequest:
    request_id: int
    reservation_token: int

    def __post_init__(self) -> None:
        _request_id(self.request_id)
        _reservation_token(self.reservation_token)

    @property
    def method(self) -> LearningRpcMethod:
        return "cancel_fast_feedback"


LearningRpcRequest: TypeAlias = (
    PredictPageRequest
    | PredictLinksBatchRequest
    | StatusLineageRequest
    | ReserveFastFeedbackRequest
    | CancelFastFeedbackRequest
)


@dataclass(frozen=True, slots=True)
class PredictPageResponse:
    request_id: int
    prediction: LearningPrediction

    def __post_init__(self) -> None:
        _request_id(self.request_id)
        if type(self.prediction) is not LearningPrediction:
            raise TypeError("page response prediction must be LearningPrediction")

    @property
    def method(self) -> LearningRpcMethod:
        return "predict_page"


@dataclass(frozen=True, slots=True)
class PredictLinksBatchResponse:
    request_id: int
    predictions: tuple[LinkPredictionPair, ...]

    def __post_init__(self) -> None:
        _request_id(self.request_id)
        if type(self.predictions) is not tuple:
            raise TypeError("link predictions must be a tuple")
        if len(self.predictions) > LEARNING_RPC_BATCH_MAX_ITEMS:
            raise ValueError("link prediction response exceeds the batch limit")
        for pair in self.predictions:
            if type(pair) is not tuple or len(pair) != 2:
                raise TypeError("each link prediction must be an exact pair")
            if any(type(item) is not LearningPrediction for item in pair):
                raise TypeError(
                    "link prediction pairs must contain LearningPrediction"
                )

    @property
    def method(self) -> LearningRpcMethod:
        return "predict_links_batch"


@dataclass(frozen=True, slots=True)
class StatusLineageResponse:
    request_id: int
    snapshot: LearningLineageSnapshot

    def __post_init__(self) -> None:
        _request_id(self.request_id)
        if type(self.snapshot) is not LearningLineageSnapshot:
            raise TypeError("status response must contain LearningLineageSnapshot")

    @property
    def method(self) -> LearningRpcMethod:
        return "status_lineage"


@dataclass(frozen=True, slots=True)
class ReserveFastFeedbackResponse:
    request_id: int
    reservation_token: int | None

    def __post_init__(self) -> None:
        _request_id(self.request_id)
        if self.reservation_token is not None:
            _reservation_token(self.reservation_token)

    @property
    def method(self) -> LearningRpcMethod:
        return "reserve_fast_feedback"


@dataclass(frozen=True, slots=True)
class CancelFastFeedbackResponse:
    request_id: int
    cancelled: bool

    def __post_init__(self) -> None:
        _request_id(self.request_id)
        if type(self.cancelled) is not bool:
            raise TypeError("cancelled must be a boolean")

    @property
    def method(self) -> LearningRpcMethod:
        return "cancel_fast_feedback"


LearningRpcResponse: TypeAlias = (
    PredictPageResponse
    | PredictLinksBatchResponse
    | StatusLineageResponse
    | ReserveFastFeedbackResponse
    | CancelFastFeedbackResponse
)


def unavailable_prediction() -> LearningPrediction:
    return LearningPrediction.unavailable()


def unavailable_link_predictions(count: int) -> tuple[LinkPredictionPair, ...]:
    _integer(
        count,
        "unavailable prediction count",
        minimum=0,
        maximum=LEARNING_RPC_BATCH_MAX_ITEMS,
    )
    return tuple(
        (unavailable_prediction(), unavailable_prediction()) for _index in range(count)
    )


def _request_id(value: object) -> int:
    return _integer(value, "learning request_id", minimum=1, maximum=2**63 - 1)


def _reservation_token(value: object) -> int:
    return _integer(
        value,
        "fast-feedback reservation_token",
        minimum=1,
        maximum=2**63 - 1,
    )


def _feature_batch(value: object) -> tuple[FeatureVector, ...]:
    if type(value) is not tuple:
        raise TypeError("learning feature batch must be a tuple")
    if len(value) > LEARNING_RPC_BATCH_MAX_ITEMS:
        raise ValueError(
            f"learning feature batch exceeds {LEARNING_RPC_BATCH_MAX_ITEMS} items"
        )
    for item in value:
        if type(item) is not FeatureVector:
            raise TypeError("learning feature batch items must be FeatureVector")
    return value


def _integer(
    value: object,
    label: str,
    *,
    minimum: int,
    maximum: int,
) -> int:
    if type(value) is not int:
        raise TypeError(f"{label} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{label} must be in {minimum}..{maximum}")
    return value


__all__ = [
    "LEARNING_RPC_BATCH_MAX_ITEMS",
    "LEARNING_RPC_FRAME_MAX_BYTES",
    "LEARNING_RPC_MAX_REQUESTS",
    "LEARNING_RPC_READ_CHUNK_BYTES",
    "LEARNING_RPC_VERSION",
    "FastFeedbackLeaseHandler",
    "LearningPredictionHandler",
    "LearningRpcHandler",
    "LearningRpcCodecError",
    "LearningRpcRequest",
    "LearningRpcResponse",
    "LinkPredictionPair",
    "CancelFastFeedbackRequest",
    "CancelFastFeedbackResponse",
    "PredictLinksBatchRequest",
    "PredictLinksBatchResponse",
    "PredictPageRequest",
    "PredictPageResponse",
    "ReserveFastFeedbackRequest",
    "ReserveFastFeedbackResponse",
    "StatusLineageRequest",
    "StatusLineageResponse",
    "unavailable_link_predictions",
    "unavailable_prediction",
]
