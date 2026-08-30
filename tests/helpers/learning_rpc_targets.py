from __future__ import annotations

import os
from pathlib import Path
import signal
import time

from site_package_sdk import (
    FeatureVector,
    LearningPrediction,
    ProcessUrlResult,
)

from aichiver.site_ai.extensions.discovery_feedback import (
    SelectedDiscoveryFeedback,
)
from aichiver.site_ai.extensions.fast_feedback import (
    FastFeedbackHistory,
    FastFeedbackSelectionBranch,
)
from aichiver.site_ai.runtime.private_result import (
    encode_private_process_result,
)
from aichiver.site_ai.runtime.protocol.codec import encode_operation_result
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    LearningRpcProxy,
    UNAVAILABLE_LEARNING,
    current_learning_proxy,
)


class ProcessUrlCommitOutcomeUnknown(RuntimeError):
    pass


def exercise_learning(envelope: dict[str, object]) -> dict[str, object]:
    learning = current_learning_proxy() or UNAVAILABLE_LEARNING
    first = FeatureVector(tuple(envelope.get("first", (1, 3))))  # type: ignore[arg-type]
    second = FeatureVector(tuple(envelope.get("second", (2, 4))))  # type: ignore[arg-type]
    page = learning.predict_page(first)
    links = learning.predict_links_batch((first, second))
    status = learning.status_lineage()
    return {
        "pid": os.getpid(),
        "page": _prediction_json(page),
        "links": [
            [_prediction_json(direct), _prediction_json(one_hop)]
            for direct, one_hop in links
        ],
        "families": [item.family for item in status.families],
    }


def predict_then_sleep(envelope: dict[str, object]) -> None:
    _required_learning_proxy().predict_page(FeatureVector((1,)))
    time.sleep(float(envelope["seconds"]))


def reserve_then_return(envelope: dict[str, object]) -> dict[str, object]:
    token = _required_learning_proxy().reserve_fast_feedback()
    time.sleep(float(envelope.get("hold_seconds", 0.0)))
    override = token is not None
    return {
        "ordinary_admitted": False,
        "low_score_override": override,
        "final_admitted": override,
        "reservation_token": token,
    }


def reserve_then_cancel(_envelope: dict[str, object]) -> dict[str, object]:
    proxy = _required_learning_proxy()
    token = proxy.reserve_fast_feedback()
    return {
        "reserved": token is not None,
        "cancelled": token is not None and proxy.cancel_fast_feedback(token),
    }


def reserve_then_sleep(envelope: dict[str, object]) -> None:
    _required_learning_proxy().reserve_fast_feedback()
    time.sleep(float(envelope["seconds"]))


def reserve_then_exit(_envelope: dict[str, object]) -> None:
    _required_learning_proxy().reserve_fast_feedback()
    os._exit(17)


def reserve_then_result_and_exit(
    envelope: dict[str, object],
) -> dict[str, object]:
    """Write a valid provisional frame, then exit abnormally from the wrapper."""

    token = _required_learning_proxy().reserve_fast_feedback()
    original_exit = os._exit
    termination = envelope.get("termination")

    def force_abnormal(_status: int) -> None:
        if termination == "signal":
            os.kill(os.getpid(), signal.SIGKILL)
            original_exit(99)  # pragma: no cover - SIGKILL cannot return.
        if termination == "hang":
            marker = envelope.get("exit_marker")
            if marker is not None:
                Path(str(marker)).write_text("entered", encoding="ascii")
            time.sleep(30)
        original_exit(7)

    os._exit = force_abnormal
    return {"reservation_token": token}


def reserve_then_oversize(envelope: dict[str, object]) -> dict[str, object]:
    _required_learning_proxy().reserve_fast_feedback()
    return {"payload": "x" * int(envelope["size"])}


def reserve_then_commit_unknown(_envelope: dict[str, object]) -> None:
    _required_learning_proxy().reserve_fast_feedback()
    raise ProcessUrlCommitOutcomeUnknown("commit visibility is unknown")


def reserve_then_deferred(_envelope: dict[str, object]) -> dict[str, object]:
    _required_learning_proxy().reserve_fast_feedback()
    return encode_private_process_result(
        encode_operation_result(
            ProcessUrlResult.deferred(
                "lease-test-retry",
                retry_after_seconds=1,
            )
        ),
        known_commit=False,
    )


def reserve_then_malformed_private(
    _envelope: dict[str, object],
) -> dict[str, object]:
    token = _required_learning_proxy().reserve_fast_feedback()
    return {
        "version": 1,
        "public_result": encode_operation_result(ProcessUrlResult.completed()),
        "known_commit": True,
        "discoveries": [{"reservation_token": token}],
        "summaries": [],
        "summaries_complete": True,
        "page_reward_observation": None,
    }


def reserve_then_private_receipt(
    envelope: dict[str, object],
) -> dict[str, object]:
    token = _required_learning_proxy().reserve_fast_feedback()
    if token is None:
        return encode_private_process_result(
            encode_operation_result(ProcessUrlResult.completed()),
            known_commit=True,
        )
    discovery = _selected_feedback(token)
    discoveries = (
        (discovery, discovery)
        if envelope.get("duplicate") is True
        else (discovery,)
    )
    return encode_private_process_result(
        encode_operation_result(ProcessUrlResult.completed(page_reward=0.5)),
        known_commit=True,
        discoveries=discoveries,
    )


def _required_learning_proxy() -> LearningRpcProxy:
    proxy = current_learning_proxy()
    if proxy is None:
        raise RuntimeError("test target requires an operation learning binding")
    return proxy


def _selected_feedback(reservation_token: int) -> SelectedDiscoveryFeedback:
    prediction = LearningPrediction(
        expected_value=0.2,
        model_confidence=0.4,
        trust=0.5,
        model_lineage="worker-lease-test",
        feature_schema_version=1,
        calibration_contract="unit-test",
        served_update_counter=0,
    )
    return SelectedDiscoveryFeedback(
        url_id=7,
        submission_index=0,
        history=FastFeedbackHistory.NEW,
        selection_branch=FastFeedbackSelectionBranch.HISTORY,
        features=FeatureVector((1, 3)),
        direct_prediction=prediction,
        expansion_prediction=prediction,
        frozen_child_values=(0.2,),
        grounded_child_values=(),
        selected_frozen_index=0,
        selected_was_prediction_top1=True,
        top_dominance=1.0,
        reservation_token=reservation_token,
    )


def _prediction_json(value: object) -> dict[str, object]:
    return {
        "expected_value": getattr(value, "expected_value"),
        "trust": getattr(value, "trust"),
        "model_lineage": getattr(value, "model_lineage"),
    }
