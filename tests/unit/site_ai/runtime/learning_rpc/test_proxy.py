from __future__ import annotations

import socket
import struct
from threading import Thread
import time

import pytest

import aichiver.site_ai.runtime.learning_rpc.proxy as proxy_module
from site_package_sdk import (
    FeatureVector,
    LearningFamilyLineage,
    LearningLineageSnapshot,
    LearningPrediction,
)

from aichiver.site_ai.runtime.learning_rpc.codec import (
    decode_request,
    encode_response,
    frame_payload,
)
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    CancelFastFeedbackRequest,
    CancelFastFeedbackResponse,
    LEARNING_RPC_BATCH_MAX_ITEMS,
    PredictLinksBatchResponse,
    PredictPageResponse,
    ReserveFastFeedbackRequest,
    ReserveFastFeedbackResponse,
    StatusLineageRequest,
    StatusLineageResponse,
)
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    FastFeedbackLeasePort,
    LearningRpcProxy,
    ReadOnlyLearningFacade,
    UNAVAILABLE_FAST_FEEDBACK_LEASES,
    UNAVAILABLE_LEARNING,
    bind_learning_proxy,
    current_learning_proxy,
)


_HEADER = struct.Struct("!I")


def _prediction() -> LearningPrediction:
    return LearningPrediction(
        expected_value=0.5,
        model_confidence=0.4,
        trust=0.5,
        model_lineage="lineage-1",
        feature_schema_version=4,
        calibration_contract="calibration-v1",
        served_update_counter=1,
    )


def _lineage_snapshot() -> LearningLineageSnapshot:
    return LearningLineageSnapshot(
        families=(
            LearningFamilyLineage(
                family="page_direct",
                model_lineage="lineage-1",
                feature_schema_version=4,
                calibration_contract="calibration-v1",
                served_update_counter=1,
            ),
        )
    )


def _read_exact(endpoint: socket.socket, length: int) -> bytes:
    result = bytearray()
    while len(result) < length:
        chunk = endpoint.recv(length - len(result))
        if not chunk:
            raise EOFError
        result.extend(chunk)
    return bytes(result)


def test_proxy_rejects_mismatched_response_id_as_unavailable() -> None:
    parent, child = socket.socketpair()
    proxy = LearningRpcProxy(child, deadline=time.monotonic() + 2)

    def serve_wrong_id() -> None:
        header = _read_exact(parent, _HEADER.size)
        (length,) = _HEADER.unpack(header)
        request = decode_request(_read_exact(parent, length))
        response = encode_response(
            PredictPageResponse(request.request_id + 1, _prediction())
        )
        parent.sendall(frame_payload(response))
        parent.close()

    thread = Thread(target=serve_wrong_id)
    thread.start()
    try:
        prediction = proxy.predict_page(FeatureVector((1,)))
    finally:
        proxy.close()
        thread.join(timeout=2)

    assert prediction == LearningPrediction.unavailable()
    assert not thread.is_alive()


@pytest.mark.parametrize(
    "method",
    ("predict_page", "predict_links_batch", "status", "reserve", "cancel"),
)
def test_proxy_discards_a_response_decoded_after_the_absolute_deadline(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    parent, child = socket.socketpair()
    proxy = LearningRpcProxy(child, deadline=time.monotonic() + 2)
    strict_decode = proxy_module.decode_response

    def decode_then_expire(payload: bytes) -> object:
        response = strict_decode(payload)
        proxy._deadline = 0.0
        return response

    monkeypatch.setattr(proxy_module, "decode_response", decode_then_expire)

    def serve_once() -> None:
        header = _read_exact(parent, _HEADER.size)
        (length,) = _HEADER.unpack(header)
        request = decode_request(_read_exact(parent, length))
        if method == "predict_page":
            response = PredictPageResponse(request.request_id, _prediction())
        elif method == "predict_links_batch":
            response = PredictLinksBatchResponse(
                request.request_id,
                ((_prediction(), _prediction()),),
            )
        elif method == "status":
            response = StatusLineageResponse(
                request.request_id,
                _lineage_snapshot(),
            )
        elif method == "reserve":
            response = ReserveFastFeedbackResponse(request.request_id, 17)
        else:
            response = CancelFastFeedbackResponse(request.request_id, True)
        parent.sendall(frame_payload(encode_response(response)))
        parent.close()

    thread = Thread(target=serve_once)
    thread.start()
    try:
        if method == "predict_page":
            assert proxy.predict_page(FeatureVector((1,))) == (
                LearningPrediction.unavailable()
            )
        elif method == "predict_links_batch":
            assert proxy.predict_links_batch((FeatureVector((1,)),)) == [
                (
                    LearningPrediction.unavailable(),
                    LearningPrediction.unavailable(),
                )
            ]
        elif method == "status":
            assert proxy.status_lineage() == LearningLineageSnapshot()
            assert proxy._status_snapshot is None
        elif method == "reserve":
            assert proxy.reserve_fast_feedback() is None
        else:
            assert proxy.cancel_fast_feedback(17) is False
    finally:
        proxy.close()
        thread.join(timeout=2)

    assert not thread.is_alive()


def test_closed_or_expired_transport_is_a_stable_unavailable_proxy() -> None:
    parent, child = socket.socketpair()
    parent.close()
    proxy = LearningRpcProxy(child, deadline=time.monotonic() + 1)
    assert proxy.predict_page(FeatureVector(())) == LearningPrediction.unavailable()
    assert proxy.status_lineage() == LearningLineageSnapshot()

    expired = LearningRpcProxy(None, deadline=0.0)
    assert expired.predict_links_batch((FeatureVector((1,)),))[0] == (
        LearningPrediction.unavailable(),
        LearningPrediction.unavailable(),
    )


def test_proxy_validates_batch_items_before_transport() -> None:
    proxy = LearningRpcProxy(None, deadline=0.0)
    with pytest.raises(TypeError, match="FeatureVector"):
        proxy.predict_links_batch((object(),))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="exceeds"):
        proxy.predict_links_batch(
            FeatureVector((index,))
            for index in range(LEARNING_RPC_BATCH_MAX_ITEMS + 1)
        )


def test_proxy_freezes_one_status_snapshot_for_the_operation() -> None:
    parent, child = socket.socketpair()
    proxy = LearningRpcProxy(child, deadline=time.monotonic() + 2)
    requests: list[object] = []

    def serve_once() -> None:
        header = _read_exact(parent, _HEADER.size)
        (length,) = _HEADER.unpack(header)
        request = decode_request(_read_exact(parent, length))
        requests.append(request)
        response = encode_response(
            StatusLineageResponse(
                request.request_id,
                LearningLineageSnapshot(),
            )
        )
        parent.sendall(frame_payload(response))
        parent.settimeout(1)
        assert parent.recv(1) == b""
        parent.close()

    thread = Thread(target=serve_once)
    thread.start()
    try:
        first = proxy.status_lineage()
        second = proxy.status_lineage()
        assert second is first
    finally:
        proxy.close()
        thread.join(timeout=2)

    assert len(requests) == 1
    assert type(requests[0]) is StatusLineageRequest
    assert not thread.is_alive()


def test_frozen_status_snapshot_is_not_returned_after_operation_deadline() -> None:
    parent, child = socket.socketpair()
    proxy = LearningRpcProxy(child, deadline=time.monotonic() + 2)
    snapshot = _lineage_snapshot()

    def serve_once() -> None:
        header = _read_exact(parent, _HEADER.size)
        (length,) = _HEADER.unpack(header)
        request = decode_request(_read_exact(parent, length))
        parent.sendall(
            frame_payload(
                encode_response(
                    StatusLineageResponse(request.request_id, snapshot)
                )
            )
        )
        parent.close()

    thread = Thread(target=serve_once)
    thread.start()
    try:
        assert proxy.status_lineage() == snapshot
        proxy._deadline = 0.0
        assert proxy.status_lineage() == LearningLineageSnapshot()
        assert proxy._status_snapshot is None
    finally:
        proxy.close()
        thread.join(timeout=2)

    assert not thread.is_alive()


def test_private_proxy_reserves_and_cancels_one_positive_int64_token() -> None:
    parent, child = socket.socketpair()
    proxy = LearningRpcProxy(child, deadline=time.monotonic() + 2)
    requests: list[object] = []

    def serve() -> None:
        for response_type in (
            ReserveFastFeedbackResponse,
            CancelFastFeedbackResponse,
        ):
            header = _read_exact(parent, _HEADER.size)
            (length,) = _HEADER.unpack(header)
            request = decode_request(_read_exact(parent, length))
            requests.append(request)
            response = (
                response_type(request.request_id, 2**63 - 1)
                if response_type is ReserveFastFeedbackResponse
                else response_type(request.request_id, True)
            )
            parent.sendall(frame_payload(encode_response(response)))
        parent.close()

    thread = Thread(target=serve)
    thread.start()
    try:
        token = proxy.reserve_fast_feedback()
        assert token == 2**63 - 1
        assert proxy.cancel_fast_feedback(token) is True
    finally:
        proxy.close()
        thread.join(timeout=2)

    assert type(requests[0]) is ReserveFastFeedbackRequest
    assert type(requests[1]) is CancelFastFeedbackRequest
    assert requests[1].reservation_token == 2**63 - 1


def test_private_proxy_fail_open_and_token_validation() -> None:
    proxy = LearningRpcProxy(None, deadline=0.0)
    assert proxy.reserve_fast_feedback() is None
    assert proxy.cancel_fast_feedback(1) is False
    with pytest.raises(ValueError, match="positive int64"):
        proxy.cancel_fast_feedback(0)
    with pytest.raises(ValueError, match="positive int64"):
        proxy.cancel_fast_feedback(True)


def test_operation_proxy_is_split_into_disjoint_public_and_private_surfaces() -> None:
    proxy = LearningRpcProxy(None, deadline=0.0)
    learning = ReadOnlyLearningFacade(proxy)
    leases = FastFeedbackLeasePort(proxy)

    assert learning.status_lineage() == LearningLineageSnapshot()
    assert not hasattr(learning, "reserve")
    assert not hasattr(learning, "cancel")
    assert not hasattr(learning, "reserve_fast_feedback")
    assert not hasattr(learning, "cancel_fast_feedback")
    assert leases.reserve() is None
    assert leases.cancel(1) is False


def test_operation_binding_is_scoped_and_defaults_to_unavailable() -> None:
    proxy = LearningRpcProxy(None, deadline=0.0)
    assert current_learning_proxy() is None
    with bind_learning_proxy(proxy):
        assert current_learning_proxy() is proxy
    assert current_learning_proxy() is None


def test_disabled_learning_uses_immutable_neutral_singletons() -> None:
    features = (FeatureVector((1,)), FeatureVector((2,)))

    assert (
        UNAVAILABLE_LEARNING.predict_page(features[0])
        == LearningPrediction.unavailable()
    )
    assert UNAVAILABLE_LEARNING.predict_links_batch(features) == [
        (LearningPrediction.unavailable(), LearningPrediction.unavailable()),
        (LearningPrediction.unavailable(), LearningPrediction.unavailable()),
    ]
    assert UNAVAILABLE_LEARNING.status_lineage() == LearningLineageSnapshot()
    assert UNAVAILABLE_FAST_FEEDBACK_LEASES.reserve() is None
    assert UNAVAILABLE_FAST_FEEDBACK_LEASES.cancel(1) is False
    with pytest.raises(AttributeError):
        UNAVAILABLE_LEARNING.state = "mutable"  # type: ignore[attr-defined]
