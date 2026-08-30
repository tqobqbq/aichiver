from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import time

import pytest

from site_package_sdk import (
    FeatureVector,
    LearningDecisionPolicy,
    LearningFamilyLineage,
    LearningLineageSnapshot,
    LearningPrediction,
)
from aichiver.site_ai.extensions.fast_feedback import BoundedFastFeedbackLane
from aichiver.site_ai.runtime.learning_rpc.contracts import (
    LEARNING_RPC_MAX_REQUESTS,
)
from aichiver.site_ai.runtime.private_result import PrivateProcessResult
from aichiver.site_ai.runtime.worker import (
    TrustedPackageWorker,
    WorkerCrashed,
    WorkerExecutionError,
    WorkerProtocolError,
    WorkerTimedOut,
)


TARGETS = "tests.helpers.learning_rpc_targets"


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


def _prediction(value: float) -> LearningPrediction:
    return LearningPrediction(
        expected_value=value,
        model_confidence=0.7,
        trust=0.8,
        model_lineage="lineage-1",
        feature_schema_version=4,
        calibration_contract="calibration-v1",
        served_update_counter=11,
    )


class _Handler:
    def __init__(self, *, capacity: int = 256) -> None:
        self.page_calls: list[FeatureVector] = []
        self.link_calls: list[tuple[FeatureVector, ...]] = []
        self.status_calls = 0
        self.fast_lane = BoundedFastFeedbackLane(
            capacity=capacity,
            max_burst=1,
        )

    def predict_page(
        self,
        features: FeatureVector,
        *,
        deadline: float,
    ) -> LearningPrediction:
        del deadline
        self.page_calls.append(features)
        return _prediction(0.6)

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
        *,
        deadline: float,
    ) -> tuple[tuple[LearningPrediction, LearningPrediction], ...]:
        del deadline
        self.link_calls.append(features)
        return tuple((_prediction(0.7), _prediction(0.4)) for _item in features)

    def status_lineage(self, *, deadline: float) -> LearningLineageSnapshot:
        del deadline
        self.status_calls += 1
        return LearningLineageSnapshot(
            (
                LearningFamilyLineage(
                    family="page_direct",
                    model_lineage="lineage-1",
                    feature_schema_version=4,
                    calibration_contract="calibration-v1",
                    served_update_counter=11,
                ),
            ),
            decision_policy=_policy(),
        )

    def reserve_fast_feedback(
        self,
        operation_owner: object,
        *,
        deadline: float,
    ) -> int | None:
        return self.fast_lane.reserve_capacity_lease(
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
        return self.fast_lane.commit_capacity_leases(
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
        return self.fast_lane.cancel_capacity_lease(
            operation_owner,
            reservation_token,
            deadline=deadline,
        )


class _FailingHandler(_Handler):
    def predict_page(
        self,
        features: FeatureVector,
        *,
        deadline: float,
    ) -> LearningPrediction:
        del features
        del deadline
        raise RuntimeError("model is unavailable")

    def predict_links_batch(
        self,
        features: tuple[FeatureVector, ...],
        *,
        deadline: float,
    ) -> tuple[tuple[LearningPrediction, LearningPrediction], ...]:
        del features
        del deadline
        raise RuntimeError("model is unavailable")

    def status_lineage(self, *, deadline: float) -> LearningLineageSnapshot:
        del deadline
        raise RuntimeError("model is unavailable")


class _SlowHandler(_Handler):
    def predict_page(
        self,
        features: FeatureVector,
        *,
        deadline: float,
    ) -> LearningPrediction:
        del features
        del deadline
        time.sleep(0.2)
        return _prediction(0.5)


def test_worker_request_limit_accepts_only_the_protocol_range() -> None:
    worker = TrustedPackageWorker(
        learning_rpc_max_requests=LEARNING_RPC_MAX_REQUESTS,
    )
    assert worker.learning_rpc_max_requests == LEARNING_RPC_MAX_REQUESTS

    with pytest.raises(TypeError, match="integer"):
        TrustedPackageWorker(learning_rpc_max_requests=True)
    with pytest.raises(ValueError, match="protocol hard limit"):
        TrustedPackageWorker(
            learning_rpc_max_requests=LEARNING_RPC_MAX_REQUESTS + 1,
        )


def _worker(handler: object | None, **kwargs: object) -> TrustedPackageWorker:
    return TrustedPackageWorker(
        target=f"{TARGETS}:exercise_learning",
        learning_handler=handler,  # type: ignore[arg-type]
        timeout_seconds=3,
        **kwargs,
    )


def test_worker_multiplexes_bounded_learning_rpc_before_final_result() -> None:
    handler = _Handler()
    result = _worker(handler).execute({"first": [1, 3], "second": [2, 4]})

    assert result == {
        "pid": result["pid"],
        "page": {
            "expected_value": 0.6,
            "trust": 0.8,
            "model_lineage": "lineage-1",
        },
        "links": [
            [
                {
                    "expected_value": 0.7,
                    "trust": 0.8,
                    "model_lineage": "lineage-1",
                },
                {
                    "expected_value": 0.4,
                    "trust": 0.8,
                    "model_lineage": "lineage-1",
                },
            ],
            [
                {
                    "expected_value": 0.7,
                    "trust": 0.8,
                    "model_lineage": "lineage-1",
                },
                {
                    "expected_value": 0.4,
                    "trust": 0.8,
                    "model_lineage": "lineage-1",
                },
            ],
        ],
        "families": ["page_direct"],
    }
    assert result["pid"] != os.getpid()
    assert handler.page_calls == [FeatureVector((1, 3))]
    assert handler.link_calls == [
        (FeatureVector((1, 3)), FeatureVector((2, 4)))
    ]
    assert handler.status_calls == 1


@pytest.mark.parametrize("handler", (None, _FailingHandler()))
def test_learning_unavailable_never_fails_the_package_operation(handler: object) -> None:
    result = _worker(handler).execute({})

    assert result["page"] == {
        "expected_value": None,
        "trust": 0.0,
        "model_lineage": None,
    }
    assert all(
        prediction["expected_value"] is None and prediction["trust"] == 0.0
        for pair in result["links"]
        for prediction in pair
    )
    assert result["families"] == []


def test_disabled_learning_does_not_create_an_operation_socketpair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aichiver.site_ai.runtime import worker as worker_module

    monkeypatch.setattr(
        worker_module.socket,
        "socketpair",
        lambda: pytest.fail("disabled learning created a socketpair"),
    )

    result = _worker(None).execute({})

    assert result["page"]["expected_value"] is None
    assert result["families"] == []


def test_learning_request_limit_closes_only_rpc_and_preserves_result() -> None:
    result = _worker(_Handler(), learning_rpc_max_requests=1).execute({})

    assert result["page"]["expected_value"] == 0.6
    assert all(
        prediction["expected_value"] is None
        for pair in result["links"]
        for prediction in pair
    )
    assert result["families"] == []


def test_slow_learning_handler_uses_the_same_operation_deadline() -> None:
    worker = TrustedPackageWorker(
        target=f"{TARGETS}:predict_then_sleep",
        learning_handler=_SlowHandler(),
        timeout_seconds=0.05,
        cleanup_grace_seconds=0.05,
    )

    with pytest.raises(WorkerTimedOut):
        worker.execute({"seconds": 30})


def test_provisional_result_cannot_extend_deadline_or_commit_lease(
    tmp_path: Path,
) -> None:
    handler = _Handler(capacity=1)
    exit_marker = tmp_path / "worker-entered-exit"
    worker = _lease_worker(
        "reserve_then_result_and_exit",
        handler,
        timeout_seconds=0.3,
        worker_exit_grace_seconds=2,
        cleanup_grace_seconds=0.05,
    )

    started = time.monotonic()
    with pytest.raises(WorkerTimedOut, match="after its result"):
        worker.execute(
            {
                "termination": "hang",
                "exit_marker": str(exit_marker),
            }
        )

    assert exit_marker.read_text(encoding="ascii") == "entered"
    assert time.monotonic() - started < 1.0
    assert handler.fast_lane.live_count == 0
    assert handler.fast_lane.committed_lease_count == 0


def test_child_proxy_has_no_mutating_model_surface() -> None:
    from aichiver.site_ai.runtime.learning_rpc.proxy import LearningRpcProxy

    for name in ("record", "reset", "save", "update"):
        assert not hasattr(LearningRpcProxy, name)


def _lease_worker(
    target: str,
    handler: _Handler,
    **kwargs: object,
) -> TrustedPackageWorker:
    options: dict[str, object] = {"timeout_seconds": 3}
    options.update(kwargs)
    return TrustedPackageWorker(
        target=f"{TARGETS}:{target}",
        learning_handler=handler,
        **options,
    )


def test_slots_one_two_workers_allow_at_most_one_low_score_override() -> None:
    handler = _Handler(capacity=1)
    workers = tuple(
        _lease_worker("reserve_then_return", handler) for _index in range(2)
    )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = tuple(
            pool.map(
                lambda worker: worker.execute({"hold_seconds": 0.5}),
                workers,
            )
        )

    assert sum(result["low_score_override"] is True for result in results) == 1
    assert all(result["ordinary_admitted"] is False for result in results)
    assert all(
        result["final_admitted"] is result["low_score_override"]
        for result in results
    )
    assert handler.fast_lane.live_count == 0
    assert handler.fast_lane.lease_count == 0


def test_explicit_no_choice_cancellation_releases_operation_lease() -> None:
    handler = _Handler(capacity=1)

    result = _lease_worker("reserve_then_cancel", handler).execute({})

    assert result == {"reserved": True, "cancelled": True}
    assert handler.fast_lane.live_count == 0


def test_known_commit_private_receipt_commits_exact_owned_token() -> None:
    handler = _Handler(capacity=1)

    result = _lease_worker("reserve_then_private_receipt", handler).execute({})

    assert type(result) is PrivateProcessResult
    assert len(result.discoveries) == 1
    token = result.discoveries[0].reservation_token
    assert token is not None
    assert handler.fast_lane.committed_lease_count == 1
    assert handler.fast_lane.cancel_committed_capacity_lease(token)
    assert handler.fast_lane.live_count == 0


def test_deferred_private_receipt_cancels_unused_operation_lease() -> None:
    handler = _Handler(capacity=1)

    result = _lease_worker("reserve_then_deferred", handler).execute({})

    assert type(result) is PrivateProcessResult
    assert result.known_commit is False
    assert handler.fast_lane.live_count == 0


def test_malformed_or_duplicate_private_receipt_cancels_operation_lease() -> None:
    handler = _Handler(capacity=1)
    with pytest.raises(ValueError):
        _lease_worker("reserve_then_malformed_private", handler).execute({})
    assert handler.fast_lane.live_count == 0

    with pytest.raises(WorkerProtocolError, match="reused a capacity"):
        _lease_worker("reserve_then_private_receipt", handler).execute(
            {"duplicate": True}
        )
    assert handler.fast_lane.live_count == 0


def test_worker_timeout_and_crash_cancel_operation_lease() -> None:
    timeout_handler = _Handler(capacity=1)
    with pytest.raises(WorkerTimedOut):
        _lease_worker(
            "reserve_then_sleep",
            timeout_handler,
            timeout_seconds=0.05,
            cleanup_grace_seconds=0.05,
        ).execute({"seconds": 30})
    assert timeout_handler.fast_lane.live_count == 0

    crash_handler = _Handler(capacity=1)
    with pytest.raises(WorkerCrashed):
        _lease_worker("reserve_then_exit", crash_handler).execute({})
    assert crash_handler.fast_lane.live_count == 0


@pytest.mark.parametrize("termination", ("exit", "signal", "hang"))
def test_abnormal_exit_after_result_frame_cancels_operation_lease(
    termination: str,
) -> None:
    handler = _Handler(capacity=1)

    with pytest.raises(WorkerCrashed, match="exited after its result"):
        _lease_worker(
            "reserve_then_result_and_exit",
            handler,
            worker_exit_grace_seconds=0.05,
            cleanup_grace_seconds=0.05,
        ).execute({"termination": termination})

    assert handler.fast_lane.live_count == 0


def test_oversize_worker_result_cancels_operation_lease() -> None:
    handler = _Handler(capacity=1)

    with pytest.raises((WorkerExecutionError, WorkerCrashed)):
        _lease_worker(
            "reserve_then_oversize",
            handler,
            result_max_bytes=256,
        ).execute({"size": 1_024})

    assert handler.fast_lane.live_count == 0


def test_commit_unknown_error_cancels_operation_lease() -> None:
    handler = _Handler(capacity=1)

    with pytest.raises(WorkerExecutionError) as raised:
        _lease_worker("reserve_then_commit_unknown", handler).execute({})

    assert raised.value.error_kind == "ProcessUrlCommitOutcomeUnknown"
    assert handler.fast_lane.live_count == 0
