from __future__ import annotations

from uuid import UUID

import pytest

from site_package_sdk import (
    CaptureRef,
    FrontendActionRequest,
    FrontendActionResult,
    ProcessUrlResult,
    RenderResult,
)

from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.extensions.periodic import PeriodicSelection
from aichiver.site_ai.runtime.protocol.codec import (
    decode_operation_envelope,
    decode_operation_result,
    encode_operation_envelope,
    encode_operation_result,
)
from aichiver.site_ai.runtime.protocol.contracts import OperationCodecError
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
    RenderOperation,
    ValidationOperation,
)
from aichiver.site_ai.runtime.protocol.results import (
    ActivationPrepareCommitted,
    PeriodicResult,
    ValidationRolledBack,
)

TOKEN = UUID("abcdefab-cdef-4abc-9234-abcdefabcdef")


def _operations():
    return (
        ProcessUrlOperation(
            FrontierSelection(
                url_id=7,
                sweep_started_at=101,
                last_processing_attempted_at=None,
                suppression_reason=None,
            )
        ),
        RenderOperation(
            url="https://example.com/path",
            capture=CaptureRef("get", 9_007_199_254_740_993),
        ),
        ValidationOperation(
            job_id="job-1",
            candidate_id=-7,
            candidate_commit_oid="1" * 40,
        ),
        ActivationPrepareOperation(
            job_id="job-2",
            package_id=12,
            expected_claim_owner="worker-1",
            expected_claim_epoch=3,
            expected_current_package_id=0,
            candidate_commit_oid="2" * 40,
            expected_current_commit_oid="4" * 40,
            frontend_registered_name="console",
            frontend_static_root="frontend/dist",
        ),
        PeriodicOperation(
            PeriodicSelection(
                plan_id=8,
                schedule_version=4,
                enabled=True,
                next_run_at=99,
                site_ai_package_id=12,
                task_name="refresh",
                interval_seconds=60,
                apex_domain_id=None,
                last_settlement_token=None,
                consecutive_failures=0,
                settlement_token=TOKEN,
            )
        ),
        FrontendActionOperation(
            package_id=12,
            package_revision="eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg",
            source_revision="5" * 40,
            registered_name="console",
            static_root="frontend/dist",
            request=FrontendActionRequest("refresh", {"limit": 3}),
        ),
    )


def test_all_operation_envelopes_have_one_strict_round_trip() -> None:
    for operation in _operations():
        envelope = OperationEnvelope(operation, trace_id="trace-1")
        encoded = encode_operation_envelope(envelope)
        assert decode_operation_envelope(encoded) == envelope
        assert set(encoded) == {"version", "operation", "trace_id", "payload"}


def test_operation_envelope_wire_json_is_frozen() -> None:
    assert [
        encode_operation_envelope(OperationEnvelope(item)) for item in _operations()
    ] == [
        {
            "version": 1,
            "operation": "process_url",
            "trace_id": None,
            "payload": {
                "url_id": 7,
                "sweep_started_at": 101,
                "last_processing_attempted_at": None,
                "suppression_reason": None,
            },
        },
        {
            "version": 1,
            "operation": "render",
            "trace_id": None,
            "payload": {
                "url": "https://example.com/path",
                "capture": {"kind": "get", "id": "9007199254740993"},
            },
        },
        {
            "version": 1,
            "operation": "validation",
            "trace_id": None,
            "payload": {
                "job_id": "job-1",
                "candidate_id": -7,
                "candidate_commit_oid": "1" * 40,
            },
        },
        {
            "version": 1,
            "operation": "activation_prepare",
            "trace_id": None,
            "payload": {
                "job_id": "job-2",
                "package_id": 12,
                "expected_claim_owner": "worker-1",
                "expected_claim_epoch": 3,
                "expected_current_package_id": 0,
                "candidate_commit_oid": "2" * 40,
                "expected_current_commit_oid": "4" * 40,
                "frontend_registered_name": "console",
                "frontend_static_root": "frontend/dist",
            },
        },
        {
            "version": 1,
            "operation": "periodic",
            "trace_id": None,
            "payload": {
                "plan_id": 8,
                "schedule_version": 4,
                "enabled": True,
                "next_run_at": 99,
                "site_ai_package_id": 12,
                "task_name": "refresh",
                "interval_seconds": 60,
                "apex_domain_id": None,
                "last_settlement_token": None,
                "consecutive_failures": 0,
                "settlement_token": str(TOKEN),
            },
        },
        {
            "version": 1,
            "operation": "frontend_action",
            "trace_id": None,
            "payload": {
                "package_id": 12,
                "package_revision": "eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHh4eHg",
                "source_revision": "5" * 40,
                "registered_name": "console",
                "static_root": "frontend/dist",
                "action": "refresh",
                "payload": {"limit": 3},
            },
        },
    ]


def test_operation_codec_rejects_extra_keys_bool_ids_and_noncanonical_values() -> None:
    value = encode_operation_envelope(OperationEnvelope(_operations()[0]))
    value["extra"] = None
    with pytest.raises(OperationCodecError, match="exactly"):
        decode_operation_envelope(value)

    value = encode_operation_envelope(OperationEnvelope(_operations()[0]))
    value["payload"]["url_id"] = True
    with pytest.raises((OperationCodecError, TypeError)):
        decode_operation_envelope(value)

    value = encode_operation_envelope(OperationEnvelope(_operations()[4]))
    value["payload"]["settlement_token"] = str(TOKEN).upper()
    with pytest.raises(ValueError, match="canonical"):
        decode_operation_envelope(value)

    value = encode_operation_envelope(OperationEnvelope(_operations()[5]))
    value["payload"]["package_revision"] = "short"
    with pytest.raises((OperationCodecError, ValueError)):
        decode_operation_envelope(value)


@pytest.mark.parametrize(
    ("result", "operation", "payload"),
    (
        (
            ProcessUrlResult.completed(),
            "process_url",
            {"outcome": "completed", "page_reward": None},
        ),
        (
            ProcessUrlResult.completed(page_reward=0.625),
            "process_url",
            {"outcome": "completed", "page_reward": 0.625},
        ),
        (
            ProcessUrlResult.skipped("policy"),
            "process_url",
            {"outcome": "skipped", "reason_code": "policy"},
        ),
        (
            ProcessUrlResult.deferred("rate-limit", retry_after_seconds=30),
            "process_url",
            {
                "outcome": "deferred",
                "reason_code": "rate-limit",
                "retry_after_seconds": 30,
            },
        ),
        (
            RenderResult(b"\x00body", "application/octet-stream"),
            "render",
            {
                "body_base64": "AGJvZHk=",
                "media_type": "application/octet-stream",
                "status_code": 200,
            },
        ),
        (ValidationRolledBack(), "validation", {"outcome": "rolled_back"}),
        (
            ActivationPrepareCommitted(),
            "activation_prepare",
            {"outcome": "committed"},
        ),
        (PeriodicResult("committed"), "periodic", {"outcome": "committed"}),
        (PeriodicResult("stale"), "periodic", {"outcome": "stale"}),
        (
            FrontendActionResult({"ok": True}, 201),
            "frontend_action",
            {"payload": {"ok": True}, "status_code": 201},
        ),
    ),
)
def test_operation_result_wire_json_and_round_trip_are_frozen(
    result,
    operation,
    payload,
) -> None:
    encoded = encode_operation_result(result)
    assert encoded == {"version": 1, "operation": operation, "payload": payload}
    assert decode_operation_result(encoded, expected_operation=operation) == result


def test_result_codec_rejects_cross_operation_and_noncanonical_base64() -> None:
    encoded = encode_operation_result(RenderResult(b"data", "text/plain"))
    with pytest.raises(OperationCodecError, match="does not match"):
        decode_operation_result(encoded, expected_operation="process_url")

    encoded["payload"]["body_base64"] = "ZGF0YQ"
    with pytest.raises(OperationCodecError, match="base64"):
        decode_operation_result(encoded, expected_operation="render")


@pytest.mark.parametrize("reward", (True, "0.5", float("nan"), -0.1, 1.1))
def test_process_result_codec_rejects_invalid_page_reward(reward: object) -> None:
    value = encode_operation_result(ProcessUrlResult.completed())
    value["payload"]["page_reward"] = reward

    with pytest.raises(OperationCodecError, match="page_reward"):
        decode_operation_result(value, expected_operation="process_url")
