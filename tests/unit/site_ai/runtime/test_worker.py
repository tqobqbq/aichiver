from __future__ import annotations

import os
from pathlib import Path
import time

import pytest

from site_package_sdk import ProcessUrlResult, RenderResult
from aichiver.site_ai.runtime.limits import (
    DEFAULT_RENDER_RESULT_MAX_BYTES,
    DEFAULT_WORKER_RESULT_MAX_BYTES,
    RENDER_RESULT_JSON_OVERHEAD_BYTES,
    base64_encoded_size,
    worker_result_max_bytes_for_render,
)
from aichiver.site_ai.runtime.protocol.codec import encode_operation_result
from aichiver.site_ai.runtime.private_result import (
    PrivateProcessResult,
    encode_private_process_result,
)
from aichiver.site_ai.runtime.validation import (
    PackageReturnContractError,
    require_render_result,
)
from aichiver.site_ai.runtime.worker import (
    TrustedPackageWorker,
    WorkerCrashed,
    WorkerExecutionError,
    WorkerProtocolError,
    WorkerTimedOut,
)
from aichiver.site_ai.runtime import worker as worker_module

TARGETS = "tests.helpers.process_targets"


def _worker(name: str, **kwargs: object) -> TrustedPackageWorker:
    return TrustedPackageWorker(target=f"{TARGETS}:{name}", **kwargs)


def test_worker_runs_one_operation_in_a_distinct_process() -> None:
    first = _worker("echo_envelope").execute({"value": 1})
    second = _worker("echo_envelope").execute({"value": 2})
    assert first["value"] == 1
    assert second["value"] == 2
    assert first["pid"] != os.getpid()
    assert first["pid"] != second["pid"]


def test_worker_decodes_host_private_process_receipt_before_delivery() -> None:
    public = encode_operation_result(ProcessUrlResult.completed(page_reward=0.5))
    result = _worker("return_envelope").execute(
        encode_private_process_result(public, known_commit=True)
    )

    assert type(result) is PrivateProcessResult
    assert result.public_result == public
    assert result.known_commit is True
    assert result.discoveries == ()
    assert result.summaries == ()


def test_worker_returns_typed_remote_failure() -> None:
    with pytest.raises(WorkerExecutionError) as raised:
        _worker("fail_operation").execute({})
    assert raised.value.error_kind == "ValueError"
    assert "expected worker failure" in str(raised.value)


def test_worker_rejects_exit_without_a_complete_frame() -> None:
    with pytest.raises(WorkerCrashed):
        _worker("exit_without_result").execute({})


@pytest.mark.parametrize(
    "target",
    ("return_then_exit_nonzero", "return_then_signal", "return_then_hang"),
)
def test_worker_rejects_provisional_frame_after_abnormal_exit(target: str) -> None:
    with pytest.raises(WorkerCrashed, match="exited after its result"):
        _worker(
            target,
            worker_exit_grace_seconds=0.05,
            cleanup_grace_seconds=0.05,
        ).execute({"value": "provisional"})


def test_worker_timeout_terminates_and_reaps() -> None:
    with pytest.raises(WorkerTimedOut):
        _worker(
            "sleep_operation",
            timeout_seconds=0.05,
            cleanup_grace_seconds=0.05,
        ).execute({"seconds": 30})


def test_render_body_limit_and_worker_frame_limit_share_one_capacity_model() -> None:
    body_limit = 31
    accepted = require_render_result(
        RenderResult(b"x" * body_limit, "text/plain"),
        body_max_bytes=body_limit,
    )
    value = encode_operation_result(accepted)
    frame_limit = worker_result_max_bytes_for_render(body_limit)
    encoded = worker_module._encode_json(
        {"ok": True, "value": value},
        maximum=frame_limit,
        label="result",
    )

    assert len(encoded) <= frame_limit
    with pytest.raises(PackageReturnContractError, match="exceeds 31 bytes"):
        require_render_result(
            RenderResult(b"x" * (body_limit + 1), "text/plain"),
            body_max_bytes=body_limit,
        )


def test_default_worker_frame_reserves_base64_and_json_overhead() -> None:
    assert DEFAULT_WORKER_RESULT_MAX_BYTES == (
        base64_encoded_size(DEFAULT_RENDER_RESULT_MAX_BYTES)
        + RENDER_RESULT_JSON_OVERHEAD_BYTES
    )
    assert TrustedPackageWorker().result_max_bytes == DEFAULT_WORKER_RESULT_MAX_BYTES

    # Base64 body characters need no JSON escaping, so the empty-body frame
    # gives the exact fixed wire overhead without allocating a 64 MiB fixture.
    empty_frame = worker_module._encode_json(
        {
            "ok": True,
            "value": encode_operation_result(
                RenderResult(b"", "text/plain; x=" + "a" * 900)
            ),
        },
        maximum=DEFAULT_WORKER_RESULT_MAX_BYTES,
        label="result",
    )
    required = base64_encoded_size(DEFAULT_RENDER_RESULT_MAX_BYTES) + len(empty_frame)
    assert required <= DEFAULT_WORKER_RESULT_MAX_BYTES


def test_default_worker_target_is_the_execution_entrypoint() -> None:
    worker = TrustedPackageWorker(timeout_seconds=5)

    assert worker.target == (
        "aichiver.composition.execution_worker_entrypoint:"
        "dispatch_execution_envelope"
    )
    with pytest.raises(WorkerExecutionError):
        worker.execute({})


def test_governance_worker_target_starts_its_owned_entrypoint() -> None:
    target = (
        "aichiver.site_ai.runtime.governance_entrypoint:"
        "dispatch_governance_envelope"
    )
    worker = TrustedPackageWorker(target=target, timeout_seconds=5)

    assert worker.target == target
    with pytest.raises(WorkerExecutionError):
        worker.execute({})


def test_control_result_is_delivered_only_after_known_group_cleanup(
    tmp_path: Path,
) -> None:
    atexit_marker = tmp_path / "atexit"
    descendant_pid_path = tmp_path / "descendant"
    result = _worker(
        "return_with_process_state",
        worker_exit_grace_seconds=0.2,
        cleanup_grace_seconds=0.05,
    ).execute(
        {
            "atexit_marker": str(atexit_marker),
            "descendant_pid_path": str(descendant_pid_path),
        }
    )
    assert not atexit_marker.exists()
    descendant = int(result["descendant_pid"])
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        try:
            os.kill(descendant, 0)
        except ProcessLookupError:
            break
        time.sleep(0.01)
    else:
        pytest.fail("worker descendant remained alive after result delivery")


@pytest.mark.parametrize(
    "payload",
    (
        b'{"ok":true,"ok":true,"value":1}',
        b'{"ok":true,"value":NaN}',
    ),
)
def test_worker_result_decoder_rejects_non_strict_json(payload: bytes) -> None:
    with pytest.raises(WorkerProtocolError, match="strict JSON"):
        worker_module._decode_result(payload)
