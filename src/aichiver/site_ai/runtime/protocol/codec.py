"""Strict JSON codecs for operation envelopes and results."""

from __future__ import annotations

import base64

from site_package_sdk import (
    CaptureRef,
    FrontendActionRequest,
    FrontendActionResult,
    ProcessUrlResult,
    RenderResult,
)

from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.extensions.periodic import PeriodicSelection
from aichiver.site_ai.runtime.protocol.contracts import (
    OperationCodecError as _OperationCodecError,
    OperationKind as _OperationKind,
    _boolean,
    _exact_dict,
    _integer,
    _nonnegative_signed_int32,
    _normalize_json,
    _nullable_text,
    _optional_project_second,
    _optional_signed_int32,
    _optional_text,
    _optional_uuid,
    _positive_int,
    _positive_signed_int32,
    _project_second,
    _signed_int32,
    _text,
    _uuid,
)
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    FrontendActionOperation,
    Operation,
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
    RenderOperation,
    ValidationOperation,
    operation_kind,
)
from aichiver.site_ai.runtime.protocol.results import (
    ActivationPrepareCommitted,
    OperationResult,
    PeriodicResult,
    ValidationRolledBack,
)


def encode_operation(operation: Operation) -> tuple[_OperationKind, dict[str, object]]:
    kind = operation_kind(operation)
    if type(operation) is ProcessUrlOperation:
        selection = operation.selection
        return kind, {
            "url_id": selection.url_id,
            "sweep_started_at": selection.sweep_started_at,
            "last_processing_attempted_at": selection.last_processing_attempted_at,
            "suppression_reason": selection.suppression_reason,
        }
    if type(operation) is RenderOperation:
        return kind, {
            "url": operation.url,
            "capture": operation.capture.to_public_json(),
        }
    if type(operation) is ValidationOperation:
        return kind, {
            "job_id": operation.job_id,
            "candidate_id": operation.candidate_id,
            "candidate_commit_oid": operation.candidate_commit_oid,
        }
    if type(operation) is ActivationPrepareOperation:
        return kind, {
            "job_id": operation.job_id,
            "package_id": operation.package_id,
            "expected_claim_owner": operation.expected_claim_owner,
            "expected_claim_epoch": operation.expected_claim_epoch,
            "expected_current_package_id": operation.expected_current_package_id,
            "candidate_commit_oid": operation.candidate_commit_oid,
            "expected_current_commit_oid": operation.expected_current_commit_oid,
            "frontend_registered_name": operation.frontend_registered_name,
            "frontend_static_root": operation.frontend_static_root,
        }
    if type(operation) is PeriodicOperation:
        selection = operation.selection
        return kind, {
            "plan_id": selection.plan_id,
            "schedule_version": selection.schedule_version,
            "enabled": selection.enabled,
            "next_run_at": selection.next_run_at,
            "site_ai_package_id": selection.site_ai_package_id,
            "task_name": selection.task_name,
            "interval_seconds": selection.interval_seconds,
            "apex_domain_id": selection.apex_domain_id,
            "last_settlement_token": (
                None
                if selection.last_settlement_token is None
                else str(selection.last_settlement_token)
            ),
            "consecutive_failures": selection.consecutive_failures,
            "settlement_token": str(selection.settlement_token),
        }
    if type(operation) is FrontendActionOperation:
        return kind, {
            "package_id": operation.package_id,
            "package_revision": operation.package_revision,
            "source_revision": operation.source_revision,
            "registered_name": operation.registered_name,
            "static_root": operation.static_root,
            "action": operation.request.action,
            "payload": _normalize_json(
                operation.request.payload,
                "frontend action payload",
            ),
        }
    raise AssertionError("operation dispatch is not exhaustive")


def decode_operation(kind: object, payload: object) -> Operation:
    if kind == "process_url":
        value = _exact_dict(
            payload,
            {
                "url_id",
                "sweep_started_at",
                "last_processing_attempted_at",
                "suppression_reason",
            },
            "process_url payload",
        )
        return ProcessUrlOperation(
            selection=FrontierSelection(
                url_id=_positive_signed_int32(value["url_id"], "url_id"),
                sweep_started_at=_project_second(
                    value["sweep_started_at"], "sweep_started_at"
                ),
                last_processing_attempted_at=_optional_project_second(
                    value["last_processing_attempted_at"],
                    "last_processing_attempted_at",
                ),
                suppression_reason=_nullable_text(
                    value["suppression_reason"],
                    "suppression_reason",
                    maximum_bytes=120,
                ),
            )
        )
    if kind == "render":
        value = _exact_dict(payload, {"url", "capture"}, "render payload")
        return RenderOperation(
            url=_text(value["url"], "url", minimum_bytes=1, maximum_bytes=16_384),
            capture=CaptureRef.from_public_json(value["capture"]),
        )
    if kind == "validation":
        value = _exact_dict(
            payload,
            {"job_id", "candidate_id", "candidate_commit_oid"},
            "validation payload",
        )
        return ValidationOperation(
            job_id=_text(value["job_id"], "job_id", minimum_bytes=1, maximum_bytes=128),
            candidate_id=_signed_int32(value["candidate_id"], "candidate_id"),
            candidate_commit_oid=_text(
                value["candidate_commit_oid"],
                "candidate_commit_oid",
                minimum_bytes=1,
                maximum_bytes=128,
            ),
        )
    if kind == "activation_prepare":
        value = _exact_dict(
            payload,
            {
                "job_id",
                "package_id",
                "expected_claim_owner",
                "expected_claim_epoch",
                "expected_current_package_id",
                "candidate_commit_oid",
                "expected_current_commit_oid",
                "frontend_registered_name",
                "frontend_static_root",
            },
            "activation_prepare payload",
        )
        return ActivationPrepareOperation(
            job_id=_text(value["job_id"], "job_id", minimum_bytes=1, maximum_bytes=128),
            package_id=_signed_int32(value["package_id"], "package_id"),
            expected_claim_owner=_text(
                value["expected_claim_owner"],
                "expected_claim_owner",
                minimum_bytes=1,
                maximum_bytes=120,
            ),
            expected_claim_epoch=_signed_int32(
                value["expected_claim_epoch"],
                "expected_claim_epoch",
            ),
            expected_current_package_id=_signed_int32(
                value["expected_current_package_id"],
                "expected_current_package_id",
            ),
            candidate_commit_oid=_text(
                value["candidate_commit_oid"],
                "candidate_commit_oid",
                minimum_bytes=1,
                maximum_bytes=128,
            ),
            expected_current_commit_oid=_optional_text(
                value["expected_current_commit_oid"],
                "expected_current_commit_oid",
                maximum_bytes=128,
            ),
            frontend_registered_name=_optional_text(
                value["frontend_registered_name"],
                "frontend_registered_name",
                maximum_bytes=120,
            ),
            frontend_static_root=_optional_text(
                value["frontend_static_root"],
                "frontend_static_root",
                maximum_bytes=500,
            ),
        )
    if kind == "periodic":
        value = _exact_dict(
            payload,
            {
                "plan_id",
                "schedule_version",
                "enabled",
                "next_run_at",
                "site_ai_package_id",
                "task_name",
                "interval_seconds",
                "apex_domain_id",
                "last_settlement_token",
                "consecutive_failures",
                "settlement_token",
            },
            "periodic payload",
        )
        return PeriodicOperation(
            selection=PeriodicSelection(
                plan_id=_signed_int32(value["plan_id"], "plan_id"),
                schedule_version=_nonnegative_signed_int32(
                    value["schedule_version"], "schedule_version"
                ),
                enabled=_boolean(value["enabled"], "enabled"),
                next_run_at=_project_second(value["next_run_at"], "next_run_at"),
                site_ai_package_id=_signed_int32(
                    value["site_ai_package_id"], "site_ai_package_id"
                ),
                task_name=_text(
                    value["task_name"],
                    "task_name",
                    minimum_bytes=1,
                    maximum_bytes=200,
                ),
                interval_seconds=_positive_signed_int32(
                    value["interval_seconds"], "interval_seconds"
                ),
                apex_domain_id=_optional_signed_int32(
                    value["apex_domain_id"], "apex_domain_id"
                ),
                last_settlement_token=_optional_uuid(
                    value["last_settlement_token"],
                    "last_settlement_token",
                ),
                consecutive_failures=_integer(
                    value["consecutive_failures"],
                    "consecutive_failures",
                    minimum=0,
                    maximum=2**15 - 1,
                ),
                settlement_token=_uuid(value["settlement_token"], "settlement_token"),
            )
        )
    if kind == "frontend_action":
        value = _exact_dict(
            payload,
            {
                "package_id",
                "package_revision",
                "source_revision",
                "registered_name",
                "static_root",
                "action",
                "payload",
            },
            "frontend_action payload",
        )
        return FrontendActionOperation(
            package_id=_signed_int32(value["package_id"], "package_id"),
            package_revision=_text(
                value["package_revision"],
                "package_revision",
                minimum_bytes=1,
                maximum_bytes=43,
            ),
            source_revision=_text(
                value["source_revision"],
                "source_revision",
                minimum_bytes=1,
                maximum_bytes=128,
            ),
            registered_name=_text(
                value["registered_name"],
                "registered_name",
                minimum_bytes=1,
                maximum_bytes=120,
            ),
            static_root=_text(
                value["static_root"],
                "static_root",
                minimum_bytes=1,
                maximum_bytes=500,
            ),
            request=FrontendActionRequest(
                action=_text(
                    value["action"],
                    "frontend action",
                    minimum_bytes=1,
                    maximum_bytes=200,
                ),
                payload=_normalize_json(
                    value["payload"],
                    "frontend action payload",
                ),
            ),
        )
    raise _OperationCodecError("unsupported operation kind")


def _encode_operation_result_payload(
    kind: _OperationKind,
    result: OperationResult,
) -> dict[str, object]:
    if kind == "process_url" and type(result) is ProcessUrlResult:
        if result.outcome == "completed":
            return {
                "outcome": "completed",
                "page_reward": result.page_reward,
            }
        if result.outcome == "skipped":
            return {"outcome": "skipped", "reason_code": result.reason_code}
        return {
            "outcome": "deferred",
            "reason_code": result.reason_code,
            "retry_after_seconds": result.retry_after_seconds,
        }
    if kind == "render" and type(result) is RenderResult:
        return {
            "body_base64": base64.b64encode(result.body).decode("ascii"),
            "media_type": result.media_type,
            "status_code": result.status_code,
        }
    if kind == "validation" and type(result) is ValidationRolledBack:
        return {"outcome": "rolled_back"}
    if kind == "activation_prepare" and type(result) is ActivationPrepareCommitted:
        return {"outcome": "committed"}
    if kind == "periodic" and type(result) is PeriodicResult:
        return {"outcome": result.outcome}
    if kind == "frontend_action" and type(result) is FrontendActionResult:
        return {
            "payload": _normalize_json(
                result.payload,
                "frontend action result payload",
            ),
            "status_code": result.status_code,
        }
    raise TypeError(f"invalid {kind} result type")


def _decode_operation_result_payload(
    kind: _OperationKind,
    value: object,
) -> OperationResult:
    if kind == "process_url":
        if not isinstance(value, dict):
            raise _OperationCodecError("process_url result must be an object")
        outcome = value.get("outcome")
        if outcome == "completed":
            item = _exact_dict(
                value,
                {"outcome", "page_reward"},
                "process_url result",
            )
            reward = item["page_reward"]
            if reward is None:
                return ProcessUrlResult.completed()
            if isinstance(reward, bool) or not isinstance(reward, (int, float)):
                raise _OperationCodecError("page_reward must be numeric or null")
            try:
                return ProcessUrlResult.completed(page_reward=float(reward))
            except (TypeError, ValueError, OverflowError) as exc:
                raise _OperationCodecError(
                    "page_reward must be finite and in 0..1"
                ) from exc
        if outcome == "skipped":
            item = _exact_dict(value, {"outcome", "reason_code"}, "process_url result")
            return ProcessUrlResult.skipped(
                _text(
                    item["reason_code"],
                    "reason_code",
                    minimum_bytes=1,
                    maximum_bytes=120,
                )
            )
        if outcome == "deferred":
            item = _exact_dict(
                value,
                {"outcome", "reason_code", "retry_after_seconds"},
                "process_url result",
            )
            return ProcessUrlResult.deferred(
                _text(
                    item["reason_code"],
                    "reason_code",
                    minimum_bytes=1,
                    maximum_bytes=120,
                ),
                retry_after_seconds=_positive_int(
                    item["retry_after_seconds"],
                    "retry_after_seconds",
                    maximum=86_400,
                ),
            )
        raise _OperationCodecError("unsupported process_url result outcome")
    if kind == "render":
        item = _exact_dict(
            value,
            {"body_base64", "media_type", "status_code"},
            "render result",
        )
        encoded = _text(
            item["body_base64"], "body_base64", minimum_bytes=0, maximum_bytes=None
        )
        try:
            body = base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            raise _OperationCodecError("render body_base64 is invalid") from exc
        if base64.b64encode(body).decode("ascii") != encoded:
            raise _OperationCodecError("render body_base64 is not canonical")
        return RenderResult(
            body=body,
            media_type=_text(
                item["media_type"],
                "media_type",
                minimum_bytes=1,
                maximum_bytes=500,
            ),
            status_code=_positive_int(item["status_code"], "status_code", maximum=599),
        )
    if kind == "validation":
        item = _exact_dict(value, {"outcome"}, "validation result")
        if item["outcome"] != "rolled_back":
            raise _OperationCodecError("validation result must confirm rollback")
        return ValidationRolledBack()
    if kind == "activation_prepare":
        item = _exact_dict(value, {"outcome"}, "activation_prepare result")
        if item["outcome"] != "committed":
            raise _OperationCodecError("activation result must confirm commit")
        return ActivationPrepareCommitted()
    if kind == "periodic":
        item = _exact_dict(value, {"outcome"}, "periodic result")
        outcome = item["outcome"]
        if outcome not in {"committed", "stale"}:
            raise _OperationCodecError("unsupported periodic result outcome")
        return PeriodicResult(outcome)  # type: ignore[arg-type]
    if kind == "frontend_action":
        item = _exact_dict(value, {"payload", "status_code"}, "frontend_action result")
        return FrontendActionResult(
            payload=_normalize_json(
                item["payload"],
                "frontend action result payload",
            ),
            status_code=_positive_int(item["status_code"], "status_code", maximum=599),
        )
    raise _OperationCodecError("unsupported operation result kind")


def encode_operation_envelope(envelope: OperationEnvelope) -> dict[str, object]:
    if type(envelope) is not OperationEnvelope:
        raise TypeError("envelope must be OperationEnvelope")
    kind, payload = encode_operation(envelope.request)
    return {
        "version": 1,
        "operation": kind.value,
        "trace_id": envelope.trace_id,
        "payload": payload,
    }


def decode_operation_envelope(value: object) -> OperationEnvelope:
    item = _exact_dict(
        value,
        {"version", "operation", "trace_id", "payload"},
        "operation envelope",
    )
    if item["version"] != 1 or type(item["version"]) is not int:
        raise _OperationCodecError("operation envelope version must be 1")
    raw_kind = item["operation"]
    if type(raw_kind) is not str:
        raise _OperationCodecError("operation kind must be text")
    try:
        kind = _OperationKind(raw_kind)
    except (TypeError, ValueError) as exc:
        raise _OperationCodecError("unsupported operation kind") from exc
    trace_id = item["trace_id"]
    if trace_id is not None:
        trace_id = _text(
            trace_id,
            "trace_id",
            minimum_bytes=1,
            maximum_bytes=128,
        )
    return OperationEnvelope(
        decode_operation(kind, item["payload"]),
        trace_id=trace_id,
    )


def encode_operation_result(result: OperationResult) -> dict[str, object]:
    kind = _result_kind(result)
    return {
        "version": 1,
        "operation": kind.value,
        "payload": _encode_operation_result_payload(kind, result),
    }


def decode_operation_result(
    value: object,
    *,
    expected_operation: _OperationKind | str,
) -> OperationResult:
    item = _exact_dict(
        value,
        {"version", "operation", "payload"},
        "operation result",
    )
    if item["version"] != 1 or type(item["version"]) is not int:
        raise _OperationCodecError("operation result version must be 1")
    if type(item["operation"]) is not str:
        raise _OperationCodecError("operation result kind must be text")
    try:
        expected = _OperationKind(expected_operation)
    except (TypeError, ValueError) as exc:
        raise _OperationCodecError("unsupported expected operation kind") from exc
    if item["operation"] != expected.value:
        raise _OperationCodecError("operation result kind does not match request")
    return _decode_operation_result_payload(expected, item["payload"])


def _result_kind(result: OperationResult) -> _OperationKind:
    if type(result) is ProcessUrlResult:
        return _OperationKind.PROCESS_URL
    if type(result) is RenderResult:
        return _OperationKind.RENDER
    if type(result) is ValidationRolledBack:
        return _OperationKind.VALIDATION
    if type(result) is ActivationPrepareCommitted:
        return _OperationKind.ACTIVATION_PREPARE
    if type(result) is PeriodicResult:
        return _OperationKind.PERIODIC
    if type(result) is FrontendActionResult:
        return _OperationKind.FRONTEND_ACTION
    raise TypeError("unsupported operation result type")


__all__ = [
    "decode_operation",
    "decode_operation_envelope",
    "decode_operation_result",
    "encode_operation",
    "encode_operation_envelope",
    "encode_operation_result",
]
