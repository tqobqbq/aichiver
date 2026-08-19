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
        "profile": "aichiver-authoring-closure-audit-v2",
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
