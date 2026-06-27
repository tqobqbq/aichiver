from __future__ import annotations

from webarchiver.application.failure_payloads import exception_error_kind, failure_payload, http_failure_detail


def test_failure_payload_normalizes_low_cardinality_fields() -> None:
    payload = failure_payload(
        status="failed",
        error_kind="RuntimeError",
        reason="Site changed: https://example.com",
        next_action="debug everything",
    )

    assert payload == {
        "status": "failed",
        "error_kind": "runtime_error",
        "reason": "operation_failed",
        "next_action": "inspect_logs",
    }


def test_http_failure_detail_uses_same_shape_without_raw_error_text() -> None:
    detail = http_failure_detail(
        error_kind="validation_error",
        reason="url_required",
        next_action="fix_request",
    )

    assert detail == {
        "status": "error",
        "error_kind": "validation_error",
        "reason": "url_required",
        "next_action": "fix_request",
    }


def test_exception_error_kind_prefers_known_failure_kind() -> None:
    exc = RuntimeError("raw text")
    exc.failure_kind = "record_assert_fail"  # type: ignore[attr-defined]

    assert exception_error_kind(exc) == "record_assert_fail"
