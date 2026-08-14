"""Pure consumer contract for sealed Site-AI authoring audit ledgers.

The projector accepts only the exact host-owned wire schemas and returns fresh
whitelisted copies.  It intentionally has no broker, runtime, database, IO,
environment, logging, or cache dependency.
"""

from __future__ import annotations

import re

from webarchiver.site_ai.authoring_tool_contract import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AUTHORING_CLOSURE_AUDIT_TRANSITIONS,
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    AUTHORING_TOOL_AUDIT_PROFILE,
    AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE,
    AUTHORING_TOOL_USAGE_PROFILE,
    AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE,
    valid_authoring_tool_audit_outcome,
    valid_authoring_tool_audit_request_header_names,
)

_BINDING_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\Z")
_DIGEST_RE = re.compile(r"[0-9a-f]{64}\Z")
_LEDGER_ID_RE = re.compile(r"[0-9a-f]{32}\Z")
_COUNTER_MAX = 10**18
_CLOSURE_STATES = frozenset(
    {
        "open",
        "repair_required",
        "revalidation_required",
        "terminal_only",
    }
)
_OPEN_STAGE_REASONS = frozenset(
    {
        "authoring_stage_draft_required",
        "authoring_stage_progress_required",
        "authoring_stage_broad_discovery_closed",
        "authoring_stage_finish_required",
        "authoring_stage_validation_required",
    }
)
_TERMINAL_STAGE_REASON = "authoring_stage_terminal_required"
_REPAIR_STAGE_REASON = "authoring_stage_repair_required"
_REVALIDATION_STAGE_REASON = "authoring_stage_revalidation_required"
_BUDGET_REJECTION_REASON = "authoring_tool_budget_exhausted"
_MUTATION_TOOL_NAMES = frozenset(
    {
        "call_tool",
        "delete_draft_files",
        "induce_page_codec",
        "patch_draft_files",
        "write_draft_files",
    }
)

_USAGE_KEYS = frozenset(
    {
        "profile",
        "ledger_id",
        "usage_binding",
        "state",
        "limit",
        "attempted_tool_calls",
        "accepted_tool_calls",
        "completed_tool_calls",
        "failed_tool_calls",
        "in_flight_tool_calls",
        "rejected_tool_calls",
        "response_delivery_failures",
        "exhausted",
    }
)
_AUDIT_KEYS = frozenset(
    {"profile", "ledger_id", "usage_binding", "state", "events", "closure"}
)
_TOOL_EVENT_KEYS = frozenset(
    {"sequence", "tool_name", "operation", "failed", "reason_code"}
)
_TOOL_EVENT_HEADER_NAMES_KEY = "request_header_names"
_CLOSURE_KEYS = frozenset({"profile", "lifetime_state", "state", "events"})
_VALIDATION_EVENT_KEYS = frozenset({"sequence", "transition", "candidate_digest"})
_VALUE_FREE_EVENT_KEYS = frozenset({"sequence", "transition"})
_DELTA_EVENT_KEYS = frozenset(
    {
        "sequence",
        "transition",
        "before_digest",
        "after_digest",
        "changed_file_count",
    }
)
_COUNTER_NAMES = (
    "attempted_tool_calls",
    "accepted_tool_calls",
    "completed_tool_calls",
    "failed_tool_calls",
    "in_flight_tool_calls",
    "rejected_tool_calls",
    "response_delivery_failures",
)


def project_sealed_authoring_audit(
    raw_audit: object,
    *,
    sealed_usage: object,
    expected_binding: str,
    expected_limit: int,
    max_events: int = AUTHORING_TOOL_AUDIT_MAX_EVENTS,
) -> dict[str, object] | None:
    """Validate and detach one sealed usage/audit pair.

    Invalid authored or wire data returns ``None``.  Invalid host configuration
    raises before inspecting the raw values.
    """

    if (
        type(expected_binding) is not str
        or _BINDING_RE.fullmatch(expected_binding) is None
    ):
        raise ValueError("expected_binding must be a bounded safe identifier")
    if (
        type(expected_limit) is not int
        or expected_limit <= 0
        or expected_limit > AUTHORING_TOOL_AUDIT_MAX_EVENTS
    ):
        raise ValueError("expected_limit must be a bounded positive integer")
    if (
        type(max_events) is not int
        or max_events < 0
        or max_events > AUTHORING_TOOL_AUDIT_MAX_EVENTS
    ):
        raise ValueError("max_events must be a bounded non-negative integer")
    try:
        usage = _project_usage(
            sealed_usage,
            expected_binding=expected_binding,
            expected_limit=expected_limit,
            max_events=max_events,
        )
        if usage is None:
            return None
        audit = _project_audit(
            raw_audit,
            usage=usage,
            max_events=max_events,
        )
        if audit is None:
            return None
        return {"usage": usage, "audit": audit}
    except BaseException:
        return None


def _project_usage(
    value: object,
    *,
    expected_binding: str,
    expected_limit: int,
    max_events: int,
) -> dict[str, object] | None:
    if type(value) is dict and value.get("profile") == (
        AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE
    ):
        return _project_time_only_usage(
            value,
            expected_binding=expected_binding,
            expected_limit=expected_limit,
        )
    if (
        type(value) is not dict
        or len(value) != len(_USAGE_KEYS)
        or set(value) != _USAGE_KEYS
    ):
        return None
    ledger_id = value.get("ledger_id")
    counters = {name: value.get(name) for name in _COUNTER_NAMES}
    if (
        type(value.get("profile")) is not str
        or value.get("profile") != AUTHORING_TOOL_USAGE_PROFILE
        or type(ledger_id) is not str
        or _LEDGER_ID_RE.fullmatch(ledger_id) is None
        or type(value.get("usage_binding")) is not str
        or value.get("usage_binding") != expected_binding
        or type(value.get("state")) is not str
        or value.get("state") != "sealed"
        or type(value.get("limit")) is not int
        or value.get("limit") != expected_limit
        or type(value.get("exhausted")) is not bool
        or any(
            type(counter) is not int
            or counter < 0
            or counter > min(_COUNTER_MAX, max_events)
            for counter in counters.values()
        )
    ):
        return None
    attempted = int(counters["attempted_tool_calls"])
    accepted = int(counters["accepted_tool_calls"])
    completed = int(counters["completed_tool_calls"])
    failed = int(counters["failed_tool_calls"])
    in_flight = int(counters["in_flight_tool_calls"])
    rejected = int(counters["rejected_tool_calls"])
    delivery_failures = int(counters["response_delivery_failures"])
    exhausted = value["exhausted"]
    if not (
        attempted == accepted + rejected
        and accepted == completed
        and in_flight == 0
        and failed <= completed
        and accepted <= expected_limit
        and (rejected == 0 or accepted == expected_limit)
        and delivery_failures <= attempted
        and exhausted is (accepted >= expected_limit)
    ):
        return None
    return {
        "profile": AUTHORING_TOOL_USAGE_PROFILE,
        "ledger_id": ledger_id,
        "usage_binding": expected_binding,
        "state": "sealed",
        "limit": expected_limit,
        "attempted_tool_calls": attempted,
        "accepted_tool_calls": accepted,
        "completed_tool_calls": completed,
        "failed_tool_calls": failed,
        "in_flight_tool_calls": 0,
        "rejected_tool_calls": rejected,
        "response_delivery_failures": delivery_failures,
        "exhausted": exhausted,
    }


def _project_time_only_usage(
    value: dict[str, object],
    *,
    expected_binding: str,
    expected_limit: int,
) -> dict[str, object] | None:
    if len(value) != len(_USAGE_KEYS) or set(value) != _USAGE_KEYS:
        return None
    ledger_id = value.get("ledger_id")
    counters = {name: value.get(name) for name in _COUNTER_NAMES}
    if (
        type(ledger_id) is not str
        or _LEDGER_ID_RE.fullmatch(ledger_id) is None
        or value.get("usage_binding") != expected_binding
        or value.get("state") != "sealed"
        or value.get("limit") is not None
        or value.get("exhausted") is not False
        or any(
            type(counter) is not int or counter < 0 or counter > _COUNTER_MAX
            for counter in counters.values()
        )
    ):
        return None
    attempted = int(counters["attempted_tool_calls"])
    accepted = int(counters["accepted_tool_calls"])
    completed = int(counters["completed_tool_calls"])
    failed = int(counters["failed_tool_calls"])
    in_flight = int(counters["in_flight_tool_calls"])
    rejected = int(counters["rejected_tool_calls"])
    delivery_failures = int(counters["response_delivery_failures"])
    if not (
        attempted == accepted == completed
        and in_flight == 0
        and rejected == 0
        and failed <= completed
        and delivery_failures <= attempted
    ):
        return None
    return {
        "profile": AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE,
        "ledger_id": ledger_id,
        "usage_binding": expected_binding,
        "state": "sealed",
        "limit": None,
        "attempted_tool_calls": attempted,
        "accepted_tool_calls": accepted,
        "completed_tool_calls": completed,
        "failed_tool_calls": failed,
        "in_flight_tool_calls": 0,
        "rejected_tool_calls": 0,
        "response_delivery_failures": delivery_failures,
        "exhausted": False,
    }


def _project_audit(
    value: object,
    *,
    usage: dict[str, object],
    max_events: int,
) -> dict[str, object] | None:
    if type(value) is dict and value.get("profile") == (
        AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE
    ):
        return _project_time_only_audit(
            value,
            usage=usage,
            max_events=max_events,
        )
    if (
        type(value) is not dict
        or len(value) != len(_AUDIT_KEYS)
        or set(value) != _AUDIT_KEYS
        or type(value.get("profile")) is not str
        or value.get("profile") != AUTHORING_TOOL_AUDIT_PROFILE
        or type(value.get("ledger_id")) is not str
        or value.get("ledger_id") != usage["ledger_id"]
        or type(value.get("usage_binding")) is not str
        or value.get("usage_binding") != usage["usage_binding"]
        or type(value.get("state")) is not str
        or value.get("state") != "sealed"
    ):
        return None
    raw_events = value.get("events")
    attempted = usage["attempted_tool_calls"]
    if (
        type(raw_events) is not list
        or len(raw_events) != attempted
        or len(raw_events) > max_events
    ):
        return None
    events: list[dict[str, object]] = []
    failed_events = 0
    budget_rejections = 0
    for sequence, raw_event in enumerate(raw_events, start=1):
        if (
            type(raw_event) is not dict
            or not _valid_tool_event_keys(raw_event)
            or type(raw_event.get("sequence")) is not int
            or raw_event.get("sequence") != sequence
            or not valid_authoring_tool_audit_outcome(
                raw_event.get("tool_name"),
                raw_event.get("operation"),
                raw_event.get("failed"),
                raw_event.get("reason_code"),
            )
        ):
            return None
        event = {
            "sequence": sequence,
            "tool_name": raw_event["tool_name"],
            "operation": raw_event["operation"],
            "failed": raw_event["failed"],
            "reason_code": raw_event["reason_code"],
        }
        header_names = _project_request_header_names(raw_event)
        if header_names is False:
            return None
        if type(header_names) is list:
            event[_TOOL_EVENT_HEADER_NAMES_KEY] = header_names
        events.append(event)
        failed_events += int(event["failed"])
        budget_rejections += int(event["reason_code"] == _BUDGET_REJECTION_REASON)
    if (
        failed_events != usage["failed_tool_calls"] + usage["rejected_tool_calls"]
        or budget_rejections != usage["rejected_tool_calls"]
    ):
        return None
    closure = _project_closure(value.get("closure"), tool_events=events)
    if closure is None:
        return None
    return {
        "profile": AUTHORING_TOOL_AUDIT_PROFILE,
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": events,
        "closure": closure,
    }


def _project_time_only_audit(
    value: dict[str, object],
    *,
    usage: dict[str, object],
    max_events: int,
) -> dict[str, object] | None:
    if (
        len(value) != len(_AUDIT_KEYS)
        or set(value) != _AUDIT_KEYS
        or usage.get("profile") != AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE
        or value.get("ledger_id") != usage.get("ledger_id")
        or value.get("usage_binding") != usage.get("usage_binding")
        or value.get("state") != "sealed"
    ):
        return None
    raw_events = value.get("events")
    attempted = usage.get("attempted_tool_calls")
    if (
        type(raw_events) is not list
        or type(attempted) is not int
        or len(raw_events) != min(attempted, max_events)
        or len(raw_events) > max_events
    ):
        return None
    events: list[dict[str, object]] = []
    last_sequence = 0
    sampled_failed = 0
    for raw_event in raw_events:
        if type(raw_event) is not dict:
            return None
        sequence = raw_event.get("sequence")
        if (
            not _valid_tool_event_keys(raw_event)
            or type(sequence) is not int
            or sequence <= last_sequence
            or sequence > attempted
            or not valid_authoring_tool_audit_outcome(
                raw_event.get("tool_name"),
                raw_event.get("operation"),
                raw_event.get("failed"),
                raw_event.get("reason_code"),
            )
            or raw_event.get("reason_code") == _BUDGET_REJECTION_REASON
        ):
            return None
        event = {
            "sequence": sequence,
            "tool_name": raw_event["tool_name"],
            "operation": raw_event["operation"],
            "failed": raw_event["failed"],
            "reason_code": raw_event["reason_code"],
        }
        header_names = _project_request_header_names(raw_event)
        if header_names is False:
            return None
        if type(header_names) is list:
            event[_TOOL_EVENT_HEADER_NAMES_KEY] = header_names
        events.append(event)
        sampled_failed += int(raw_event["failed"] is True)
        last_sequence = sequence
    if sampled_failed > int(usage["failed_tool_calls"]):
        return None
    if attempted <= max_events and (
        [event["sequence"] for event in events] != list(range(1, attempted + 1))
        or sampled_failed != usage["failed_tool_calls"]
    ):
        return None
    closure = _project_time_only_closure(
        value.get("closure"),
        tool_events=events,
        attempted=attempted,
    )
    if closure is None:
        return None
    return {
        "profile": AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE,
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": events,
        "closure": closure,
    }


def _valid_tool_event_keys(value: dict[str, object]) -> bool:
    keys = set(value)
    return keys == _TOOL_EVENT_KEYS or keys == (
        _TOOL_EVENT_KEYS | {_TOOL_EVENT_HEADER_NAMES_KEY}
    )


def _project_request_header_names(
    value: dict[str, object],
) -> list[str] | bool | None:
    if _TOOL_EVENT_HEADER_NAMES_KEY not in value:
        return None
    names = value.get(_TOOL_EVENT_HEADER_NAMES_KEY)
    if not valid_authoring_tool_audit_request_header_names(
        value.get("tool_name"),
        value.get("operation"),
        names,
    ):
        return False
    assert type(names) is list
    return list(names)


def _project_time_only_closure(
    value: object,
    *,
    tool_events: list[dict[str, object]],
    attempted: int,
) -> dict[str, object] | None:
    if (
        type(value) is not dict
        or len(value) != len(_CLOSURE_KEYS)
        or set(value) != _CLOSURE_KEYS
        or value.get("profile") != AUTHORING_CLOSURE_AUDIT_PROFILE
        or value.get("lifetime_state") != "sealed"
        or value.get("state") not in {"open", "terminal_only"}
    ):
        return None
    raw_events = value.get("events")
    if type(raw_events) is not list or len(raw_events) > 1:
        return None
    events: list[dict[str, object]] = []
    if raw_events:
        raw_event = raw_events[0]
        if type(raw_event) is not dict:
            return None
        sequence = raw_event.get("sequence")
        digest = raw_event.get("candidate_digest")
        if (
            set(raw_event) != _VALIDATION_EVENT_KEYS
            or raw_event.get("transition") != "first_validation_succeeded"
            or type(sequence) is not int
            or sequence <= 0
            or sequence > attempted
            or type(digest) is not str
            or _DIGEST_RE.fullmatch(digest) is None
            or value.get("state") != "terminal_only"
        ):
            return None
        sampled = next(
            (event for event in tool_events if event["sequence"] == sequence),
            None,
        )
        if sampled is not None and not (
            sampled["tool_name"] == "validate_candidate"
            and sampled["reason_code"] == "ok"
        ):
            return None
        events.append(
            {
                "sequence": sequence,
                "transition": "first_validation_succeeded",
                "candidate_digest": digest,
            }
        )
    return {
        "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
        "lifetime_state": "sealed",
        "state": value["state"],
        "events": events,
    }


def _project_closure(
    value: object,
    *,
    tool_events: list[dict[str, object]],
) -> dict[str, object] | None:
    if (
        type(value) is not dict
        or len(value) != len(_CLOSURE_KEYS)
        or set(value) != _CLOSURE_KEYS
        or type(value.get("profile")) is not str
        or value.get("profile") != AUTHORING_CLOSURE_AUDIT_PROFILE
        or type(value.get("lifetime_state")) is not str
        or value.get("lifetime_state") != "sealed"
        or type(value.get("state")) is not str
        or value.get("state") not in _CLOSURE_STATES
    ):
        return None
    raw_events = value.get("events")
    if type(raw_events) is not list or len(raw_events) > 3:
        return None
    events: list[dict[str, object]] = []
    last_sequence = 0
    for raw_event in raw_events:
        event = _project_closure_event(
            raw_event,
            tool_event_count=len(tool_events),
            after_sequence=last_sequence,
        )
        if event is None:
            return None
        events.append(event)
        last_sequence = int(event["sequence"])
    if not _replay_closure(
        tool_events=tool_events,
        closure_events=events,
        reported_state=value["state"],
    ):
        return None
    return {
        "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
        "lifetime_state": "sealed",
        "state": value["state"],
        "events": events,
    }


def _project_closure_event(
    value: object,
    *,
    tool_event_count: int,
    after_sequence: int,
) -> dict[str, object] | None:
    if type(value) is not dict:
        return None
    sequence = value.get("sequence")
    transition = value.get("transition")
    if (
        type(sequence) is not int
        or sequence <= after_sequence
        or sequence > tool_event_count
        or type(transition) is not str
        or transition not in AUTHORING_CLOSURE_AUDIT_TRANSITIONS
    ):
        return None
    if transition in {
        "first_validation_succeeded",
        "repair_revalidation_succeeded",
    }:
        digest = value.get("candidate_digest")
        if (
            len(value) != len(_VALIDATION_EVENT_KEYS)
            or set(value) != _VALIDATION_EVENT_KEYS
            or type(digest) is not str
            or _DIGEST_RE.fullmatch(digest) is None
        ):
            return None
        return {
            "sequence": sequence,
            "transition": transition,
            "candidate_digest": digest,
        }
    if transition in {
        "repairable_static_validation_failed",
        "validation_failed_terminal",
        "repair_mutation_failed",
        "repair_revalidation_failed",
    }:
        if (
            len(value) != len(_VALUE_FREE_EVENT_KEYS)
            or set(value) != _VALUE_FREE_EVENT_KEYS
        ):
            return None
        return {"sequence": sequence, "transition": transition}
    before_digest = value.get("before_digest")
    after_digest = value.get("after_digest")
    changed = value.get("changed_file_count")
    if transition == "repair_mutation_succeeded":
        changed_is_valid = type(changed) is int and 0 < changed <= _COUNTER_MAX
        digest_relation_is_valid = before_digest != after_digest
    else:
        changed_is_valid = type(changed) is int and changed == 0
        digest_relation_is_valid = before_digest == after_digest
    if (
        len(value) != len(_DELTA_EVENT_KEYS)
        or set(value) != _DELTA_EVENT_KEYS
        or type(before_digest) is not str
        or _DIGEST_RE.fullmatch(before_digest) is None
        or type(after_digest) is not str
        or _DIGEST_RE.fullmatch(after_digest) is None
        or not changed_is_valid
        or not digest_relation_is_valid
    ):
        return None
    return {
        "sequence": sequence,
        "transition": transition,
        "before_digest": before_digest,
        "after_digest": after_digest,
        "changed_file_count": changed,
    }


def _replay_closure(
    *,
    tool_events: list[dict[str, object]],
    closure_events: list[dict[str, object]],
    reported_state: object,
) -> bool:
    transitions = {int(event["sequence"]): event for event in closure_events}
    states: set[tuple[str, str | None]] = {("open", None)}
    budget_exhausted = False
    for sequence, tool_event in enumerate(tool_events, start=1):
        closure_event = transitions.get(sequence)
        reason_code = tool_event["reason_code"]
        if budget_exhausted:
            if reason_code != _BUDGET_REJECTION_REASON or closure_event is not None:
                return False
            continue
        if reason_code == _BUDGET_REJECTION_REASON:
            if closure_event is not None or any(
                state != "terminal_only" for state, _digest in states
            ):
                return False
            budget_exhausted = True
            continue
        next_states: set[tuple[str, str | None]] = set()
        for state in states:
            next_states.update(
                _advance_closure(
                    state,
                    tool_event=tool_event,
                    closure_event=closure_event,
                )
            )
        if not next_states:
            return False
        states = next_states
    return any(state == reported_state for state, _digest in states)


def _advance_closure(
    replay_state: tuple[str, str | None],
    *,
    tool_event: dict[str, object],
    closure_event: dict[str, object] | None,
) -> set[tuple[str, str | None]]:
    state, digest = replay_state
    tool_name = tool_event["tool_name"]
    reason_code = tool_event["reason_code"]
    if reason_code == "broker_dispatch_error":
        if state != "terminal_only" and closure_event is None:
            return {("terminal_only", digest)}
        return set()
    if state == "terminal_only":
        if closure_event is None and reason_code == _TERMINAL_STAGE_REASON:
            return {(state, digest)}
        return set()
    if state == "open":
        # The broker aborts the open closure gate before returning this stage
        # result; the unchanged schema has no separate threshold-abort event.
        if reason_code == _TERMINAL_STAGE_REASON:
            return {("terminal_only", digest)} if closure_event is None else set()
        if closure_event is not None:
            if tool_name != "validate_candidate":
                return set()
            transition = closure_event.get("transition")
            if transition == "first_validation_succeeded" and reason_code == "ok":
                candidate_digest = _candidate_digest(
                    closure_event,
                    transition=transition,
                )
                return (
                    {("terminal_only", candidate_digest)}
                    if candidate_digest is not None
                    else set()
                )
            if (
                transition == "repairable_static_validation_failed"
                and reason_code == "tool_error"
            ):
                return {("repair_required", None)}
            if transition == "validation_failed_terminal" and reason_code != "ok":
                return {("terminal_only", None)}
            return set()
        if tool_name == "validate_candidate":
            return set()
        if reason_code in _OPEN_STAGE_REASONS:
            return {(state, digest)}
        if reason_code in {
            _REPAIR_STAGE_REASON,
            _REVALIDATION_STAGE_REASON,
        }:
            return set()
        return {(state, digest)}
    if state == "repair_required":
        if closure_event is None:
            return {(state, digest)} if reason_code == _REPAIR_STAGE_REASON else set()
        if tool_name not in _MUTATION_TOOL_NAMES:
            return set()
        transition = closure_event.get("transition")
        if transition == "repair_mutation_succeeded" and reason_code == "ok":
            after_digest = closure_event.get("after_digest")
            return (
                {("revalidation_required", after_digest)}
                if type(after_digest) is str
                else set()
            )
        if (
            transition
            in {
                "repair_mutation_failed",
                "repair_mutation_no_delta",
            }
            and reason_code == _TERMINAL_STAGE_REASON
        ):
            return {("terminal_only", digest)}
        return set()
    if state == "revalidation_required":
        if closure_event is None:
            return (
                {(state, digest)}
                if reason_code == _REVALIDATION_STAGE_REASON
                else set()
            )
        if tool_name != "validate_candidate":
            return set()
        transition = closure_event.get("transition")
        if transition == "repair_revalidation_succeeded" and reason_code == "ok":
            candidate_digest = _candidate_digest(
                closure_event,
                transition=transition,
            )
            return (
                {("terminal_only", digest)}
                if candidate_digest is not None and candidate_digest == digest
                else set()
            )
        if transition == "repair_revalidation_failed" and reason_code != "ok":
            return {("terminal_only", digest)}
        return set()
    return set()


def _candidate_digest(
    event: dict[str, object] | None,
    *,
    transition: str,
) -> str | None:
    if event is None or event.get("transition") != transition:
        return None
    digest = event.get("candidate_digest")
    return digest if type(digest) is str else None


__all__ = ["project_sealed_authoring_audit"]
