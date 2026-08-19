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
    tool_live_fetch,
)
@pytest.mark.parametrize(
    "reason_code",
    ["digest_mismatch", "replacement_cardinality_mismatch"],
)
def test_patch_conflict_audit_reason_is_bound_to_patch_tool(
    reason_code: str,
) -> None:
    response = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "status": "error",
                            "reason_code": reason_code,
                        },
                        separators=(",", ":"),
                    ),
                }
            ],
            "isError": True,
        },
    }

    assert (
        audit_module._tool_response_audit_reason(
            response,
            tool_name="patch_draft_files",
        )
        == reason_code
    )
    assert (
        audit_module._tool_response_audit_reason(
            response,
            tool_name="read_notes",
        )
        == "tool_error"
    )


@pytest.mark.parametrize(
    ("tool_name", "operation", "reason_code"),
    [
        ("read_notes", "generic", "ok"),
        ("read_notes", "generic", "invalid_tool_arguments"),
        ("patch_draft_files", "generic", "digest_mismatch"),
        (
            "patch_draft_files",
            "generic",
            "replacement_cardinality_mismatch",
        ),
        ("unknown", "generic", "authoring_tool_budget_exhausted"),
        ("read_notes", "generic", "authoring_stage_draft_required"),
        ("read_notes", "generic", "authoring_stage_progress_required"),
        (
            "read_notes",
            "generic",
            "authoring_stage_broad_discovery_closed",
        ),
        ("read_notes", "generic", "authoring_stage_finish_required"),
        ("read_notes", "generic", "authoring_stage_validation_required"),
        ("read_notes", "generic", "authoring_stage_repair_required"),
        (
            "read_notes",
            "generic",
            "authoring_stage_revalidation_required",
        ),
        ("unknown", "generic", "authoring_stage_terminal_required"),
        ("unknown", "generic", "tool_not_allowed"),
        ("unknown", "generic", "jsonrpc_error"),
        ("unknown", "generic", "broker_dispatch_error"),
        ("unknown", "generic", "tool_error"),
        ("fetch_live_url", "live_url_request", "ok"),
        ("fetch_live_url", "live_response_handle", "ok"),
        (
            "fetch_live_url",
            "live_invalid",
            "live_fetch_request_invalid",
        ),
        (
            "fetch_live_url",
            "live_url_request",
            "live_fetch_rate_limited",
        ),
        (
            "fetch_live_url",
            "live_response_handle",
            "live_fetch_response_handle_unknown",
        ),
    ],
)
def test_usage_ledger_accepts_reachable_tool_operation_reason_combinations(
    tool_name: str,
    operation: str,
    reason_code: str,
) -> None:
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="reachable-outcome-correlation",
    )
    ticket = ledger.admit(tool_name=tool_name, operation=operation)
    assert ticket == 1

    ledger.complete(
        ticket,
        failed=reason_code != "ok",
        reason_code=reason_code,
    )
    assert ledger.audit_snapshot()["events"][0]["reason_code"] == reason_code
    ledger.seal()


@pytest.mark.parametrize(
    ("tool_name", "operation", "failed", "reason_code"),
    [
        ("read_notes", "generic", True, "live_fetch_rate_limited"),
        (
            "fetch_live_url",
            "live_response_handle",
            True,
            "live_fetch_rate_limited",
        ),
        ("fetch_live_url", "live_invalid", False, "ok"),
        (
            "fetch_live_url",
            "live_url_request",
            True,
            "live_fetch_response_handle_unknown",
        ),
        (
            "fetch_live_url",
            "live_url_request",
            True,
            "digest_mismatch",
        ),
        ("read_notes", "generic", True, "digest_mismatch"),
        (
            "read_notes",
            "generic",
            True,
            "replacement_cardinality_mismatch",
        ),
        ("unknown", "generic", False, "ok"),
        ("unknown", "generic", True, "invalid_tool_arguments"),
        ("fetch_live_url", "live_url_request", True, "tool_not_allowed"),
        (
            "validate_candidate",
            "generic",
            True,
            "authoring_stage_validation_required",
        ),
        (
            "validate_candidate",
            "generic",
            True,
            "authoring_stage_revalidation_required",
        ),
        (
            "patch_draft_files",
            "generic",
            True,
            "authoring_stage_repair_required",
        ),
        (
            "read_draft_files",
            "generic",
            True,
            "authoring_stage_draft_required",
        ),
        (
            "read_draft_files",
            "generic",
            True,
            "authoring_stage_progress_required",
        ),
        (
            "read_generation_guide",
            "generic",
            True,
            "authoring_stage_broad_discovery_closed",
        ),
        (
            "list_draft_files",
            "generic",
            True,
            "authoring_stage_finish_required",
        ),
        ("read_draft_files", "generic", True, "tool_not_allowed"),
    ],
)
def test_usage_ledger_rejects_unreachable_tool_operation_reason_combinations(
    tool_name: str,
    operation: str,
    failed: bool,
    reason_code: str,
) -> None:
    ledger = audit_module._AuthoringToolUsageLedger(
        limit=2,
        usage_binding="outcome-correlation",
    )
    ticket = ledger.admit(tool_name=tool_name, operation=operation)
    assert ticket == 1

    with pytest.raises(ValueError, match="invalid authoring tool audit outcome"):
        ledger.complete(ticket, failed=failed, reason_code=reason_code)

    snapshot = ledger.snapshot()
    assert snapshot["in_flight_tool_calls"] == 1
    ledger.complete(ticket, failed=True, reason_code="tool_error")
    ledger.seal()


def test_authoring_tool_event_validator_rejects_boolean_sequence() -> None:
    event = audit_module._authoring_tool_audit_event(
        True,
        tool_name="read_notes",
        reason_code="ok",
    )

    assert not audit_module._valid_authoring_tool_audit_event(
        event,
        sequence=1,
    )
