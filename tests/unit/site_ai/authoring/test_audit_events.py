from __future__ import annotations

import inspect
import os
from pathlib import Path
import subprocess
import sys

import pytest

from aichiver.site_ai.authoring.audit import (
    project_sealed_authoring_audit,
)
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    valid_authoring_tool_audit_outcome,
)

from tests.unit.site_ai.authoring.audit_support import (
    _AFTER,
    _BEFORE,
    _BINDING,
    _custom_pair,
    _delta,
    _fixture,
    _tool_event,
)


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
