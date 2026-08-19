from __future__ import annotations

from tests.unit.site_ai.authoring.tools.broker.support import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AuthoringToolBroker,
    AuthoringToolBrokerError,
    Event,
    Path,
    ThreadPoolExecutor,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    _payload,
    _request,
    _stage_test_broker,
    audit_module,
    budget_module,
    forward_request_from_env,
    json,
    project_sealed_authoring_audit,
    pytest,
    sha256,
    tool_live_exploration,
)
@pytest.mark.parametrize(
    ("arguments", "operation"),
    [
        ({"url": "https://example.test"}, "live_url_request"),
        ({"response_handle": "live:opaque"}, "live_response_handle"),
        (
            {"url": "https://example.test", "response_handle": "live:opaque"},
            "live_invalid",
        ),
        ({}, "live_invalid"),
        ({"url": "   "}, "live_invalid"),
    ],
)
def test_live_fetch_audit_operation_retains_only_request_shape(
    arguments: dict[str, object],
    operation: str,
) -> None:
    request = _request("fetch_live_url", arguments, 1)

    assert audit_module._authoring_tool_audit_operation(request) == operation
    assert repr(arguments) not in operation


def test_live_fetch_header_names_enter_sealed_host_audit_without_values() -> None:
    value = "host-audit-private-header-value"
    arguments = {
        "url": "https://example.test/image.jpg",
        "request_headers": {
            "Referer": value,
            "Accept": "image/avif,image/webp",
        },
    }
    request = _request("fetch_live_url", arguments, 1)
    operation = audit_module._authoring_tool_audit_operation(request)
    header_names = audit_module._authoring_tool_audit_request_header_names(request)
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="header-value-free-audit",
    )

    ticket = ledger.admit(
        tool_name="fetch_live_url",
        operation=operation,
        request_header_names=header_names,
    )
    assert ticket == 1
    ledger.complete(ticket, failed=False, reason_code="ok")
    ledger.seal()
    audit = ledger.audit_snapshot()

    rendered = json.dumps(audit, sort_keys=True)
    assert value not in rendered
    assert "image/avif" not in rendered
    assert "Referer" not in rendered
    assert audit["events"] == [
        {
            "sequence": 1,
            "tool_name": "fetch_live_url",
            "operation": "live_url_request",
            "failed": False,
            "reason_code": "ok",
            "request_header_names": ["accept", "referer"],
        }
    ]


@pytest.mark.parametrize(
    "arguments",
    [
        {"url": "https://example.test/image.jpg"},
        {
            "response_handle": "live:opaque",
            "request_headers": {"Referer": "secret"},
        },
        {
            "url": "https://example.test/image.jpg",
            "response_handle": "live:opaque",
            "request_headers": {"Referer": "secret"},
        },
        {
            "url": "https://example.test/image.jpg",
            "request_headers": {"Authorization": "secret"},
        },
        {
            "url": "https://example.test/image.jpg",
            "request_headers": {"Referer": "secret\nsmuggled"},
        },
    ],
)
def test_live_fetch_audit_omits_header_names_for_absent_or_invalid_headers(
    arguments: dict[str, object],
) -> None:
    request = _request("fetch_live_url", arguments, 1)

    assert audit_module._authoring_tool_audit_request_header_names(request) == ()


def test_live_fetch_header_value_canary_is_absent_from_raw_sealed_and_projected_audit() -> None:
    canary = "never-serialize-this-header-value-92fc6e"
    request = _request(
        "fetch_live_url",
        {
            "url": "https://example.test/image.jpg",
            "request_headers": {"Referer": canary},
        },
        1,
    )
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="header-canary-audit",
    )
    ticket = ledger.admit(
        tool_name=audit_module._authoring_tool_audit_name(request),
        operation=audit_module._authoring_tool_audit_operation(request),
        request_header_names=(
            audit_module._authoring_tool_audit_request_header_names(request)
        ),
    )
    assert ticket == 1
    ledger.complete(ticket, failed=False, reason_code="ok")
    raw = ledger.audit_snapshot()
    usage = ledger.seal()
    sealed = ledger.audit_snapshot()
    sealed["closure"] = {
        "profile": "aichiver-authoring-closure-audit-v2",
        "lifetime_state": "sealed",
        "state": "open",
        "events": [],
    }
    projected = project_sealed_authoring_audit(
        sealed,
        sealed_usage=usage,
        expected_binding="header-canary-audit",
        expected_limit=2,
    )

    assert projected is not None
    assert raw["events"][0]["request_header_names"] == ["referer"]
    assert projected["audit"]["events"][0]["request_header_names"] == [
        "referer"
    ]
    assert canary not in json.dumps(raw, sort_keys=True)
    assert canary not in json.dumps(sealed, sort_keys=True)
    assert canary not in json.dumps(projected, sort_keys=True)


def test_invalid_live_fetch_headers_leave_no_name_or_value_in_broker_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sensitive_name = "Authorization"
    sensitive_value = "broker-invalid-header-value-canary"
    monkeypatch.setenv(tool_live_exploration.LIVE_EXPLORE_ENV, "1")
    broker, _package, _database_scopes = _stage_test_broker(
        tmp_path,
        monkeypatch,
        existing_draft=True,
    )

    with broker.serve() as capability:
        for name, value in capability.environment().items():
            monkeypatch.setenv(name, value)
        payload = _payload(
            forward_request_from_env(
                _request(
                    "fetch_live_url",
                    {
                        "url": "https://example.test/image.jpg",
                        "request_headers": {sensitive_name: sensitive_value},
                    },
                    1,
                )
            )
        )

    assert payload["error"] == "invalid_request_headers"
    raw = broker.audit_snapshot()
    projected = project_sealed_authoring_audit(
        raw,
        sealed_usage=broker.usage_snapshot(),
        expected_binding="stage-budget-test",
        expected_limit=160,
    )
    assert projected is not None
    assert "request_header_names" not in raw["events"][0]
    for audit in (raw, projected):
        rendered = json.dumps(audit, sort_keys=True)
        assert sensitive_name not in rendered
        assert sensitive_name.casefold() not in rendered
        assert sensitive_value not in rendered


@pytest.mark.parametrize(
    ("payload", "reason_code"),
    [
        (
            {"status": "error", "error": "invalid_body_queries"},
            "live_fetch_body_arguments_invalid",
        ),
        (
            {"status": "error", "error": "ambiguous_live_response"},
            "live_fetch_request_invalid",
        ),
        (
            {"status": "error", "error": "invalid_request_headers"},
            "live_fetch_request_invalid",
        ),
        (
            {"status": "error", "error": "request_headers_url_only"},
            "live_fetch_request_invalid",
        ),
        (
            {"status": "error", "error": "unknown_response_handle"},
            "live_fetch_response_handle_unknown",
        ),
        (
            {"status": "error", "error": "invalid_url"},
            "live_fetch_url_invalid",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
                "reason": "dns_resolution_failed",
            },
            "live_fetch_dns_failed",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
                "reason": "non_public_target",
            },
            "live_fetch_target_blocked",
        ),
        (
            {"status": "error", "error": "unknown_fetch_route"},
            "live_fetch_route_invalid",
        ),
        (
            {"status": "error", "error": "fetch_route_unavailable"},
            "live_fetch_route_unavailable",
        ),
        (
            {"status": "error", "error": "rate_limited"},
            "live_fetch_rate_limited",
        ),
        (
            {"status": "error", "error": "global_rate_limit_unavailable"},
            "live_fetch_rate_limit_unavailable",
        ),
        (
            {"status": "error", "error": "live_exploration_disabled"},
            "live_fetch_unavailable",
        ),
        (
            {"status": "error", "error": "model_visible_leakage_blocked"},
            "live_fetch_visibility_blocked",
        ),
        (
            {"status": "error", "error": "model_visibility_scan_unavailable"},
            "live_fetch_visibility_unavailable",
        ),
        (
            {"status": "fetch_failed", "http_status": 403},
            "live_fetch_http_non2xx",
        ),
        (
            {"status": "fetch_failed", "http_status": 100},
            "live_fetch_http_non2xx",
        ),
        (
            {"status": "fetch_failed", "http_status": 199},
            "live_fetch_http_non2xx",
        ),
        (
            {"status": "fetch_failed", "http_status": 300},
            "live_fetch_http_non2xx",
        ),
        (
            {"status": "fetch_failed", "http_status": 599},
            "live_fetch_http_non2xx",
        ),
        (
            {
                "status": "fetch_failed",
                "http_status": None,
                "error": "PrivateTransportException",
            },
            "live_fetch_transport_failed",
        ),
        (
            {"status": "fetch_failed", "http_status": True},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 99},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 299},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 600},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "error": "transport failed"},
            "live_fetch_other_error",
        ),
        (
            {
                "status": "fetch_failed",
                "http_status": None,
                "error": "",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "fetch_failed",
                "http_status": None,
                "error": ["transport failed"],
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": "runtime_error",
                "message": "fixed safe diagnostic",
            },
            "live_fetch_internal_error",
        ),
        (
            {"status": "ok", "error": "rate_limited"},
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
                "reason": "invented_reason",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "network_target_blocked",
                "reason": ["dns_resolution_failed"],
            },
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 200},
            "live_fetch_other_error",
        ),
        (
            {"status": "fetch_failed", "http_status": 700},
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": "private_category",
                "message": "fixed safe diagnostic",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": ["runtime_error"],
                "message": "fixed safe diagnostic",
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": "runtime_error",
                "message": ["fixed safe diagnostic"],
            },
            "live_fetch_other_error",
        ),
        (
            {
                "status": "error",
                "error": "PrivateDatabaseException",
                "category": "runtime_error",
                "message": "fixed safe diagnostic",
                "private": "extra",
            },
            "live_fetch_other_error",
        ),
        (
            {"status": "error", "error": ["untrusted", "shape"]},
            "live_fetch_other_error",
        ),
    ],
)
def test_live_fetch_audit_reason_uses_only_fixed_delivered_payload_classes(
    payload: dict[str, object],
    reason_code: str,
) -> None:
    response = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(payload, separators=(",", ":")),
                }
            ],
            "isError": True,
        },
    }

    assert (
        audit_module._tool_response_audit_reason(
            response,
            tool_name="fetch_live_url",
        )
        == reason_code
    )
    assert audit_module._tool_response_audit_reason(response) == "tool_error"
