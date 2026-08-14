from __future__ import annotations

import inspect
import os
from pathlib import Path
import subprocess
import sys

import pytest

from webarchiver.site_ai.authoring_audit_contract import (
    project_sealed_authoring_audit,
)
from webarchiver.site_ai.authoring_tool_contract import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    valid_authoring_tool_audit_outcome,
)

_BINDING = "run-golden"
_LEDGER_ID = "1" * 32
_BEFORE = "a" * 64
_AFTER = "b" * 64


def test_projector_default_uses_the_shared_authoring_event_transport_bound() -> None:
    default = inspect.signature(project_sealed_authoring_audit).parameters[
        "max_events"
    ].default

    assert default == AUTHORING_TOOL_AUDIT_MAX_EVENTS == 256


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
        "profile": "webarchiver-authoring-tool-usage-v1",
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
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "events": tools,
        "closure": {
            "profile": "webarchiver-authoring-closure-audit-v2",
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
        "profile": "webarchiver-authoring-tool-usage-v1",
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
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "events": tools,
        "closure": {
            "profile": "webarchiver-authoring-closure-audit-v2",
            "lifetime_state": "sealed",
            "state": closure_state,
            "events": closure_events,
        },
    }
    return usage, audit


def test_projector_accepts_golden_repair_route_and_detaches_every_mapping() -> None:
    usage, audit = _fixture()

    projected = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    )

    assert projected == {"usage": usage, "audit": audit}
    assert projected is not None
    assert projected["usage"] is not usage
    projected_audit = projected["audit"]
    assert isinstance(projected_audit, dict)
    assert projected_audit is not audit
    assert projected_audit["events"] is not audit["events"]
    assert projected_audit["closure"] is not audit["closure"]
    assert projected_audit["closure"]["events"] is not audit["closure"]["events"]

    audit["events"][0]["tool_name"] = "mutated-after-projection"
    assert projected_audit["events"][0]["tool_name"] == "validate_candidate"


@pytest.mark.parametrize(
    ("tool_name", "operation", "reason_code"),
    [
        ("fetch_live_url", "live_url_request", "ok"),
        ("fetch_live_url", "live_response_handle", "ok"),
        (
            "fetch_live_url",
            "live_invalid",
            "live_fetch_request_invalid",
        ),
        ("read_draft_files", "generic", "ok"),
    ],
)
def test_projector_accepts_only_correlated_value_free_operations(
    tool_name: str,
    operation: str,
    reason_code: str,
) -> None:
    tools = [
        _tool_event(
            1,
            tool_name,
            reason_code,
            operation=operation,
        )
    ]
    usage, audit = _custom_pair(
        tools,
        closure_state="open",
        closure_events=[],
    )

    projected = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    )

    assert projected is not None
    assert projected["audit"]["events"][0]["operation"] == operation


def test_projector_accepts_detached_canonical_live_request_header_names() -> None:
    names = ["accept", "referer"]
    tools = [
        _tool_event(
            1,
            "fetch_live_url",
            request_header_names=names,
        )
    ]
    usage, audit = _custom_pair(
        tools,
        closure_state="open",
        closure_events=[],
    )

    projected = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    )

    assert projected is not None
    projected_names = projected["audit"]["events"][0]["request_header_names"]
    assert projected_names == names
    assert projected_names is not names


@pytest.mark.parametrize(
    "names",
    [
        [],
        ["Referer"],
        ["referer", "accept"],
        ["referer", "referer"],
        ["authorization"],
        ["x-api-key"],
        ["bad name"],
        ["x-safe"] * 9,
        "referer",
        {"referer": "must-not-be-a-value"},
    ],
)
def test_projector_rejects_noncanonical_or_unsafe_request_header_names(
    names: object,
) -> None:
    tools = [_tool_event(1, "fetch_live_url")]
    tools[0]["request_header_names"] = names
    usage, audit = _custom_pair(
        tools,
        closure_state="open",
        closure_events=[],
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


@pytest.mark.parametrize(
    ("tool_name", "operation"),
    [
        ("read_draft_files", "generic"),
        ("fetch_live_url", "live_response_handle"),
        ("fetch_live_url", "live_invalid"),
    ],
)
def test_projector_rejects_request_header_names_on_wrong_event_shape(
    tool_name: str,
    operation: str,
) -> None:
    tools = [
        _tool_event(
            1,
            tool_name,
            "live_fetch_request_invalid" if operation == "live_invalid" else "ok",
            operation=operation,
            request_header_names=["referer"],
        )
    ]
    usage, audit = _custom_pair(
        tools,
        closure_state="open",
        closure_events=[],
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


@pytest.mark.parametrize(
    "extra_key",
    ["request_header_values", "request_headers", "header_value", "headers"],
)
def test_projector_rejects_header_value_shaped_or_extra_event_fields(
    extra_key: str,
) -> None:
    tools = [
        _tool_event(
            1,
            "fetch_live_url",
            request_header_names=["referer"],
        )
    ]
    tools[0][extra_key] = "projector-secret-canary"
    usage, audit = _custom_pair(
        tools,
        closure_state="open",
        closure_events=[],
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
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
            "invalid_tool_arguments",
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
        (
            "fetch_live_url",
            "live_invalid",
            "live_fetch_request_invalid",
        ),
        (
            "fetch_live_url",
            "live_response_handle",
            "live_fetch_http_non2xx",
        ),
        (
            "fetch_live_url",
            "live_invalid",
            "live_fetch_other_error",
        ),
    ],
)
def test_shared_outcome_contract_accepts_only_reachable_positive_matrix(
    tool_name: str,
    operation: str,
    reason_code: str,
) -> None:
    assert valid_authoring_tool_audit_outcome(
        tool_name,
        operation,
        reason_code != "ok",
        reason_code,
    )


@pytest.mark.parametrize(
    ("tool_name", "operation", "reason_code"),
    [
        ("read_notes", "generic", "digest_mismatch"),
        ("read_notes", "generic", "replacement_cardinality_mismatch"),
        ("unknown", "generic", "ok"),
        ("unknown", "generic", "invalid_tool_arguments"),
        ("fetch_live_url", "live_url_request", "tool_not_allowed"),
        (
            "validate_candidate",
            "generic",
            "authoring_stage_validation_required",
        ),
        (
            "validate_candidate",
            "generic",
            "authoring_stage_revalidation_required",
        ),
        (
            "patch_draft_files",
            "generic",
            "authoring_stage_repair_required",
        ),
        (
            "read_draft_files",
            "generic",
            "authoring_stage_draft_required",
        ),
        (
            "read_draft_files",
            "generic",
            "authoring_stage_progress_required",
        ),
        (
            "read_generation_guide",
            "generic",
            "authoring_stage_broad_discovery_closed",
        ),
        (
            "list_draft_files",
            "generic",
            "authoring_stage_finish_required",
        ),
        ("read_draft_files", "generic", "tool_not_allowed"),
    ],
)
def test_shared_outcome_contract_rejects_unreachable_negative_matrix(
    tool_name: str,
    operation: str,
    reason_code: str,
) -> None:
    assert not valid_authoring_tool_audit_outcome(
        tool_name,
        operation,
        reason_code != "ok",
        reason_code,
    )


@pytest.mark.parametrize(
    ("tool_name", "operation"),
    [
        ("fetch_live_url", "generic"),
        ("read_draft_files", "live_url_request"),
        ("fetch_live_url", "private-value"),
    ],
)
def test_projector_rejects_uncorrelated_or_unbounded_operations(
    tool_name: str,
    operation: str,
) -> None:
    tools = [_tool_event(1, tool_name, operation=operation)]
    usage, audit = _custom_pair(
        tools,
        closure_state="open",
        closure_events=[],
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


@pytest.mark.parametrize(
    ("tool_name", "operation", "reason_code"),
    [
        ("read_notes", "generic", "live_fetch_rate_limited"),
        (
            "fetch_live_url",
            "live_response_handle",
            "live_fetch_rate_limited",
        ),
        ("fetch_live_url", "live_invalid", "ok"),
        (
            "fetch_live_url",
            "live_url_request",
            "live_fetch_response_handle_unknown",
        ),
        (
            "fetch_live_url",
            "live_url_request",
            "digest_mismatch",
        ),
        ("read_notes", "generic", "digest_mismatch"),
        ("read_notes", "generic", "replacement_cardinality_mismatch"),
        ("unknown", "generic", "ok"),
        ("unknown", "generic", "invalid_tool_arguments"),
        ("fetch_live_url", "live_url_request", "tool_not_allowed"),
        (
            "read_draft_files",
            "generic",
            "authoring_stage_draft_required",
        ),
    ],
)
def test_projector_rejects_tool_operation_reason_mismatches(
    tool_name: str,
    operation: str,
    reason_code: str,
) -> None:
    tools = [
        _tool_event(
            1,
            tool_name,
            reason_code,
            operation=operation,
        )
    ]
    usage, audit = _custom_pair(
        tools,
        closure_state="open",
        closure_events=[],
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


@pytest.mark.parametrize(
    ("state", "valid"),
    (
        ("terminal_only", True),
        ("open", False),
        ("repair_required", False),
        ("revalidation_required", False),
    ),
)
def test_projector_accepts_only_terminal_state_after_first_validation(
    state: str,
    valid: bool,
) -> None:
    first = {
        "sequence": 1,
        "transition": "first_validation_succeeded",
        "candidate_digest": _BEFORE,
    }
    usage, audit = _custom_pair(
        [_tool_event(1, "validate_candidate")],
        closure_state=state,
        closure_events=[first],
    )

    projected = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    )

    assert (projected is not None) is valid


@pytest.mark.parametrize(
    "route",
    (
        "validation_failed_terminal",
        "repair_mutation_failed",
        "repair_mutation_no_delta",
        "repair_revalidation_failed",
    ),
)
def test_projector_accepts_host_proven_terminal_failure_routes(route: str) -> None:
    first_failure = {
        "sequence": 1,
        "transition": "repairable_static_validation_failed",
    }
    if route == "validation_failed_terminal":
        tools = [_tool_event(1, "validate_candidate", "tool_error")]
        closure_events = [
            {"sequence": 1, "transition": "validation_failed_terminal"}
        ]
    elif route == "repair_mutation_failed":
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(
                2,
                "patch_draft_files",
                "authoring_stage_terminal_required",
            ),
        ]
        closure_events = [
            first_failure,
            {"sequence": 2, "transition": "repair_mutation_failed"},
        ]
    elif route == "repair_mutation_no_delta":
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(
                2,
                "patch_draft_files",
                "authoring_stage_terminal_required",
            ),
        ]
        closure_events = [
            first_failure,
            _delta(2, "repair_mutation_no_delta", _BEFORE, _BEFORE),
        ]
    else:
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(2, "patch_draft_files"),
            _tool_event(3, "validate_candidate", "tool_error"),
        ]
        closure_events = [
            first_failure,
            _delta(2, "repair_mutation_succeeded", _BEFORE, _AFTER),
            {"sequence": 3, "transition": "repair_revalidation_failed"},
        ]
    usage, audit = _custom_pair(
        tools,
        closure_state="terminal_only",
        closure_events=closure_events,
    )

    assert project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    ) is not None


def test_projector_budget_suffix_requires_terminal_validation_state() -> None:
    first = {
        "sequence": 1,
        "transition": "first_validation_succeeded",
        "candidate_digest": _BEFORE,
    }
    usage, audit = _custom_pair(
        [
            _tool_event(1, "validate_candidate"),
            _tool_event(
                2,
                "patch_draft_files",
                "authoring_tool_budget_exhausted",
            ),
            _tool_event(
                3,
                "validate_candidate",
                "authoring_tool_budget_exhausted",
            ),
        ],
        closure_state="terminal_only",
        closure_events=[first],
        expected_limit=1,
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=1,
        )
        is not None
    )


@pytest.mark.parametrize(
    ("tools", "closure_state", "closure_events", "expected_limit"),
    (
        (
            [
                _tool_event(1, "validate_candidate", "tool_error"),
                _tool_event(
                    2,
                    "patch_draft_files",
                    "authoring_tool_budget_exhausted",
                ),
            ],
            "repair_required",
            [
                {
                    "sequence": 1,
                    "transition": "repairable_static_validation_failed",
                }
            ],
            1,
        ),
        (
            [
                _tool_event(1, "validate_candidate", "tool_error"),
                _tool_event(2, "patch_draft_files"),
                _tool_event(
                    3,
                    "validate_candidate",
                    "authoring_tool_budget_exhausted",
                ),
            ],
            "revalidation_required",
            [
                {
                    "sequence": 1,
                    "transition": "repairable_static_validation_failed",
                },
                _delta(2, "repair_mutation_succeeded", _BEFORE, _AFTER),
            ],
            2,
        ),
    ),
)
def test_projector_rejects_budget_suffix_from_nonterminal_closure_state(
    tools: list[dict[str, object]],
    closure_state: str,
    closure_events: list[dict[str, object]],
    expected_limit: int,
) -> None:
    usage, audit = _custom_pair(
        tools,
        closure_state=closure_state,
        closure_events=closure_events,
        expected_limit=expected_limit,
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=expected_limit,
        )
        is None
    )


@pytest.mark.parametrize(
    "mutation",
    (
        "usage_extra_key",
        "usage_bool_counter",
        "audit_extra_key",
        "event_extra_key",
        "transition_reason_mismatch",
        "digest_chain_break",
        "boolean_changed_count",
        "oversized_changed_count",
        "reported_state_mismatch",
        "old_closure_profile",
        "closure_extra_key",
    ),
)
def test_projector_rejects_schema_and_replay_mutations(mutation: str) -> None:
    usage, audit = _fixture()
    if mutation == "usage_extra_key":
        usage["secret"] = "must-not-cross"
    elif mutation == "usage_bool_counter":
        usage["attempted_tool_calls"] = True
    elif mutation == "audit_extra_key":
        audit["result"] = "must-not-cross"
    elif mutation == "event_extra_key":
        audit["events"][0]["params"] = "must-not-cross"
    elif mutation == "transition_reason_mismatch":
        audit["events"][0].update({"failed": False, "reason_code": "ok"})
    elif mutation == "digest_chain_break":
        audit["closure"]["events"][2]["candidate_digest"] = "c" * 64
    elif mutation == "boolean_changed_count":
        audit["closure"]["events"][1]["changed_file_count"] = True
    elif mutation == "oversized_changed_count":
        audit["closure"]["events"][1]["changed_file_count"] = 10**100
    elif mutation == "reported_state_mismatch":
        audit["closure"]["state"] = "revalidate_required"
    elif mutation == "old_closure_profile":
        audit["closure"]["profile"] = "webarchiver-authoring-closure-audit-v1"
    else:
        audit["closure"]["secret"] = "must-not-cross"

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


@pytest.mark.parametrize(
    ("reasons", "valid"),
    (
        (
            (
                "ok",
                "authoring_stage_terminal_required",
                "authoring_tool_budget_exhausted",
            ),
            True,
        ),
        (
            (
                "ok",
                "authoring_tool_budget_exhausted",
                "authoring_stage_terminal_required",
            ),
            False,
        ),
        (("ok", "tool_error", "authoring_tool_budget_exhausted"), False),
    ),
)
def test_projector_binds_rejections_and_exhaustion_suffix(
    reasons: tuple[str, ...],
    valid: bool,
) -> None:
    events = [
        _tool_event(sequence, tool_name, reason)
        for sequence, (tool_name, reason) in enumerate(
            zip(
                ("validate_candidate", "patch_draft_files", "patch_draft_files"),
                reasons,
                strict=True,
            ),
            start=1,
        )
    ]
    usage = {
        "profile": "webarchiver-authoring-tool-usage-v1",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "limit": 2,
        "attempted_tool_calls": 3,
        "accepted_tool_calls": 2,
        "completed_tool_calls": 2,
        "failed_tool_calls": sum(
            reason not in {"ok", "authoring_tool_budget_exhausted"}
            for reason in reasons
        ),
        "in_flight_tool_calls": 0,
        "rejected_tool_calls": 1,
        "response_delivery_failures": 0,
        "exhausted": True,
    }
    audit = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "events": events,
        "closure": {
            "profile": "webarchiver-authoring-closure-audit-v2",
            "lifetime_state": "sealed",
            "state": "terminal_only",
            "events": [
                {
                    "sequence": 1,
                    "transition": "first_validation_succeeded",
                    "candidate_digest": _BEFORE,
                }
            ],
        },
    }

    projected = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=2,
    )

    assert (projected is not None) is valid


def test_projector_rejects_budget_rejection_before_limit() -> None:
    usage = {
        "profile": "webarchiver-authoring-tool-usage-v1",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "limit": 1,
        "attempted_tool_calls": 1,
        "accepted_tool_calls": 0,
        "completed_tool_calls": 0,
        "failed_tool_calls": 0,
        "in_flight_tool_calls": 0,
        "rejected_tool_calls": 1,
        "response_delivery_failures": 0,
        "exhausted": False,
    }
    audit = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "events": [
            _tool_event(
                1,
                "list_draft_files",
                "authoring_tool_budget_exhausted",
            )
        ],
        "closure": {
            "profile": "webarchiver-authoring-closure-audit-v2",
            "lifetime_state": "sealed",
            "state": "open",
            "events": [],
        },
    }

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=1,
        )
        is None
    )


@pytest.mark.parametrize(
    ("tool_name", "reason", "state", "valid"),
    (
        ("read_notes", "authoring_stage_draft_required", "open", True),
        (
            "read_notes",
            "authoring_stage_broad_discovery_closed",
            "open",
            True,
        ),
        ("read_notes", "authoring_stage_finish_required", "open", True),
        (
            "list_draft_files",
            "authoring_stage_terminal_required",
            "terminal_only",
            True,
        ),
        ("list_draft_files", "broker_dispatch_error", "terminal_only", True),
        (
            "read_notes",
            "authoring_stage_draft_required",
            "terminal_only",
            False,
        ),
    ),
)
def test_projector_replays_open_stage_and_dispatch_reasons(
    tool_name: str,
    reason: str,
    state: str,
    valid: bool,
) -> None:
    usage, audit = _fixture()
    usage.update(
        {
            "attempted_tool_calls": 1,
            "accepted_tool_calls": 1,
            "completed_tool_calls": 1,
            "failed_tool_calls": 1,
            "exhausted": False,
        }
    )
    audit["events"] = [_tool_event(1, tool_name, reason)]
    audit["closure"] = {
        "profile": "webarchiver-authoring-closure-audit-v2",
        "lifetime_state": "sealed",
        "state": state,
        "events": [],
    }

    projected = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    )

    assert (projected is not None) is valid


def test_projector_rejects_terminal_stage_reason_reported_as_open() -> None:
    usage, audit = _custom_pair(
        [
            _tool_event(
                1,
                "list_draft_files",
                "authoring_stage_terminal_required",
            )
        ],
        closure_state="open",
        closure_events=[],
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


@pytest.mark.parametrize(
    "tool_name",
    ("list_draft_files", "unknown", "unknown"),
    ids=("allowed", "hidden", "whitespace"),
)
def test_projector_accepts_open_terminal_stage_without_closure_transition(
    tool_name: str,
) -> None:
    usage, audit = _custom_pair(
        [
            _tool_event(
                1,
                tool_name,
                "authoring_stage_terminal_required",
            )
        ],
        closure_state="terminal_only",
        closure_events=[],
    )

    assert project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    ) is not None


def test_projector_rejects_terminal_stage_with_closure_transition() -> None:
    usage, audit = _custom_pair(
        [
            _tool_event(
                1,
                "validate_candidate",
                "authoring_stage_terminal_required",
            )
        ],
        closure_state="terminal_only",
        closure_events=[
            {
                "sequence": 1,
                "transition": "validation_failed_terminal",
            }
        ],
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


def test_projector_rejects_validation_recovery_after_terminal_stage_reason() -> None:
    usage, audit = _custom_pair(
        [
            _tool_event(
                1,
                "list_draft_files",
                "authoring_stage_terminal_required",
            ),
            _tool_event(2, "validate_candidate"),
        ],
        closure_state="terminal_only",
        closure_events=[
            {
                "sequence": 2,
                "transition": "first_validation_succeeded",
                "candidate_digest": _BEFORE,
            }
        ],
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


@pytest.mark.parametrize(
    ("reason", "valid"),
    (
        ("authoring_stage_terminal_required", True),
        ("authoring_stage_draft_required", False),
        ("authoring_stage_broad_discovery_closed", False),
        ("authoring_stage_finish_required", False),
    ),
)
def test_projector_allows_only_terminal_stage_after_first_validation(
    reason: str,
    valid: bool,
) -> None:
    first = {
        "sequence": 1,
        "transition": "first_validation_succeeded",
        "candidate_digest": _BEFORE,
    }
    usage, audit = _custom_pair(
        [
            _tool_event(1, "validate_candidate"),
            _tool_event(2, "patch_draft_files", reason),
        ],
        closure_state="terminal_only",
        closure_events=[first],
    )

    projected = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    )

    assert (projected is not None) is valid


@pytest.mark.parametrize(
    ("tail_reason", "valid"),
    (
        ("authoring_stage_terminal_required", True),
        ("broker_dispatch_error", False),
        ("ok", False),
    ),
)
def test_projector_terminal_tail_accepts_only_terminal_stage_reason(
    tail_reason: str,
    valid: bool,
) -> None:
    usage, audit = _fixture()
    events = audit["events"]
    assert isinstance(events, list)
    events.append(_tool_event(4, "list_draft_files", tail_reason))
    usage["attempted_tool_calls"] = 4
    usage["accepted_tool_calls"] = 4
    usage["completed_tool_calls"] = 4
    usage["failed_tool_calls"] = 1 + int(tail_reason != "ok")

    projected = project_sealed_authoring_audit(
        audit,
        sealed_usage=usage,
        expected_binding=_BINDING,
        expected_limit=10,
    )

    assert (projected is not None) is valid


@pytest.mark.parametrize(
    "case",
    (
        "mutation_first",
        "revalidation_before_mutation",
        "duplicate_mutation",
        "success_after_revalidation",
        "repairable_wrong_tool",
        "repairable_wrong_reason",
        "forged_no_op_as_success",
        "revalidation_digest_mismatch",
        "duplicate_revalidation",
    ),
)
def test_projector_rejects_unreachable_repair_lane_sequences(case: str) -> None:
    failure = {
        "sequence": 1,
        "transition": "repairable_static_validation_failed",
    }
    mutation = _delta(2, "repair_mutation_succeeded", _BEFORE, _AFTER)
    revalidation = {
        "sequence": 3,
        "transition": "repair_revalidation_succeeded",
        "candidate_digest": _AFTER,
    }
    if case == "mutation_first":
        tools = [_tool_event(1, "patch_draft_files")]
        closure_events = [
            _delta(1, "repair_mutation_succeeded", _BEFORE, _AFTER)
        ]
        closure_state = "revalidation_required"
    elif case == "revalidation_before_mutation":
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(2, "validate_candidate"),
        ]
        closure_events = [
            failure,
            {
                "sequence": 2,
                "transition": "repair_revalidation_succeeded",
                "candidate_digest": _AFTER,
            },
        ]
        closure_state = "terminal_only"
    elif case == "duplicate_mutation":
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(2, "patch_draft_files"),
            _tool_event(3, "write_draft_files"),
        ]
        closure_events = [
            failure,
            mutation,
            _delta(3, "repair_mutation_succeeded", _AFTER, "c" * 64),
        ]
        closure_state = "revalidation_required"
    elif case == "success_after_revalidation":
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(2, "patch_draft_files"),
            _tool_event(3, "validate_candidate"),
            _tool_event(4, "list_draft_files"),
        ]
        closure_events = [failure, mutation, revalidation]
        closure_state = "terminal_only"
    elif case == "repairable_wrong_tool":
        tools = [_tool_event(1, "read_draft_files", "tool_error")]
        closure_events = [failure]
        closure_state = "repair_required"
    elif case == "repairable_wrong_reason":
        tools = [
            _tool_event(1, "validate_candidate", "invalid_tool_arguments")
        ]
        closure_events = [failure]
        closure_state = "repair_required"
    elif case == "forged_no_op_as_success":
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(2, "patch_draft_files"),
        ]
        closure_events = [
            failure,
            _delta(2, "repair_mutation_succeeded", _BEFORE, _BEFORE),
        ]
        closure_state = "revalidation_required"
    elif case == "revalidation_digest_mismatch":
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(2, "patch_draft_files"),
            _tool_event(3, "validate_candidate"),
        ]
        closure_events = [
            failure,
            mutation,
            {**revalidation, "candidate_digest": _BEFORE},
        ]
        closure_state = "terminal_only"
    else:
        tools = [
            _tool_event(1, "validate_candidate", "tool_error"),
            _tool_event(2, "patch_draft_files"),
            _tool_event(3, "validate_candidate"),
            _tool_event(4, "validate_candidate"),
        ]
        closure_events = [
            failure,
            mutation,
            revalidation,
            {
                "sequence": 4,
                "transition": "repair_revalidation_succeeded",
                "candidate_digest": _AFTER,
            },
        ]
        closure_state = "terminal_only"
    usage, audit = _custom_pair(
        tools,
        closure_state=closure_state,
        closure_events=closure_events,
    )

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


def test_projector_enforces_max_events() -> None:
    usage, audit = _fixture()

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
            max_events=2,
        )
        is None
    )


def test_projector_rejects_oversized_counters_before_arithmetic() -> None:
    usage, audit = _fixture()
    usage["attempted_tool_calls"] = 10**100

    assert (
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
        )
        is None
    )


def test_authoring_audit_contract_import_is_runtime_lightweight() -> None:
    source = r"""
import sys
from webarchiver.site_ai.authoring_audit_contract import project_sealed_authoring_audit

assert callable(project_sealed_authoring_audit)
for forbidden in (
    "sqlalchemy",
    "webarchiver.settings",
    "webarchiver.db.session",
    "webarchiver.site_ai.authoring_tool_broker",
    "webarchiver.site_ai.agent_workflow_adapter",
):
    assert forbidden not in sys.modules, forbidden
"""
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"

    completed = subprocess.run(
        [sys.executable, "-B", "-c", source],
        cwd=Path(__file__).resolve().parents[2],
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_projector_rejects_invalid_host_configuration() -> None:
    usage, audit = _fixture()
    with pytest.raises(ValueError, match="expected_binding"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding="bad binding",
            expected_limit=10,
        )
    with pytest.raises(ValueError, match="expected_limit"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=True,
        )
    with pytest.raises(ValueError, match="expected_limit"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=AUTHORING_TOOL_AUDIT_MAX_EVENTS + 1,
        )
    with pytest.raises(ValueError, match="max_events"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
            max_events=-1,
        )
    with pytest.raises(ValueError, match="max_events"):
        project_sealed_authoring_audit(
            audit,
            sealed_usage=usage,
            expected_binding=_BINDING,
            expected_limit=10,
            max_events=AUTHORING_TOOL_AUDIT_MAX_EVENTS + 1,
        )
