from __future__ import annotations


_BINDING = "run-golden"
_LEDGER_ID = "1" * 32
_BEFORE = "a" * 64
_AFTER = "b" * 64


def _tool_event(
    sequence: int,
    tool_name: str,
    reason_code: str = "ok",
    *,
    operation: str | None = None,
    request_header_names: list[str] | None = None,
) -> dict[str, object]:
    resolved_operation = operation or (
        "live_url_request" if tool_name == "fetch_live_url" else "generic"
    )
    event: dict[str, object] = {
        "sequence": sequence,
        "tool_name": tool_name,
        "operation": resolved_operation,
        "failed": reason_code != "ok",
        "reason_code": reason_code,
    }
    if request_header_names is not None:
        event["request_header_names"] = request_header_names
    return event


def _delta(
    sequence: int,
    transition: str,
    before: str,
    after: str,
) -> dict[str, object]:
    return {
        "sequence": sequence,
        "transition": transition,
        "before_digest": before,
        "after_digest": after,
        "changed_file_count": int(before != after),
    }


def _fixture(
    *,
    expected_limit: int = 10,
) -> tuple[dict[str, object], dict[str, object]]:
    tools = [
        _tool_event(1, "validate_candidate", "tool_error"),
        _tool_event(2, "patch_draft_files"),
        _tool_event(3, "validate_candidate"),
    ]
    closure_events: list[dict[str, object]] = [
        {
            "sequence": 1,
            "transition": "repairable_static_validation_failed",
        },
        _delta(2, "repair_mutation_succeeded", _BEFORE, _AFTER),
        {
            "sequence": 3,
            "transition": "repair_revalidation_succeeded",
            "candidate_digest": _AFTER,
        },
    ]
    usage = {
        "profile": "aichiver-authoring-tool-usage-v1",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "limit": expected_limit,
        "attempted_tool_calls": len(tools),
        "accepted_tool_calls": len(tools),
        "completed_tool_calls": len(tools),
        "failed_tool_calls": 1,
        "in_flight_tool_calls": 0,
        "rejected_tool_calls": 0,
        "response_delivery_failures": 0,
        "exhausted": len(tools) >= expected_limit,
    }
    audit = {
        "profile": "aichiver-authoring-tool-audit-v4",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "events": tools,
        "closure": {
            "profile": "aichiver-authoring-closure-audit-v2",
            "lifetime_state": "sealed",
            "state": "terminal_only",
            "events": closure_events,
        },
    }
    return usage, audit


def _custom_pair(
    tools: list[dict[str, object]],
    *,
    closure_state: str,
    closure_events: list[dict[str, object]],
    expected_limit: int = 10,
) -> tuple[dict[str, object], dict[str, object]]:
    rejected = sum(
        int(event["reason_code"] == "authoring_tool_budget_exhausted")
        for event in tools
    )
    accepted = len(tools) - rejected
    failed = sum(
        int(event["reason_code"] not in {"ok", "authoring_tool_budget_exhausted"})
        for event in tools
    )
    usage = {
        "profile": "aichiver-authoring-tool-usage-v1",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "limit": expected_limit,
        "attempted_tool_calls": len(tools),
        "accepted_tool_calls": accepted,
        "completed_tool_calls": accepted,
        "failed_tool_calls": failed,
        "in_flight_tool_calls": 0,
        "rejected_tool_calls": rejected,
        "response_delivery_failures": 0,
        "exhausted": accepted >= expected_limit,
    }
    audit = {
        "profile": "aichiver-authoring-tool-audit-v4",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "events": tools,
        "closure": {
            "profile": "aichiver-authoring-closure-audit-v2",
            "lifetime_state": "sealed",
            "state": closure_state,
            "events": closure_events,
        },
    }
    return usage, audit
