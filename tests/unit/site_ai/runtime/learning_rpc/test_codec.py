from __future__ import annotations

import json
import struct

import pytest

from site_package_sdk import (
    FeatureVector,
    LearningDecisionPolicy,
    LearningFamilyLineage,
    LearningLineageSnapshot,
    LearningPrediction,
)

from aichiver.keyword_matcher import KeywordMatcherSnapshot
from aichiver.site_ai.runtime.learning_rpc.codec import (
    FrameBuffer,
    decode_request,
    decode_response,
    encode_request,
    encode_response,
    frame_payload,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    CancelFastFeedbackRequest,
    CancelFastFeedbackResponse,
    LEARNING_RPC_BATCH_MAX_ITEMS,
    LEARNING_RPC_FRAME_MAX_BYTES,
    LearningRpcCodecError,
    PredictLinksBatchRequest,
    PredictLinksBatchResponse,
    PredictPageRequest,
    PredictPageResponse,
    ReserveFastFeedbackRequest,
    ReserveFastFeedbackResponse,
    StatusLineageRequest,
    StatusLineageResponse,
)


def _policy() -> LearningDecisionPolicy:
    return LearningDecisionPolicy(
        mode="training",
        aggregate_top_k=8,
        aggregate_power=4.0,
        admission_threshold=0.6,
        admission_floor=0.2,
        cold_exploration=0.9,
        mature_exploration=0.02,
        uniform_exploration_probability=0.1,
        feedback_capacity=256,
    )


def _prediction(value: float = 0.75) -> LearningPrediction:
    return LearningPrediction(
        expected_value=value,
        model_confidence=0.625,
        trust=0.5,
        model_lineage="lineage-1",
        feature_schema_version=4,
        calibration_contract="calibration-v1",
        served_update_counter=9,
    )


def test_all_learning_requests_have_one_strict_round_trip() -> None:
    requests = (
        PredictPageRequest(1, FeatureVector((1, 7))),
        PredictLinksBatchRequest(
            2,
            (FeatureVector((2,)), FeatureVector(())),
        ),
        StatusLineageRequest(3),
        ReserveFastFeedbackRequest(4),
        CancelFastFeedbackRequest(5, 2**63 - 1),
    )
    for request in requests:
        assert decode_request(encode_request(request)) == request


def test_all_learning_responses_have_one_strict_round_trip() -> None:
    prediction = _prediction()
    responses = (
        PredictPageResponse(1, prediction),
        PredictLinksBatchResponse(
            2,
            ((prediction, LearningPrediction.unavailable()),),
        ),
        StatusLineageResponse(
            3,
            LearningLineageSnapshot(
                (
                    LearningFamilyLineage(
                        family="page_direct",
                        model_lineage="lineage-1",
                        feature_schema_version=4,
                        calibration_contract="calibration-v1",
                        served_update_counter=9,
                    ),
                ),
                decision_policy=_policy(),
                keyword_matcher=KeywordMatcherSnapshot(
                    version="topic-keywords-v1-test",
                    primary_terms=("river",),
                    approved_terms=("flood plain",),
                    negative_terms=("casino",),
                ),
            ),
        ),
        ReserveFastFeedbackResponse(4, 2**63 - 1),
        ReserveFastFeedbackResponse(5, None),
        CancelFastFeedbackResponse(6, True),
    )
    for response in responses:
        assert decode_response(encode_response(response)) == response


@pytest.mark.parametrize(
    "payload",
    (
        b'{"version":1,"version":1,"request_id":1,"method":"status_lineage","payload":{}}',
        b'{"version":1,"request_id":true,"method":"status_lineage","payload":{}}',
        b'{"version":1,"request_id":1,"method":"status_lineage","payload":{},"extra":null}',
        b'{"version":1,"request_id":1,"method":"predict_page","payload":{"features":{"indices":[2,1]}}}',
        b'{"version":1,"request_id":1,"method":"predict_page","payload":{"features":{"indices":[NaN]}}}',
        b'{"version":1,"request_id":1,"method":"cancel_fast_feedback","payload":{"reservation_token":true}}',
        b'{"version":1,"request_id":1,"method":"cancel_fast_feedback","payload":{"reservation_token":0}}',
    ),
)
def test_request_codec_rejects_duplicate_extra_bool_unsorted_and_nonfinite(
    payload: bytes,
) -> None:
    with pytest.raises(LearningRpcCodecError):
        decode_request(payload)


def test_request_codec_enforces_item_index_and_byte_limits() -> None:
    too_many = {
        "version": 1,
        "request_id": 1,
        "method": "predict_links_batch",
        "payload": {
            "features": [
                {"indices": []}
                for _index in range(LEARNING_RPC_BATCH_MAX_ITEMS + 1)
            ]
        },
    }
    with pytest.raises(LearningRpcCodecError, match="item limit"):
        decode_request(json.dumps(too_many).encode("ascii"))

    with pytest.raises(LearningRpcCodecError, match="exceeds"):
        encode_request(
            PredictPageRequest(1, FeatureVector(tuple(range(200)))),
            maximum=32,
        )
    with pytest.raises(LearningRpcCodecError, match="frame exceeds"):
        frame_payload(b"x" * 33, maximum=32)


def test_response_codec_rejects_incomplete_prediction_metadata() -> None:
    value = json.loads(encode_response(PredictPageResponse(1, _prediction())))
    value["payload"]["prediction"]["model_lineage"] = None
    with pytest.raises(LearningRpcCodecError, match="prediction"):
        decode_response(json.dumps(value).encode("ascii"))

    status = json.loads(
        encode_response(StatusLineageResponse(2, LearningLineageSnapshot()))
    )
    status["payload"]["unexpected"] = False
    with pytest.raises(LearningRpcCodecError, match="exactly"):
        decode_response(json.dumps(status).encode("ascii"))

    status = json.loads(
        encode_response(
            StatusLineageResponse(
                2,
                LearningLineageSnapshot(decision_policy=_policy()),
            )
        )
    )
    status["payload"]["decision_policy"]["mode"] = "unknown"
    with pytest.raises(LearningRpcCodecError, match="decision policy"):
        decode_response(json.dumps(status).encode("ascii"))

    status = json.loads(
        encode_response(StatusLineageResponse(2, LearningLineageSnapshot()))
    )
    status["payload"]["keyword_matcher"] = {
        "version": "topic-keywords-v1-test",
        "primary_terms": [],
        "approved_terms": [42],
        "negative_terms": [],
    }
    with pytest.raises(LearningRpcCodecError, match="keyword matcher"):
        decode_response(json.dumps(status).encode("ascii"))


@pytest.mark.parametrize("token", (True, 0, -1, 2**63, 1.0, "1"))
def test_reservation_response_requires_null_or_positive_int64(token: object) -> None:
    value = {
        "version": 1,
        "request_id": 1,
        "method": "reserve_fast_feedback",
        "payload": {"reservation_token": token},
    }
    with pytest.raises(LearningRpcCodecError, match="positive int64"):
        decode_response(json.dumps(value).encode("ascii"))


def test_cancel_response_requires_exact_boolean() -> None:
    value = {
        "version": 1,
        "request_id": 1,
        "method": "cancel_fast_feedback",
        "payload": {"cancelled": 1},
    }
    with pytest.raises(LearningRpcCodecError, match="boolean"):
        decode_response(json.dumps(value).encode("ascii"))


def test_incremental_frame_buffer_rejects_oversize_and_truncation() -> None:
    payload = b'{"ok":true}'
    framed = frame_payload(payload)
    decoder = FrameBuffer()
    assert decoder.feed(framed[:2]) == ()
    assert decoder.feed(framed[2:7]) == ()
    assert decoder.feed(framed[7:]) == (payload,)
    decoder.finish()

    truncated = FrameBuffer()
    truncated.feed(framed[:-1])
    with pytest.raises(EOFError):
        truncated.finish()

    oversized = FrameBuffer(maximum=8)
    with pytest.raises(LearningRpcCodecError, match="exceeds"):
        oversized.feed(struct.pack("!I", 9))


def test_protocol_hard_frame_limit_is_bounded() -> None:
    assert 0 < LEARNING_RPC_FRAME_MAX_BYTES <= 2**20
