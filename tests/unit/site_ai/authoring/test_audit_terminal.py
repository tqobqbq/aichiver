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
    _LEDGER_ID,
    _custom_pair,
    _delta,
    _fixture,
    _tool_event,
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
        audit["closure"]["profile"] = "aichiver-authoring-closure-audit-v1"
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
        "profile": "aichiver-authoring-tool-usage-v1",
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
        "profile": "aichiver-authoring-tool-audit-v4",
        "ledger_id": _LEDGER_ID,
        "usage_binding": _BINDING,
        "state": "sealed",
        "events": events,
        "closure": {
            "profile": "aichiver-authoring-closure-audit-v2",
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
        "profile": "aichiver-authoring-tool-usage-v1",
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
        "profile": "aichiver-authoring-tool-audit-v4",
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
            "profile": "aichiver-authoring-closure-audit-v2",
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
