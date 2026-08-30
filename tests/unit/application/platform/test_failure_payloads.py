from __future__ import annotations

import pytest

import aichiver.application.platform.failure_payloads as failure_payloads
from aichiver.application.platform.failure_payloads import (
    failure_payload,
    http_failure_detail,
)
from aichiver.db.enums import GetUrlErrorKind
from aichiver.site_ai.runtime.protocol.failure_kinds import (
    FAILURE_KINDS,
    exception_error_kind,
    normalize_error_kind,
)

EXPECTED_GET_URL_ERROR_KIND_CODES = {
    "auth_error": 0,
    "challenge_blocked": 1,
    "configuration_error": 2,
    "conflict": 3,
    "historical_acceptance_fail": 4,
    "network_error": 5,
    "not_found": 6,
    "permission_denied": 7,
    "quota_exhausted": 8,
    "record_assert_fail": 9,
    "render_assert_fail": 10,
    "runtime_error": 11,
    "script_error": 12,
    "site_ai_runtime_error": 13,
    "storage_error": 14,
    "structure_assert_fail": 15,
    "timeout": 16,
    "unavailable": 17,
    "unknown_route": 18,
    "validation_error": 19,
    "worker_error": 20,
}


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


@pytest.mark.parametrize(
    ("class_name", "expected"),
    (
        ("ConnectError", "network_error"),
        ("ProxyError", "network_error"),
        ("ReadError", "network_error"),
        ("ConnectTimeout", "timeout"),
        ("ReadTimeout", "timeout"),
        ("PoolTimeout", "timeout"),
    ),
)
def test_http_transport_exception_names_map_to_fetch_error_kinds(
    class_name: str,
    expected: str,
) -> None:
    assert normalize_error_kind(class_name) == expected


def test_get_url_error_kind_codes_are_frozen_and_normalization_is_exhaustive() -> None:
    actual = {
        kind.value: kind.code
        for kind in GetUrlErrorKind
        if kind is not GetUrlErrorKind.UNKNOWN
    }

    assert actual == EXPECTED_GET_URL_ERROR_KIND_CODES
    assert FAILURE_KINDS == frozenset(EXPECTED_GET_URL_ERROR_KIND_CODES)
    assert {
        wire: normalize_error_kind(wire) for wire in EXPECTED_GET_URL_ERROR_KIND_CODES
    } == {wire: wire for wire in EXPECTED_GET_URL_ERROR_KIND_CODES}


def test_application_payload_module_does_not_reexport_protocol_primitives() -> None:
    assert not hasattr(failure_payloads, "exception_error_kind")
    assert not hasattr(failure_payloads, "normalize_error_kind")
    assert not hasattr(failure_payloads, "normalize_failure_token")


def test_non_durable_frontier_outcomes_are_not_persisted_error_kinds() -> None:
    assert {
        "routing_indeterminate",
        "rate_limited",
        "platform_persistence_failed",
    }.isdisjoint(kind.value for kind in GetUrlErrorKind)
