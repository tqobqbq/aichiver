"""Value-free authoring tool usage and outcome audit ledger."""

from __future__ import annotations

from collections.abc import Mapping
import json
import secrets
from threading import Lock

from aichiver.site_ai.authoring.tools.broker.budget import (
    _STAGE_BUDGET_ERROR,
    _tool_response_failed,
)
from aichiver.site_ai.authoring.tools.broker.models import (
    AuthoringToolBrokerError,
)
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    AUTHORING_TOOL_AUDIT_PROFILE,
    AUTHORING_TOOL_AUDIT_REASON_CODES,
    AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE,
    AUTHORING_TOOL_AUDIT_TOOL_NAMES,
    AUTHORING_TOOL_USAGE_PROFILE,
    AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE,
    valid_authoring_tool_audit_operation,
    valid_authoring_tool_audit_outcome,
    valid_authoring_tool_audit_request_header_names,
)
from aichiver.site_ai.authoring.tools.live_fetch_contract import (
    validate_live_fetch_request_headers,
)


_AUDIT_ERROR_PAYLOAD_MAX_CHARS = 65_536
_LEDGER_ID_BYTES = 16
_LIVE_FETCH_BODY_ARGUMENT_ERRORS = frozenset(
    {
        "invalid_body_range",
        "ambiguous_body_query",
        "invalid_body_query",
        "invalid_body_queries",
        "invalid_body_match_range",
    }
)
_LIVE_FETCH_REQUEST_ERRORS = frozenset(
    {
        "ambiguous_live_response",
        "invalid_request_headers",
        "request_headers_url_only",
        "url_or_response_handle_required",
        "invalid_transport",
    }
)
_LIVE_FETCH_INTERNAL_ERRORS = frozenset(
    {
        "tools_unavailable",
        "tool_execution_failed",
        "invalid_tool_result",
        "tool_handler_unavailable",
    }
)
_LIVE_FETCH_INTERNAL_EXCEPTION_CATEGORIES = frozenset(
    {
        "auth_error",
        "challenge_blocked",
        "configuration_error",
        "conflict",
        "historical_acceptance_fail",
        "network_error",
        "not_found",
        "permission_denied",
        "quota_exhausted",
        "record_assert_fail",
        "render_assert_fail",
        "runtime_error",
        "script_error",
        "site_ai_runtime_error",
        "storage_error",
        "structure_assert_fail",
        "timeout",
        "unavailable",
        "unknown_route",
        "validation_error",
        "worker_error",
    }
)


class _AuthoringToolAuditEventLimitExceeded(AuthoringToolBrokerError):
    """The sealed ledger is full and cannot represent another wire attempt."""

def _authoring_tool_audit_event(
    sequence: int,
    *,
    tool_name: str,
    operation: str = "generic",
    reason_code: str,
    request_header_names: tuple[str, ...] = (),
) -> dict[str, object]:
    event: dict[str, object] = {
        "sequence": sequence,
        "tool_name": tool_name,
        "operation": operation,
        "failed": reason_code != "ok",
        "reason_code": reason_code,
    }
    if request_header_names:
        names = list(request_header_names)
        if not valid_authoring_tool_audit_request_header_names(
            tool_name,
            operation,
            names,
        ):
            raise ValueError("invalid authoring tool audit request header names")
        event["request_header_names"] = names
    return event

def _valid_authoring_tool_audit_event(
    value: object,
    *,
    sequence: int,
) -> bool:
    if type(value) is not dict:
        return False
    keys = frozenset(value)
    base_keys = {"sequence", "tool_name", "operation", "failed", "reason_code"}
    if keys not in {
        frozenset(base_keys),
        frozenset({*base_keys, "request_header_names"}),
    }:
        return False
    if "request_header_names" in value and not (
        valid_authoring_tool_audit_request_header_names(
            value.get("tool_name"),
            value.get("operation"),
            value.get("request_header_names"),
        )
    ):
        return False
    return bool(
        type(value.get("sequence")) is int
        and value.get("sequence") == sequence
        and valid_authoring_tool_audit_outcome(
            value.get("tool_name"),
            value.get("operation"),
            value.get("failed"),
            value.get("reason_code"),
        )
    )

class _AuthoringToolUsageLedger:
    """Host-owned accounting for one broker capability lifetime."""

    _TIME_ONLY_HEAD_EVENTS = AUTHORING_TOOL_AUDIT_MAX_EVENTS // 2
    _TIME_ONLY_TAIL_EVENTS = AUTHORING_TOOL_AUDIT_MAX_EVENTS - _TIME_ONLY_HEAD_EVENTS

    def __init__(
        self,
        *,
        limit: int,
        usage_binding: str | None,
        time_only: bool = False,
    ) -> None:
        if (
            type(limit) is not int
            or limit <= 0
            or limit > AUTHORING_TOOL_AUDIT_MAX_EVENTS
        ):
            raise ValueError("authoring tool usage limit is outside its audit bound")
        if type(time_only) is not bool:
            raise TypeError("time_only must be a boolean")
        self._limit = limit
        self._time_only = time_only
        self._usage_binding = usage_binding
        self._ledger_id = secrets.token_hex(_LEDGER_ID_BYTES)
        self._state = "active"
        self._lock = Lock()
        self._next_ticket = 1
        self._in_flight: dict[int, tuple[str, str, tuple[str, ...]]] = {}
        self._events: dict[int, dict[str, object]] = {}
        self._tail_events: dict[int, dict[str, object]] = {}
        self._accepted = 0
        self._completed = 0
        self._failed = 0
        self._rejected = 0
        self._response_delivery_failures = 0

    def admit(
        self,
        *,
        tool_name: str = "unknown",
        operation: str = "generic",
        request_header_names: tuple[str, ...] = (),
    ) -> int | None:
        """Atomically admit one authenticated tools/call into the ledger."""

        if not valid_authoring_tool_audit_operation(tool_name, operation):
            raise ValueError("unsupported authoring tool audit operation")
        if request_header_names and not valid_authoring_tool_audit_request_header_names(
            tool_name,
            operation,
            list(request_header_names),
        ):
            raise ValueError("invalid authoring tool audit request header names")
        with self._lock:
            self._require_active_locked()
            if (
                not self._time_only
                and self._next_ticket > AUTHORING_TOOL_AUDIT_MAX_EVENTS
            ):
                raise _AuthoringToolAuditEventLimitExceeded(
                    "authoring tool audit event budget is exhausted"
                )
            ticket = self._next_ticket
            self._next_ticket += 1
            if not self._time_only and self._accepted >= self._limit:
                self._rejected += 1
                self._record_event_locked(
                    ticket,
                    _authoring_tool_audit_event(
                        ticket,
                        tool_name=tool_name,
                        operation=operation,
                        reason_code="authoring_tool_budget_exhausted",
                        request_header_names=request_header_names,
                    ),
                )
                self._validate_locked()
                return None
            self._accepted += 1
            self._in_flight[ticket] = (
                tool_name,
                operation,
                request_header_names,
            )
            self._validate_locked()
            return ticket

    def complete(
        self,
        ticket: int,
        *,
        failed: bool,
        reason_code: str | None = None,
    ) -> None:
        if type(failed) is not bool:
            raise TypeError("failed must be bool")
        resolved_reason = reason_code or ("tool_error" if failed else "ok")
        if resolved_reason not in AUTHORING_TOOL_AUDIT_REASON_CODES or failed is (
            resolved_reason == "ok"
        ):
            raise ValueError("invalid authoring tool audit outcome")
        with self._lock:
            self._require_active_locked()
            if type(ticket) is not int or ticket not in self._in_flight:
                raise AuthoringToolBrokerError(
                    "authoring tool usage reservation is invalid"
                )
            tool_name, operation, request_header_names = self._in_flight[ticket]
            if not valid_authoring_tool_audit_outcome(
                tool_name,
                operation,
                failed,
                resolved_reason,
            ):
                raise ValueError("invalid authoring tool audit outcome")
            self._in_flight.pop(ticket)
            self._record_event_locked(
                ticket,
                _authoring_tool_audit_event(
                    ticket,
                    tool_name=tool_name,
                    operation=operation,
                    reason_code=resolved_reason,
                    request_header_names=request_header_names,
                ),
            )
            self._completed += 1
            if failed:
                self._failed += 1
            self._validate_locked()

    def _record_event_locked(
        self,
        ticket: int,
        event: dict[str, object],
    ) -> None:
        if not self._time_only or ticket <= self._TIME_ONLY_HEAD_EVENTS:
            self._events[ticket] = event
            return
        self._tail_events[ticket] = event
        while len(self._tail_events) > self._TIME_ONLY_TAIL_EVENTS:
            self._tail_events.pop(min(self._tail_events))

    def _sampled_events_locked(self) -> dict[int, dict[str, object]]:
        if not self._time_only:
            return self._events
        return {**self._events, **self._tail_events}

    def record_response_delivery_failure(self) -> None:
        with self._lock:
            self._require_active_locked()
            self._response_delivery_failures += 1
            self._validate_locked()

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            self._validate_locked()
            return self._snapshot_locked()

    def audit_snapshot(self) -> dict[str, object]:
        with self._lock:
            self._validate_locked()
            return self._audit_snapshot_locked()

    def seal(self) -> dict[str, object]:
        with self._lock:
            self._require_active_locked()
            if self._in_flight:
                raise AuthoringToolBrokerError(
                    "authoring tool usage cannot seal with calls in flight"
                )
            self._state = "sealed"
            self._validate_locked()
            return self._snapshot_locked()

    def _require_active_locked(self) -> None:
        if self._state != "active":
            raise AuthoringToolBrokerError("authoring tool usage is already sealed")

    def _validate_locked(self) -> None:
        in_flight = len(self._in_flight)
        completed_or_rejected = self._completed + self._rejected
        sampled_events = self._sampled_events_locked()
        failed_events = sum(
            event.get("failed") is True for event in sampled_events.values()
        )
        if self._time_only:
            if (
                self._state not in {"active", "sealed"}
                or self._next_ticket <= 0
                or self._accepted < 0
                or self._completed < 0
                or self._failed < 0
                or self._rejected != 0
                or self._response_delivery_failures < 0
                or self._completed + in_flight != self._accepted
                or self._accepted != self._next_ticket - 1
                or self._failed > self._completed
                or self._response_delivery_failures > self._accepted
                or (self._state == "sealed" and in_flight != 0)
                or len(sampled_events) > AUTHORING_TOOL_AUDIT_MAX_EVENTS
                or set(self._events).intersection(self._tail_events)
                or set(sampled_events).intersection(self._in_flight)
                or failed_events > self._failed
                or any(
                    sequence <= 0
                    or sequence >= self._next_ticket
                    or not _valid_authoring_tool_audit_event(
                        event,
                        sequence=sequence,
                    )
                    for sequence, event in sampled_events.items()
                )
            ):
                raise AuthoringToolBrokerError("authoring tool usage ledger is invalid")
            return
        if (
            self._state not in {"active", "sealed"}
            or self._limit > AUTHORING_TOOL_AUDIT_MAX_EVENTS
            or self._next_ticket > AUTHORING_TOOL_AUDIT_MAX_EVENTS + 1
            or self._accepted < 0
            or self._completed < 0
            or self._failed < 0
            or self._rejected < 0
            or self._response_delivery_failures < 0
            or self._accepted > self._limit
            or (self._rejected > 0 and self._accepted != self._limit)
            or self._completed + in_flight != self._accepted
            or self._failed > self._completed
            or self._response_delivery_failures > self._accepted + self._rejected
            or (self._state == "sealed" and in_flight != 0)
            or len(self._events) != completed_or_rejected
            or set(self._events).intersection(self._in_flight)
            or set(self._events).union(self._in_flight)
            != set(range(1, self._next_ticket))
            or failed_events != self._failed + self._rejected
            or any(
                not _valid_authoring_tool_audit_event(event, sequence=sequence)
                for sequence, event in self._events.items()
            )
        ):
            raise AuthoringToolBrokerError("authoring tool usage ledger is invalid")

    def _snapshot_locked(self) -> dict[str, object]:
        in_flight = len(self._in_flight)
        return {
            "profile": (
                AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE
                if self._time_only
                else AUTHORING_TOOL_USAGE_PROFILE
            ),
            "ledger_id": self._ledger_id,
            "usage_binding": self._usage_binding,
            "state": self._state,
            "limit": None if self._time_only else self._limit,
            "attempted_tool_calls": self._accepted + self._rejected,
            "accepted_tool_calls": self._accepted,
            "completed_tool_calls": self._completed,
            "failed_tool_calls": self._failed,
            "in_flight_tool_calls": in_flight,
            "rejected_tool_calls": self._rejected,
            "response_delivery_failures": self._response_delivery_failures,
            "exhausted": (False if self._time_only else self._accepted >= self._limit),
        }

    def _audit_snapshot_locked(self) -> dict[str, object]:
        return {
            "profile": (
                AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE
                if self._time_only
                else AUTHORING_TOOL_AUDIT_PROFILE
            ),
            "ledger_id": self._ledger_id,
            "usage_binding": self._usage_binding,
            "state": self._state,
            "events": [
                dict(self._sampled_events_locked()[sequence])
                for sequence in sorted(self._sampled_events_locked())
            ],
        }

def _authoring_tool_audit_name(request: object) -> str:
    params = request.get("params") if isinstance(request, Mapping) else None
    name = params.get("name") if isinstance(params, Mapping) else None
    return (
        name
        if type(name) is str and name in AUTHORING_TOOL_AUDIT_TOOL_NAMES
        else "unknown"
    )

def _authoring_tool_audit_operation(request: object) -> str:
    """Classify only the authenticated call shape; retain no argument value."""

    params = request.get("params") if isinstance(request, Mapping) else None
    name = params.get("name") if isinstance(params, Mapping) else None
    if name != "fetch_live_url":
        return "generic"
    arguments = params.get("arguments") if isinstance(params, Mapping) else None
    if not isinstance(arguments, Mapping):
        return "live_invalid"
    raw_url = arguments.get("url")
    raw_handle = arguments.get("response_handle")
    has_url = type(raw_url) is str and bool(raw_url.strip())
    has_handle = type(raw_handle) is str and bool(raw_handle.strip())
    if has_url and not has_handle:
        return "live_url_request"
    if has_handle and not has_url:
        return "live_response_handle"
    return "live_invalid"

def _authoring_tool_audit_request_header_names(
    request: object,
) -> tuple[str, ...]:
    """Return canonical safe names only when the entire header map is valid."""

    if _authoring_tool_audit_operation(request) != "live_url_request":
        return ()
    params = request.get("params") if isinstance(request, Mapping) else None
    arguments = params.get("arguments") if isinstance(params, Mapping) else None
    if not isinstance(arguments, Mapping) or "request_headers" not in arguments:
        return ()
    validated, error = validate_live_fetch_request_headers(
        arguments.get("request_headers")
    )
    if error is not None or not validated:
        return ()
    return tuple(sorted(name.casefold() for name in validated))

def _live_fetch_response_audit_reason(payload: Mapping[str, object]) -> str:
    """Map the delivered, leakage-cleared outer payload to one value-free code."""

    status = payload.get("status")
    error = payload.get("error")
    error_code = error if type(error) is str else ""
    if status == "fetch_failed":
        http_status = payload.get("http_status")
        if (
            type(http_status) is int
            and 100 <= http_status <= 599
            and not 200 <= http_status < 300
        ):
            return "live_fetch_http_non2xx"
        if "http_status" in payload and http_status is None and error_code:
            return "live_fetch_transport_failed"
        return "live_fetch_other_error"
    if status != "error":
        return "live_fetch_other_error"
    if error_code in _LIVE_FETCH_BODY_ARGUMENT_ERRORS:
        return "live_fetch_body_arguments_invalid"
    if error_code in _LIVE_FETCH_REQUEST_ERRORS:
        return "live_fetch_request_invalid"
    if error_code == "unknown_response_handle":
        return "live_fetch_response_handle_unknown"
    if error_code == "invalid_url":
        return "live_fetch_url_invalid"
    if error_code == "network_target_blocked":
        reason = payload.get("reason")
        if reason == "dns_resolution_failed":
            return "live_fetch_dns_failed"
        if reason == "non_public_target":
            return "live_fetch_target_blocked"
        return "live_fetch_other_error"
    if error_code == "unknown_fetch_route":
        return "live_fetch_route_invalid"
    if error_code == "fetch_route_unavailable":
        return "live_fetch_route_unavailable"
    if error_code == "rate_limited":
        return "live_fetch_rate_limited"
    if error_code == "global_rate_limit_unavailable":
        return "live_fetch_rate_limit_unavailable"
    if error_code in {
        "live_exploration_disabled",
        "validation_live_evidence_budget_exhausted",
    }:
        return "live_fetch_unavailable"
    if error_code == "model_visible_leakage_blocked":
        return "live_fetch_visibility_blocked"
    if error_code in {
        "model_visibility_scan_unavailable",
        "model_visibility_audit_unavailable",
    }:
        return "live_fetch_visibility_unavailable"
    category = payload.get("category")
    internal_exception = bool(
        set(payload) == {"status", "error", "category", "message"}
        and error_code
        and type(category) is str
        and category in _LIVE_FETCH_INTERNAL_EXCEPTION_CATEGORIES
        and type(payload.get("message")) is str
    )
    if error_code in _LIVE_FETCH_INTERNAL_ERRORS or internal_exception:
        return "live_fetch_internal_error"
    return "live_fetch_other_error"

def _tool_response_audit_reason(
    response: object,
    *,
    tool_name: str = "unknown",
) -> str:
    """Collapse a tool response to one fixed code without retaining its data."""

    if not _tool_response_failed(response):
        return "ok"
    if not isinstance(response, Mapping) or "error" in response:
        return "jsonrpc_error"
    result = response.get("result")
    content = result.get("content") if isinstance(result, Mapping) else None
    if not isinstance(content, list) or len(content) != 1:
        return "tool_error"
    item = content[0]
    text = item.get("text") if isinstance(item, Mapping) else None
    if not isinstance(text, str) or len(text) > _AUDIT_ERROR_PAYLOAD_MAX_CHARS:
        return "tool_error"
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return "tool_error"
    if not isinstance(payload, Mapping):
        return "tool_error"
    reason_code = payload.get("reason_code")
    if (
        tool_name == "patch_draft_files"
        and type(reason_code) is str
        and reason_code
        in {
            "digest_mismatch",
            "replacement_cardinality_mismatch",
        }
    ):
        return reason_code
    error = payload.get("error")
    if error == "invalid_tool_arguments":
        return "invalid_tool_arguments"
    if error == "authoring_tool_budget_exhausted":
        return "authoring_tool_budget_exhausted"
    if error == _STAGE_BUDGET_ERROR:
        stage = payload.get("stage")
        if type(stage) is str and stage in {
            "draft_required",
            "progress_required",
            "broad_discovery_closed",
            "finish_required",
            "validation_required",
            "repair_required",
            "revalidation_required",
            "terminal_required",
        }:
            return f"authoring_stage_{stage}"
        return "tool_error"
    if type(error) is str and error in {
        "tool_not_allowed_in_fresh_authoring",
        "tool_not_allowed_in_validation_revision",
    }:
        return "tool_not_allowed"
    if tool_name == "fetch_live_url":
        return _live_fetch_response_audit_reason(payload)
    return "tool_error"
