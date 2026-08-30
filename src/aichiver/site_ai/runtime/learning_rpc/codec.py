"""Strict JSON and length-prefixed codecs for bounded learning RPC."""

from __future__ import annotations

import json
import struct

from site_package_sdk import (
    FeatureVector,
    KeywordMatcherSnapshot,
    LearningDecisionPolicy,
    LearningFamilyLineage,
    LearningLineageSnapshot,
    LearningPrediction,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    CancelFastFeedbackRequest,
    CancelFastFeedbackResponse,
    LEARNING_RPC_BATCH_MAX_ITEMS,
    LEARNING_RPC_FRAME_MAX_BYTES,
    LEARNING_RPC_VERSION,
    LearningRpcCodecError,
    LearningRpcRequest,
    LearningRpcResponse,
    PredictLinksBatchRequest,
    PredictLinksBatchResponse,
    PredictPageRequest,
    PredictPageResponse,
    ReserveFastFeedbackRequest,
    ReserveFastFeedbackResponse,
    StatusLineageRequest,
    StatusLineageResponse,
)
from aichiver.site_ai.runtime.limits import require_positive_int32
from aichiver.strict_json import strict_json_loads


_FRAME_HEADER = struct.Struct("!I")
_PREDICTION_KEYS = {
    "expected_value",
    "model_confidence",
    "trust",
    "model_lineage",
    "feature_schema_version",
    "calibration_contract",
    "served_update_counter",
}
_LINEAGE_KEYS = {
    "family",
    "model_lineage",
    "feature_schema_version",
    "calibration_contract",
    "served_update_counter",
}
_DECISION_POLICY_KEYS = {
    "mode",
    "aggregate_top_k",
    "aggregate_power",
    "admission_threshold",
    "admission_floor",
    "cold_exploration",
    "mature_exploration",
    "uniform_exploration_probability",
    "feedback_capacity",
}
_KEYWORD_MATCHER_KEYS = {
    "version",
    "primary_terms",
    "approved_terms",
    "negative_terms",
}


def encode_request(
    request: LearningRpcRequest,
    *,
    maximum: int = LEARNING_RPC_FRAME_MAX_BYTES,
) -> bytes:
    if type(request) is PredictPageRequest:
        payload: dict[str, object] = {
            "features": _encode_features(request.features)
        }
    elif type(request) is PredictLinksBatchRequest:
        payload = {
            "features": [_encode_features(item) for item in request.features]
        }
    elif type(request) is StatusLineageRequest:
        payload = {}
    elif type(request) is ReserveFastFeedbackRequest:
        payload = {}
    elif type(request) is CancelFastFeedbackRequest:
        payload = {"reservation_token": request.reservation_token}
    else:
        raise TypeError("unsupported learning RPC request")
    return _encode_json(
        {
            "version": LEARNING_RPC_VERSION,
            "request_id": request.request_id,
            "method": request.method,
            "payload": payload,
        },
        maximum=maximum,
        label="request",
    )


def decode_request(payload: bytes) -> LearningRpcRequest:
    value = _exact_dict(
        _decode_json(payload, label="request"),
        {"version", "request_id", "method", "payload"},
        "learning request",
    )
    _version(value["version"])
    request_id = _request_id(value["request_id"])
    method = value["method"]
    if method == "predict_page":
        body = _exact_dict(value["payload"], {"features"}, "predict_page payload")
        return PredictPageRequest(request_id, _decode_features(body["features"]))
    if method == "predict_links_batch":
        body = _exact_dict(
            value["payload"],
            {"features"},
            "predict_links_batch payload",
        )
        raw_items = body["features"]
        if type(raw_items) is not list:
            raise LearningRpcCodecError("link feature batch must be an array")
        if len(raw_items) > LEARNING_RPC_BATCH_MAX_ITEMS:
            raise LearningRpcCodecError("link feature batch exceeds its item limit")
        return PredictLinksBatchRequest(
            request_id,
            tuple(_decode_features(item) for item in raw_items),
        )
    if method == "status_lineage":
        _exact_dict(value["payload"], set(), "status_lineage payload")
        return StatusLineageRequest(request_id)
    if method == "reserve_fast_feedback":
        _exact_dict(
            value["payload"],
            set(),
            "reserve_fast_feedback payload",
        )
        return ReserveFastFeedbackRequest(request_id)
    if method == "cancel_fast_feedback":
        body = _exact_dict(
            value["payload"],
            {"reservation_token"},
            "cancel_fast_feedback payload",
        )
        return CancelFastFeedbackRequest(
            request_id,
            _positive_int64(
                body["reservation_token"],
                "reservation_token",
            ),
        )
    raise LearningRpcCodecError("unsupported learning RPC method")


def encode_response(
    response: LearningRpcResponse,
    *,
    maximum: int = LEARNING_RPC_FRAME_MAX_BYTES,
) -> bytes:
    if type(response) is PredictPageResponse:
        payload: dict[str, object] = {
            "prediction": _encode_prediction(response.prediction)
        }
    elif type(response) is PredictLinksBatchResponse:
        payload = {
            "predictions": [
                {
                    "direct": _encode_prediction(pair[0]),
                    "one_hop": _encode_prediction(pair[1]),
                }
                for pair in response.predictions
            ]
        }
    elif type(response) is StatusLineageResponse:
        payload = {
            "families": [
                _encode_family_lineage(item) for item in response.snapshot.families
            ],
            "decision_policy": (
                None
                if response.snapshot.decision_policy is None
                else _encode_decision_policy(response.snapshot.decision_policy)
            ),
            "keyword_matcher": (
                None
                if response.snapshot.keyword_matcher is None
                else _encode_keyword_matcher(response.snapshot.keyword_matcher)
            ),
        }
    elif type(response) is ReserveFastFeedbackResponse:
        payload = {"reservation_token": response.reservation_token}
    elif type(response) is CancelFastFeedbackResponse:
        payload = {"cancelled": response.cancelled}
    else:
        raise TypeError("unsupported learning RPC response")
    return _encode_json(
        {
            "version": LEARNING_RPC_VERSION,
            "request_id": response.request_id,
            "method": response.method,
            "payload": payload,
        },
        maximum=maximum,
        label="response",
    )


def decode_response(payload: bytes) -> LearningRpcResponse:
    value = _exact_dict(
        _decode_json(payload, label="response"),
        {"version", "request_id", "method", "payload"},
        "learning response",
    )
    _version(value["version"])
    request_id = _request_id(value["request_id"])
    method = value["method"]
    if method == "predict_page":
        body = _exact_dict(
            value["payload"],
            {"prediction"},
            "predict_page response",
        )
        return PredictPageResponse(
            request_id,
            _decode_prediction(body["prediction"]),
        )
    if method == "predict_links_batch":
        body = _exact_dict(
            value["payload"],
            {"predictions"},
            "predict_links_batch response",
        )
        raw_items = body["predictions"]
        if type(raw_items) is not list:
            raise LearningRpcCodecError("link predictions must be an array")
        if len(raw_items) > LEARNING_RPC_BATCH_MAX_ITEMS:
            raise LearningRpcCodecError("link predictions exceed the item limit")
        predictions = []
        for raw_item in raw_items:
            item = _exact_dict(
                raw_item,
                {"direct", "one_hop"},
                "link prediction",
            )
            predictions.append(
                (
                    _decode_prediction(item["direct"]),
                    _decode_prediction(item["one_hop"]),
                )
            )
        return PredictLinksBatchResponse(request_id, tuple(predictions))
    if method == "status_lineage":
        body = _exact_dict(
            value["payload"],
            {
                "families",
                "decision_policy",
                "keyword_matcher",
            },
            "status_lineage response",
        )
        raw_families = body["families"]
        if type(raw_families) is not list or len(raw_families) > 3:
            raise LearningRpcCodecError("lineage families have an invalid shape")
        return StatusLineageResponse(
            request_id,
            LearningLineageSnapshot(
                tuple(_decode_family_lineage(item) for item in raw_families),
                decision_policy=(
                    None
                    if body["decision_policy"] is None
                    else _decode_decision_policy(body["decision_policy"])
                ),
                keyword_matcher=(
                    None
                    if body["keyword_matcher"] is None
                    else _decode_keyword_matcher(body["keyword_matcher"])
                ),
            ),
        )
    if method == "reserve_fast_feedback":
        body = _exact_dict(
            value["payload"],
            {"reservation_token"},
            "reserve_fast_feedback response",
        )
        token = body["reservation_token"]
        return ReserveFastFeedbackResponse(
            request_id,
            None
            if token is None
            else _positive_int64(token, "reservation_token"),
        )
    if method == "cancel_fast_feedback":
        body = _exact_dict(
            value["payload"],
            {"cancelled"},
            "cancel_fast_feedback response",
        )
        return CancelFastFeedbackResponse(
            request_id,
            _boolean(body["cancelled"], "cancelled"),
        )
    raise LearningRpcCodecError("unsupported learning RPC response method")


def frame_payload(
    payload: bytes,
    *,
    maximum: int = LEARNING_RPC_FRAME_MAX_BYTES,
) -> bytes:
    limit = _learning_frame_limit(maximum)
    if type(payload) is not bytes:
        raise TypeError("learning frame payload must be bytes")
    if len(payload) > limit:
        raise LearningRpcCodecError(
            f"learning frame exceeds {limit} bytes"
        )
    return _FRAME_HEADER.pack(len(payload)) + payload


class FrameBuffer:
    """Incrementally decode any number of bounded length-prefixed frames."""

    __slots__ = ("_buffer", "_expected", "_maximum")

    def __init__(self, maximum: int = LEARNING_RPC_FRAME_MAX_BYTES) -> None:
        self._maximum = _learning_frame_limit(maximum)
        self._buffer = bytearray()
        self._expected: int | None = None

    @property
    def incomplete(self) -> bool:
        return bool(self._buffer) or self._expected is not None

    def feed(self, data: bytes) -> tuple[bytes, ...]:
        if type(data) is not bytes:
            raise TypeError("learning frame data must be bytes")
        self._buffer.extend(data)
        frames: list[bytes] = []
        while True:
            if self._expected is None:
                if len(self._buffer) < _FRAME_HEADER.size:
                    break
                header = bytes(self._buffer[: _FRAME_HEADER.size])
                del self._buffer[: _FRAME_HEADER.size]
                (length,) = _FRAME_HEADER.unpack(header)
                if length > self._maximum:
                    raise LearningRpcCodecError(
                        f"learning frame exceeds {self._maximum} bytes"
                    )
                self._expected = length
            expected = self._expected
            if expected is None or len(self._buffer) < expected:
                break
            frames.append(bytes(self._buffer[:expected]))
            del self._buffer[:expected]
            self._expected = None
        if len(self._buffer) > self._maximum:
            raise LearningRpcCodecError("learning frame buffer exceeded its limit")
        return tuple(frames)

    def finish(self) -> None:
        if self.incomplete:
            raise EOFError("learning frame ended early")


def _encode_features(value: FeatureVector) -> dict[str, object]:
    if type(value) is not FeatureVector:
        raise TypeError("learning features must be FeatureVector")
    return {"indices": list(value.indices)}


def _decode_features(value: object) -> FeatureVector:
    item = _exact_dict(value, {"indices"}, "feature vector")
    indices = item["indices"]
    if type(indices) is not list:
        raise LearningRpcCodecError("feature indices must be an array")
    if len(indices) > FeatureVector.MAX_INDICES:
        raise LearningRpcCodecError("feature vector exceeds its index limit")
    try:
        return FeatureVector(tuple(indices))
    except (TypeError, ValueError) as exc:
        raise LearningRpcCodecError("feature vector is invalid") from exc


def _encode_prediction(value: LearningPrediction) -> dict[str, object]:
    if type(value) is not LearningPrediction:
        raise TypeError("prediction must be LearningPrediction")
    return {
        "expected_value": value.expected_value,
        "model_confidence": value.model_confidence,
        "trust": value.trust,
        "model_lineage": value.model_lineage,
        "feature_schema_version": value.feature_schema_version,
        "calibration_contract": value.calibration_contract,
        "served_update_counter": value.served_update_counter,
    }


def _decode_prediction(value: object) -> LearningPrediction:
    item = _exact_dict(value, _PREDICTION_KEYS, "learning prediction")
    try:
        return LearningPrediction(
            expected_value=item["expected_value"],  # type: ignore[arg-type]
            model_confidence=item["model_confidence"],  # type: ignore[arg-type]
            trust=item["trust"],  # type: ignore[arg-type]
            model_lineage=item["model_lineage"],  # type: ignore[arg-type]
            feature_schema_version=item["feature_schema_version"],  # type: ignore[arg-type]
            calibration_contract=item["calibration_contract"],  # type: ignore[arg-type]
            served_update_counter=item["served_update_counter"],  # type: ignore[arg-type]
        )
    except (TypeError, ValueError) as exc:
        raise LearningRpcCodecError("learning prediction is invalid") from exc


def _encode_family_lineage(value: LearningFamilyLineage) -> dict[str, object]:
    if type(value) is not LearningFamilyLineage:
        raise TypeError("lineage item must be LearningFamilyLineage")
    return {
        "family": value.family,
        "model_lineage": value.model_lineage,
        "feature_schema_version": value.feature_schema_version,
        "calibration_contract": value.calibration_contract,
        "served_update_counter": value.served_update_counter,
    }


def _decode_family_lineage(value: object) -> LearningFamilyLineage:
    item = _exact_dict(value, _LINEAGE_KEYS, "lineage family")
    try:
        return LearningFamilyLineage(
            family=item["family"],  # type: ignore[arg-type]
            model_lineage=item["model_lineage"],  # type: ignore[arg-type]
            feature_schema_version=item["feature_schema_version"],  # type: ignore[arg-type]
            calibration_contract=item["calibration_contract"],  # type: ignore[arg-type]
            served_update_counter=item["served_update_counter"],  # type: ignore[arg-type]
        )
    except (TypeError, ValueError) as exc:
        raise LearningRpcCodecError("lineage family is invalid") from exc


def _encode_decision_policy(
    value: LearningDecisionPolicy,
) -> dict[str, object]:
    if type(value) is not LearningDecisionPolicy:
        raise TypeError("decision policy must be LearningDecisionPolicy")
    return {
        "mode": value.mode,
        "aggregate_top_k": value.aggregate_top_k,
        "aggregate_power": value.aggregate_power,
        "admission_threshold": value.admission_threshold,
        "admission_floor": value.admission_floor,
        "cold_exploration": value.cold_exploration,
        "mature_exploration": value.mature_exploration,
        "uniform_exploration_probability": (
            value.uniform_exploration_probability
        ),
        "feedback_capacity": value.feedback_capacity,
    }


def _decode_decision_policy(value: object) -> LearningDecisionPolicy:
    item = _exact_dict(value, _DECISION_POLICY_KEYS, "decision policy")
    try:
        return LearningDecisionPolicy(
            mode=item["mode"],  # type: ignore[arg-type]
            aggregate_top_k=item["aggregate_top_k"],  # type: ignore[arg-type]
            aggregate_power=item["aggregate_power"],  # type: ignore[arg-type]
            admission_threshold=item["admission_threshold"],  # type: ignore[arg-type]
            admission_floor=item["admission_floor"],  # type: ignore[arg-type]
            cold_exploration=item["cold_exploration"],  # type: ignore[arg-type]
            mature_exploration=item["mature_exploration"],  # type: ignore[arg-type]
            uniform_exploration_probability=(
                item["uniform_exploration_probability"]  # type: ignore[arg-type]
            ),
            feedback_capacity=item["feedback_capacity"],  # type: ignore[arg-type]
        )
    except (TypeError, ValueError) as exc:
        raise LearningRpcCodecError("decision policy is invalid") from exc


def _encode_keyword_matcher(
    value: KeywordMatcherSnapshot,
) -> dict[str, object]:
    if type(value) is not KeywordMatcherSnapshot:
        raise TypeError("keyword matcher must be KeywordMatcherSnapshot")
    return {
        "version": value.version,
        "primary_terms": list(value.primary_terms),
        "approved_terms": list(value.approved_terms),
        "negative_terms": list(value.negative_terms),
    }


def _decode_keyword_matcher(value: object) -> KeywordMatcherSnapshot:
    item = _exact_dict(value, _KEYWORD_MATCHER_KEYS, "keyword matcher")
    term_fields: dict[str, tuple[str, ...]] = {}
    for field in ("primary_terms", "approved_terms", "negative_terms"):
        raw_terms = item[field]
        if type(raw_terms) is not list or any(
            type(term) is not str for term in raw_terms
        ):
            raise LearningRpcCodecError(
                f"keyword matcher {field} must be an array of strings"
            )
        term_fields[field] = tuple(raw_terms)
    try:
        return KeywordMatcherSnapshot(
            version=item["version"],  # type: ignore[arg-type]
            primary_terms=term_fields["primary_terms"],
            approved_terms=term_fields["approved_terms"],
            negative_terms=term_fields["negative_terms"],
        )
    except (TypeError, ValueError) as exc:
        raise LearningRpcCodecError("keyword matcher is invalid") from exc


def _encode_json(value: object, *, maximum: int, label: str) -> bytes:
    limit = _learning_frame_limit(maximum)
    try:
        payload = json.dumps(
            value,
            ensure_ascii=True,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("ascii")
    except (TypeError, ValueError, RecursionError) as exc:
        raise LearningRpcCodecError(
            f"learning {label} is not strict JSON"
        ) from exc
    if len(payload) > limit:
        raise LearningRpcCodecError(
            f"learning {label} exceeds {limit} bytes"
        )
    return payload


def _decode_json(payload: bytes, *, label: str) -> object:
    if type(payload) is not bytes:
        raise TypeError("learning JSON payload must be bytes")
    if len(payload) > LEARNING_RPC_FRAME_MAX_BYTES:
        raise LearningRpcCodecError(
            f"learning {label} exceeds {LEARNING_RPC_FRAME_MAX_BYTES} bytes"
        )
    try:
        return strict_json_loads(payload)
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        ValueError,
        RecursionError,
    ) as exc:
        raise LearningRpcCodecError(
            f"learning {label} is invalid strict JSON"
        ) from exc


def _exact_dict(value: object, keys: set[str], label: str) -> dict[str, object]:
    if type(value) is not dict or set(value) != keys:
        raise LearningRpcCodecError(
            f"{label} must contain exactly {', '.join(sorted(keys))}"
        )
    if not all(type(key) is str for key in value):
        raise LearningRpcCodecError(f"{label} keys must be strings")
    return value


def _version(value: object) -> None:
    if type(value) is not int or value != LEARNING_RPC_VERSION:
        raise LearningRpcCodecError(
            f"learning RPC version must be {LEARNING_RPC_VERSION}"
        )


def _request_id(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise LearningRpcCodecError("learning request_id is invalid")
    return value


def _positive_int64(value: object, label: str) -> int:
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise LearningRpcCodecError(f"{label} must be a positive int64")
    return value


def _boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise LearningRpcCodecError(f"{label} must be a boolean")
    return value


def _learning_frame_limit(value: object) -> int:
    try:
        return require_positive_int32(value, "learning frame limit")
    except (TypeError, ValueError):
        raise ValueError("learning frame limit must be a positive int32") from None


__all__ = [
    "FrameBuffer",
    "decode_request",
    "decode_response",
    "encode_request",
    "encode_response",
    "frame_payload",
]
