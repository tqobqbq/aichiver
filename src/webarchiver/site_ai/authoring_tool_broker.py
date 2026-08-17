"""Host-side capability broker for autonomous authoring MCP requests."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import tempfile
import time
from threading import Event, Lock, Thread
from types import SimpleNamespace
from typing import Any

from sqlalchemy.orm import Session

from webarchiver.application.archive_service import ArchiveService
from webarchiver.integer_limits import SIGNED_INT32_MAX
from webarchiver.route_packages.execution_context import current_execution_scope
from webarchiver.site_ai.mcp_meta import SiteAiMetaTools
from webarchiver.site_ai.mcp_runtime import BROKER_SOCKET_ENV, BROKER_TOKEN_ENV
from webarchiver.site_ai.mcp_server import MAX_REQUEST_BYTES, handle_request
from webarchiver.site_ai.limits import LifecycleLimits
from webarchiver.site_ai.live_fetch_provenance import LiveFetchProvenance
from webarchiver.site_ai.live_fetch_headers import (
    validate_live_fetch_request_headers,
)
from webarchiver.site_ai.review_assets import (
    ApprovedKnowledgeSnapshot,
    capture_approved_knowledge_snapshot,
    ensure_global_knowledge,
    require_candidate_knowledge_scope_id,
)
from webarchiver.site_ai.authoring_tool_contract import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AUTHORING_CLOSURE_AUDIT_TRANSITIONS,
    AUTHORING_DRAFT_DIRECT_TOOL_NAMES,
    AUTHORING_FINISH_DIRECT_TOOL_NAMES,
    AUTHORING_MUTATION_DIRECT_TOOL_NAMES,
    AUTHORING_POST_DISCOVERY_DIRECT_TOOL_NAMES,
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    AUTHORING_TOOL_AUDIT_PROFILE,
    AUTHORING_TOOL_AUDIT_TIME_ONLY_PROFILE,
    AUTHORING_TOOL_AUDIT_REASON_CODES,
    AUTHORING_TOOL_AUDIT_TOOL_NAMES,
    AUTHORING_TOOL_USAGE_PROFILE,
    AUTHORING_TOOL_USAGE_TIME_ONLY_PROFILE,
    DEFAULT_AUTHORING_TOOL_CALL_LIMIT,
    FRESH_AUTHORING_CAPABILITY_PROFILE,
    FRESH_AUTHORING_TOOL_NAMES as _FRESH_AUTHORING_TOOL_NAMES,
    VALIDATION_REVISION_CAPABILITY_PROFILE,
    VALIDATION_REVISION_TOOL_NAMES as _VALIDATION_REVISION_TOOL_NAMES,
    valid_authoring_tool_audit_operation,
    valid_authoring_tool_audit_outcome,
    valid_authoring_tool_audit_request_header_names,
    site_ai_generation_time_only_enabled,
)
from webarchiver.site_ai.package_tree import (
    PackageTree,
    PackageTreeLimitExceeded,
    SITE_AI_CANDIDATE_TREE_LIMITS,
)
from webarchiver.site_ai.tool_catalog import (
    AUTHORING_STAGE_NOTICE_POLICY,
    VALIDATION_REVISION_DIRECT_TOOL_NAMES,
)
from webarchiver.site_ai.tools import SiteAiToolContext
from webarchiver.storage.factory import build_artifact_storage

_BROKER_ENVELOPE_BYTES = MAX_REQUEST_BYTES + 4096
_BROKER_SHUTDOWN_TIMEOUT_SECONDS = 5.0
_AUDIT_ERROR_PAYLOAD_MAX_CHARS = 65_536
_TOKEN_BYTES = 32
_LEDGER_ID_BYTES = 16
_AUTHORING_CLOSURE_LIMIT_ERROR = "authoring closure candidate exceeds host limits"
_AUTHORING_CLOSURE_CAPTURE_LIMITS = SITE_AI_CANDIDATE_TREE_LIMITS

_USAGE_BINDING_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,255}\Z")
_BUDGET_EXHAUSTED_PAYLOAD = json.dumps(
    {"status": "error", "error": "authoring_tool_budget_exhausted"},
    separators=(",", ":"),
)
_AUTHORING_AUDIT_TRANSPORT_CLOSED = "authoring_tool_audit_transport_closed"

_AUTHORING_POST_DISCOVERY_INDIRECT_TOOLS = frozenset(
    {
        "profile_page_codec",
        "scan_page_codec_relations",
        "render_page_codec_preview",
        "merge_page_codecs",
    }
)
_AUTHORING_MUTATION_INDIRECT_TOOLS = frozenset({"merge_page_codecs"})
_STAGE_BUDGET_ERROR = "authoring_stage_budget_reserved"
_AUTHORING_STAGE_MIN_CALL_LIMIT = 12
_AUTHORING_STAGE_MAX_CALLS = 100
_AUTHORING_EXPLORATION_CADENCE = 10
_AUTHORING_STAGE_NOTICE_FIELD = "authoring_stage_notice"
_AUTHORING_STAGE_NOTICE = AUTHORING_STAGE_NOTICE_POLICY
_AUTHORING_STAGE_TERMINAL_FIELD = "authoring_stage_terminal"
_AUTHORING_STAGE_TERMINAL = {
    "stage": "terminal_required",
    "tool_calls_allowed": False,
    "next_action": "finish",
    "payload_json": "{}",
    "refuse_only_if": "known_reliability_gap",
}
_TIME_ONLY_SKELETON_NOTICE = (
    "Non-terminal time advisory: no required router.py/lifecycle.py skeleton is "
    "present. Establish the smallest structurally complete candidate now, then "
    "continue evidence-backed completion. Validate only after the semantic "
    "completeness checklist is closed. All authoring tools "
    "remain available until the sole deadline unless successful validation seals "
    "the candidate; this advisory adds no gate."
)
_TIME_ONLY_CONVERGE_NOTICE = (
    "Non-terminal time advisory: converge now on the smallest complete, useful "
    "candidate; validate only after its semantic completeness checklist is closed. All "
    "authoring tools remain available until the sole deadline unless successful "
    "validation seals the candidate; this advisory adds no gate."
)
_TIME_ONLY_URGENT_NOTICE = (
    "Non-terminal urgent time advisory: stop optional expansion, close only "
    "required completeness gaps, then validate if and only if the semantic checklist "
    "is closed; otherwise make an evidence-based refusal. All authoring tools remain available until the sole "
    "deadline unless successful validation seals the candidate; this advisory "
    "adds no gate."
)
_VALIDATED_TERMINAL_MESSAGE = (
    "The exact candidate already passed static validation and is sealed. "
    "This rejected tool call made no candidate byte change and did not invalidate "
    "that success. Call no more tools. Return action=finish with payload_json "
    "exactly '{}', unless you independently know the sealed candidate has a "
    "reliability gap; never refuse merely because this post-validation call was "
    "rejected."
)
_CAPABILITY_TOOL_NAMES = {
    FRESH_AUTHORING_CAPABILITY_PROFILE: _FRESH_AUTHORING_TOOL_NAMES,
    VALIDATION_REVISION_CAPABILITY_PROFILE: _VALIDATION_REVISION_TOOL_NAMES,
}

SessionScope = Callable[[], AbstractContextManager[Session]]
LimitsProvider = Callable[[], LifecycleLimits | Mapping[str, object]]


class AuthoringToolBrokerError(RuntimeError):
    """The authoring capability endpoint could not be established or trusted."""


class _AuthoringToolAuditEventLimitExceeded(AuthoringToolBrokerError):
    """The sealed ledger is full and cannot represent another wire attempt."""


@dataclass(frozen=True, slots=True)
class AuthoringToolCapability:
    socket_path: Path
    token: str

    def environment(self) -> dict[str, str]:
        return {
            BROKER_SOCKET_ENV: os.fspath(self.socket_path),
            BROKER_TOKEN_ENV: self.token,
        }


@dataclass(frozen=True, slots=True)
class _AuthoringStageTool:
    effective_name: str
    draft: bool
    post_discovery: bool
    finish: bool
    mutation: bool


@dataclass(frozen=True, slots=True)
class _ClosureTree:
    digest: str
    entries: tuple[tuple[str, int, str], ...]


@dataclass(frozen=True, slots=True)
class _AuthoringStageAdmission:
    kind: str


class _AuthoringClosureGate:
    """Seal validation and its single repair lane into a value-free audit."""

    _TERMINAL = "terminal_only"

    def __init__(
        self,
        *,
        package_path: Path,
        validation_revision: bool,
    ) -> None:
        if type(validation_revision) is not bool:
            raise TypeError("validation_revision must be a boolean")
        self._package_path = package_path
        self._lock = Lock()
        self._lifetime_state = "active"
        self._state = "open"
        self._events: list[dict[str, object]] = []

    def block_reason(self, request: object) -> str | None:
        with self._lock:
            self._require_active_locked()
            if self._state == self._TERMINAL:
                validated = bool(
                    self._events
                    and self._events[-1].get("transition")
                    in {
                        "first_validation_succeeded",
                        "repair_revalidation_succeeded",
                    }
                )
                return (
                    "validated_terminal_required" if validated else "terminal_required"
                )
            return None

    def before_dispatch(self, request: object) -> None:
        with self._lock:
            self._require_active_locked()

    def record_result(
        self,
        sequence: int,
        request: object,
        response: object,
    ) -> object:
        with self._lock:
            self._require_active_locked()
            name = _direct_tool_call_name(request)
            if self._state == "open" and name == "validate_candidate":
                return self._record_first_validation(sequence, response)
            if self._state == "revalidation_required" and name == "validate_candidate":
                return self._record_revalidation(sequence, response)
            return response

    def record_stage_transition(
        self,
        sequence: int,
        transition: str,
        *,
        before: _ClosureTree | None = None,
        after: _ClosureTree | None = None,
    ) -> None:
        """Record one host-proven validation-stage transition without values."""

        with self._lock:
            self._require_active_locked()
            if transition == "repairable_static_validation_failed":
                self._require_state("open")
                self._append_value_free(sequence, transition)
                self._state = "repair_required"
                return
            if transition == "validation_failed_terminal":
                self._require_state("open")
                self._append_value_free(sequence, transition)
                self._state = self._TERMINAL
                return
            if transition == "repair_mutation_succeeded":
                self._require_state("repair_required")
                if before is None or after is None or before.digest == after.digest:
                    raise AuthoringToolBrokerError("authoring closure audit is invalid")
                event = _closure_delta_event(
                    sequence,
                    transition=transition,
                    before=before,
                    after=after,
                )
                if event["changed_file_count"] <= 0:
                    raise AuthoringToolBrokerError("authoring closure audit is invalid")
                self._events.append(event)
                self._state = "revalidation_required"
                return
            if transition == "repair_mutation_no_delta":
                self._require_state("repair_required")
                if before is None or after is None or before != after:
                    raise AuthoringToolBrokerError("authoring closure audit is invalid")
                self._events.append(
                    _closure_delta_event(
                        sequence,
                        transition=transition,
                        before=before,
                        after=after,
                    )
                )
                self._state = self._TERMINAL
                return
            if transition == "repair_mutation_failed":
                self._require_state("repair_required")
                self._append_value_free(sequence, transition)
                self._state = self._TERMINAL
                return
            raise AuthoringToolBrokerError("authoring closure audit is invalid")

    def seal(self) -> None:
        with self._lock:
            self._require_active_locked()
            self._validate_locked()
            self._lifetime_state = "sealed"

    def abort(self) -> None:
        """Irreversibly close repair after a host-side failure."""

        with self._lock:
            self._require_active_locked()
            self._state = self._TERMINAL

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            self._validate_locked()
            return {
                "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
                "lifetime_state": self._lifetime_state,
                "state": self._state,
                "events": [dict(event) for event in self._events],
            }

    def _record_first_validation(self, sequence: int, response: object) -> object:
        if _tool_response_failed(response):
            return response
        tree = _capture_closure_tree(self._package_path)
        if _tool_response_digest(response) != tree.digest:
            return _tool_stage_budget_response_from_response(
                response,
                reason="terminal_required",
            )
        self._events.append(
            {
                "sequence": sequence,
                "transition": "first_validation_succeeded",
                "candidate_digest": tree.digest,
            }
        )
        self._state = self._TERMINAL
        return _with_authoring_stage_terminal(response)

    def _record_revalidation(self, sequence: int, response: object) -> object:
        self._state = self._TERMINAL
        if _tool_response_failed(response):
            self._append_value_free(sequence, "repair_revalidation_failed")
            return response
        tree = _capture_closure_tree(self._package_path)
        if _tool_response_digest(response) != tree.digest:
            self._append_value_free(sequence, "repair_revalidation_failed")
            return _tool_stage_budget_response_from_response(
                response,
                reason="terminal_required",
            )
        self._events.append(
            {
                "sequence": sequence,
                "transition": "repair_revalidation_succeeded",
                "candidate_digest": tree.digest,
            }
        )
        self._state = self._TERMINAL
        return _with_authoring_stage_terminal(response)

    def _append_value_free(self, sequence: int, transition: str) -> None:
        self._events.append({"sequence": sequence, "transition": transition})

    def _require_state(self, expected: str) -> None:
        if self._state != expected:
            raise AuthoringToolBrokerError("authoring closure audit is invalid")

    def _require_active_locked(self) -> None:
        if self._lifetime_state != "active":
            raise AuthoringToolBrokerError("authoring closure gate is already sealed")

    def _validate_locked(self) -> None:
        if self._lifetime_state not in {"active", "sealed"} or self._state not in {
            "open",
            "repair_required",
            "revalidation_required",
            self._TERMINAL,
        }:
            raise AuthoringToolBrokerError("authoring closure audit is invalid")
        last_sequence = 0
        replay_state = "open"
        current_digest: str | None = None
        if len(self._events) > 3:
            raise AuthoringToolBrokerError("authoring closure audit is invalid")
        for event in self._events:
            sequence = event.get("sequence")
            transition = event.get("transition")
            if (
                type(sequence) is not int
                or sequence <= last_sequence
                or type(transition) is not str
                or transition not in AUTHORING_CLOSURE_AUDIT_TRANSITIONS
            ):
                raise AuthoringToolBrokerError("authoring closure audit is invalid")
            if transition in {
                "first_validation_succeeded",
                "repair_revalidation_succeeded",
            }:
                digest = event.get("candidate_digest")
                valid_shape = (
                    set(event) == {"sequence", "transition", "candidate_digest"}
                    and type(digest) is str
                    and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
                )
            elif transition in {
                "repairable_static_validation_failed",
                "validation_failed_terminal",
                "repair_mutation_failed",
                "repair_revalidation_failed",
            }:
                valid_shape = set(event) == {"sequence", "transition"}
            else:
                before_digest = event.get("before_digest")
                after_digest = event.get("after_digest")
                changed_file_count = event.get("changed_file_count")
                valid_shape = (
                    set(event)
                    == {
                        "sequence",
                        "transition",
                        "before_digest",
                        "after_digest",
                        "changed_file_count",
                    }
                    and type(before_digest) is str
                    and re.fullmatch(r"[0-9a-f]{64}", before_digest) is not None
                    and type(after_digest) is str
                    and re.fullmatch(r"[0-9a-f]{64}", after_digest) is not None
                    and type(changed_file_count) is int
                    and 0 <= changed_file_count
                )
            if not valid_shape:
                raise AuthoringToolBrokerError("authoring closure audit is invalid")
            if replay_state == "open":
                expected_transitions = {
                    "first_validation_succeeded",
                    "repairable_static_validation_failed",
                    "validation_failed_terminal",
                }
            elif replay_state == "repair_required":
                expected_transitions = {
                    "repair_mutation_succeeded",
                    "repair_mutation_failed",
                    "repair_mutation_no_delta",
                }
            elif replay_state == "revalidation_required":
                expected_transitions = {
                    "repair_revalidation_succeeded",
                    "repair_revalidation_failed",
                }
            else:
                expected_transitions = set()
            if transition not in expected_transitions:
                raise AuthoringToolBrokerError("authoring closure audit is invalid")

            if transition == "first_validation_succeeded":
                current_digest = event["candidate_digest"]  # type: ignore[assignment]
                replay_state = self._TERMINAL
            elif transition == "repairable_static_validation_failed":
                replay_state = "repair_required"
            elif transition == "validation_failed_terminal":
                replay_state = self._TERMINAL
            elif transition == "repair_mutation_succeeded":
                before_digest = event["before_digest"]
                after_digest = event["after_digest"]
                if before_digest == after_digest or event["changed_file_count"] <= 0:
                    raise AuthoringToolBrokerError("authoring closure audit is invalid")
                current_digest = after_digest  # type: ignore[assignment]
                replay_state = "revalidation_required"
            elif transition == "repair_mutation_no_delta":
                if (
                    event["before_digest"] != event["after_digest"]
                    or event["changed_file_count"] != 0
                ):
                    raise AuthoringToolBrokerError("authoring closure audit is invalid")
                replay_state = self._TERMINAL
            elif transition in {
                "repair_mutation_failed",
                "repair_revalidation_failed",
            }:
                replay_state = self._TERMINAL
            else:
                if (
                    current_digest is None
                    or event["candidate_digest"] != current_digest
                ):
                    raise AuthoringToolBrokerError("authoring closure audit is invalid")
                replay_state = self._TERMINAL
            last_sequence = sequence
        if self._state not in {replay_state, self._TERMINAL}:
            raise AuthoringToolBrokerError("authoring closure audit is invalid")


class _AuthoringStageBudget:
    """One-way, charged handoff from broad evidence to draft completion."""

    def __init__(
        self,
        *,
        limit: int,
        draft_established: bool,
        time_only: bool = False,
        wall_time_limit_seconds: float | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(time_only) is not bool:
            raise TypeError("time_only must be a boolean")
        self._limit = limit
        self._time_only = time_only
        self._count_enabled = limit >= _AUTHORING_STAGE_MIN_CALL_LIMIT
        self._pre_draft_limit = limit // 5
        self._broad_discovery_limit = (limit * 2) // 5
        self._draft_only_limit = limit // 2
        self._validation_limit = (limit * 7) // 10
        self._terminal_limit = (limit * 4) // 5
        self._draft_established = bool(draft_established)
        self._exploration_since_mutation = 0
        self._validation_repair_state = "open"
        self._closing_soon_notified = False
        self._time_only_notice_stage = 0
        self._admissions: dict[int, _AuthoringStageAdmission] = {}
        self._wall_time_limit_seconds = wall_time_limit_seconds
        self._clock = clock
        self._started = float(clock())

    def block_reason(
        self,
        ticket: int,
        tool: _AuthoringStageTool,
    ) -> str | None:
        if self._time_only:
            # Closure still freezes the candidate immediately after the first
            # successful static validation.  Before that success, discovery,
            # mutation, failed validation, and another repair attempt are all
            # admitted until the logical Codex deadline.
            self._reserve(ticket, kind="ordinary")
            return None
        if self._validation_repair_state == "terminal":
            return "terminal_required"
        if self._validation_repair_state == "validation_in_flight":
            return "validation_required"
        if self._validation_repair_state == "mutation_in_flight":
            return "repair_required"
        if self._validation_repair_state == "revalidation_in_flight":
            return "revalidation_required"
        if self._validation_repair_state == "repair_required":
            if not tool.mutation:
                return "repair_required"
            self._validation_repair_state = "mutation_in_flight"
            self._reserve(ticket, kind="repair_mutation")
            return None
        if self._validation_repair_state == "revalidation_required":
            if tool.effective_name != "validate_candidate":
                return "revalidation_required"
            self._validation_repair_state = "revalidation_in_flight"
            self._reserve(ticket, kind="repair_revalidation")
            return None

        wall_fraction = self._wall_fraction()
        terminal_due = wall_fraction >= 0.80 or (
            self._count_enabled and ticket > self._terminal_limit
        )
        validation_due = wall_fraction >= 0.70 or (
            self._count_enabled and ticket > self._validation_limit
        )
        if tool.effective_name == "validate_candidate":
            self._validation_repair_state = "validation_in_flight"
            self._reserve(ticket, kind="closing_validation")
            return None
        if terminal_due:
            return "terminal_required"
        if validation_due:
            return "validation_required"
        if not tool.finish and (
            wall_fraction >= 0.50
            or (self._count_enabled and ticket > self._draft_only_limit)
        ):
            return "finish_required"
        if (
            not self._draft_established
            and not tool.draft
            and (
                wall_fraction >= 0.20
                or (self._count_enabled and ticket > self._pre_draft_limit)
            )
        ):
            return "draft_required"
        if (
            self._draft_established
            and self._exploration_since_mutation >= _AUTHORING_EXPLORATION_CADENCE
            and not tool.draft
        ):
            return "progress_required"
        if not tool.post_discovery and (
            wall_fraction >= 0.35
            or (self._count_enabled and ticket > self._broad_discovery_limit)
        ):
            return "broad_discovery_closed"
        self._reserve(ticket, kind="ordinary")
        return None

    def _reserve(self, ticket: int, *, kind: str) -> None:
        if type(ticket) is not int or ticket <= 0 or ticket in self._admissions:
            raise AuthoringToolBrokerError("authoring stage reservation is invalid")
        self._admissions[ticket] = _AuthoringStageAdmission(kind=kind)

    def _wall_fraction(self) -> float:
        if self._wall_time_limit_seconds is None:
            return 0.0
        return max(0.0, float(self._clock()) - self._started) / (
            self._wall_time_limit_seconds
        )

    def record_result(
        self,
        ticket: int,
        tool: _AuthoringStageTool,
        response: object,
        *,
        required_skeleton_present: bool,
        mutation_changed: bool | None,
    ) -> tuple[object, bool, str | None]:
        admission = self._admissions.pop(ticket, None)
        if admission is None:
            raise AuthoringToolBrokerError("authoring stage completion is invalid")
        if (tool.mutation and mutation_changed is None) or (
            not tool.mutation and mutation_changed is not None
        ):
            raise AuthoringToolBrokerError("authoring mutation evidence is invalid")
        failed = _tool_response_failed(response)
        changed = mutation_changed is True
        # The broker supplies a fresh tree observation for every completed call.
        # Keeping this current matters when a successful mutation creates or
        # removes one of the required files and the next advisory is carried by a
        # non-mutation response.
        self._draft_established = required_skeleton_present
        if tool.mutation and not failed and changed and required_skeleton_present:
            self._exploration_since_mutation = 0
        if self._draft_established and not tool.draft:
            self._exploration_since_mutation += 1

        if admission.kind == "closing_validation":
            if not failed:
                self._validation_repair_state = "terminal"
                return response, True, None
            if _tool_response_is_repairable_static_validation(response):
                self._validation_repair_state = "repair_required"
                return response, False, "repairable_static_validation_failed"
            self._validation_repair_state = "terminal"
            return response, True, "validation_failed_terminal"
        if admission.kind == "repair_mutation":
            if failed or not changed:
                self._validation_repair_state = "terminal"
                failure = "failed" if failed else "did not change the candidate tree"
                return (
                    _tool_stage_budget_response_from_response(
                        response,
                        reason="terminal_required",
                        message=(
                            f"The single reserved repair mutation {failure}. "
                            "The repair allowance is exhausted; return refuse "
                            "now without another tool call."
                        ),
                    ),
                    True,
                    (
                        "repair_mutation_failed"
                        if failed
                        else "repair_mutation_no_delta"
                    ),
                )
            self._validation_repair_state = "revalidation_required"
            return response, False, "repair_mutation_succeeded"
        if admission.kind == "repair_revalidation":
            self._validation_repair_state = "terminal"
            return response, True, None
        if admission.kind != "ordinary":
            raise AuthoringToolBrokerError("authoring stage completion is invalid")
        if (
            self._time_only
            and not failed
            and tool.effective_name != "validate_candidate"
        ):
            wall_fraction = self._wall_fraction()
            notice: str | None = None
            notice_stage = self._time_only_notice_stage
            if wall_fraction >= 0.70 and notice_stage < 3:
                notice = _TIME_ONLY_URGENT_NOTICE
                notice_stage = 3
            elif wall_fraction >= 0.50 and notice_stage < 2:
                notice = _TIME_ONLY_CONVERGE_NOTICE
                notice_stage = 2
            elif (
                wall_fraction >= 0.30
                and notice_stage < 1
                and not self._draft_established
            ):
                notice = _TIME_ONLY_SKELETON_NOTICE
                notice_stage = 1
            if notice is not None:
                noticed_response = _with_authoring_stage_notice(
                    response,
                    notice=notice,
                )
                if noticed_response is not response:
                    self._time_only_notice_stage = notice_stage
                    response = noticed_response
        if (
            not self._time_only
            and not failed
            and not self._closing_soon_notified
            and (
                self._wall_fraction() >= 0.60
                or (self._count_enabled and ticket * 5 > self._limit * 3)
            )
        ):
            noticed_response = _with_authoring_stage_notice(response)
            if noticed_response is not response:
                self._closing_soon_notified = True
                response = noticed_response
        return response, False, None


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


@dataclass(slots=True)
class _AuthoringCapabilityLifetime:
    """Atomically published usage and closure state for one capability."""

    usage_ledger: _AuthoringToolUsageLedger
    closure_gate: _AuthoringClosureGate
    audit_lock: Any
    live_fetch_provenance: LiveFetchProvenance | None


class AuthoringToolBroker:
    """Execute each model tool call inside a fresh host-owned DB scope."""

    def __init__(
        self,
        *,
        session_scope: SessionScope,
        apex_domain_id: int,
        apex_hostname: str,
        package_path: str | Path,
        reference_root: str | Path,
        candidate_knowledge_scope_id: str,
        reference_sha256: str | None = None,
        global_limits: LimitsProvider | None = None,
        candidate_knowledge_baseline: Mapping[str, str] | None = None,
        approved_knowledge_snapshot: ApprovedKnowledgeSnapshot | None = None,
        entry_urls: tuple[str, ...] = (),
        socket_root: str | Path | None = None,
        tool_call_limit: int = DEFAULT_AUTHORING_TOOL_CALL_LIMIT,
        wall_time_limit_seconds: float | None = None,
        stage_clock: Callable[[], float] = time.monotonic,
        usage_binding: str | None = None,
        capability_profile: str = FRESH_AUTHORING_CAPABILITY_PROFILE,
    ) -> None:
        if not callable(session_scope):
            raise TypeError("session_scope must be callable")
        if (
            type(tool_call_limit) is not int
            or tool_call_limit <= 0
            or tool_call_limit > AUTHORING_TOOL_AUDIT_MAX_EVENTS
        ):
            raise ValueError(
                "tool_call_limit must be a positive integer within the "
                "authoring audit event bound"
            )
        if (
            isinstance(apex_domain_id, bool)
            or not isinstance(apex_domain_id, int)
            or not -(1 << 31) <= apex_domain_id <= SIGNED_INT32_MAX
        ):
            raise ValueError(
                "apex_domain_id must be an integer in "
                f"{-(1 << 31)}..{SIGNED_INT32_MAX}"
            )
        hostname = str(apex_hostname).strip()
        if not hostname:
            raise ValueError("apex_hostname is required")
        package = _absolute_existing_directory(package_path, label="package path")
        reference = _absolute_path(reference_root)
        if reference.exists() and (reference.is_symlink() or not reference.is_dir()):
            raise ValueError("reference root must be a plain directory")
        reference_digest = (
            None if reference_sha256 is None else str(reference_sha256).strip()
        )
        if (
            reference_digest is not None
            and re.fullmatch(r"[0-9a-f]{64}", reference_digest) is None
        ):
            raise ValueError("reference SHA-256 must be lowercase SHA-256")
        root = None if socket_root is None else _absolute_path(socket_root)
        if root is not None and root.is_symlink():
            raise ValueError("broker socket root must not be a symlink")
        if wall_time_limit_seconds is not None and (
            isinstance(wall_time_limit_seconds, bool)
            or not isinstance(wall_time_limit_seconds, (int, float))
            or not math.isfinite(float(wall_time_limit_seconds))
            or float(wall_time_limit_seconds) <= 0
        ):
            raise ValueError("wall_time_limit_seconds must be finite and positive")
        if not callable(stage_clock):
            raise TypeError("stage_clock must be callable")
        if usage_binding is not None and (
            not isinstance(usage_binding, str)
            or _USAGE_BINDING_RE.fullmatch(usage_binding) is None
        ):
            raise ValueError("usage_binding must be a bounded safe identifier or None")
        if (
            type(capability_profile) is not str
            or capability_profile not in _CAPABILITY_TOOL_NAMES
        ):
            raise ValueError("unsupported authoring capability profile")
        if type(entry_urls) is not tuple or any(
            type(value) is not str for value in entry_urls
        ):
            raise TypeError("entry_urls must be a tuple of strings")
        # Refuse malformed host-owned seeds before publishing a capability.
        # The state itself is recreated for every serve() lifetime below.
        LiveFetchProvenance.create(
            apex_hostname=hostname,
            entry_urls=entry_urls,
        )
        try:
            time_only = site_ai_generation_time_only_enabled()
        except ValueError as exc:
            raise ValueError("unsupported site-AI generation budget profile") from exc

        self._sessions = session_scope
        self._apex_domain_id = apex_domain_id
        self._apex_hostname = hostname
        self._package_path = package
        self._reference_root = reference
        self._reference_sha256 = reference_digest
        self._candidate_knowledge_scope_id = require_candidate_knowledge_scope_id(
            candidate_knowledge_scope_id
        )
        if global_limits is not None and not callable(global_limits):
            raise TypeError("global_limits must be callable or None")
        self._global_limits = global_limits
        # The caller seals the invocation baseline before this capability is
        # published. Candidate-note tools expose only the invocation delta;
        # fresh DB contexts keep that same baseline without revealing an older
        # proposal from the durable job scope.
        self._candidate_knowledge_baseline = {
            str(path): str(digest)
            for path, digest in (candidate_knowledge_baseline or {}).items()
        }
        if approved_knowledge_snapshot is None:
            ensure_global_knowledge()
            approved_knowledge_snapshot = capture_approved_knowledge_snapshot()
        if not isinstance(approved_knowledge_snapshot, ApprovedKnowledgeSnapshot):
            raise TypeError(
                "approved_knowledge_snapshot must be an ApprovedKnowledgeSnapshot"
            )
        self._approved_knowledge_snapshot = approved_knowledge_snapshot
        self._entry_urls = entry_urls
        self._socket_root = root
        self._tool_call_limit = tool_call_limit
        self._time_only = time_only
        self._stage_limit = (
            tool_call_limit
            if time_only
            else (
                min(tool_call_limit, _AUTHORING_STAGE_MAX_CALLS)
                if capability_profile == FRESH_AUTHORING_CAPABILITY_PROFILE
                else tool_call_limit
            )
        )
        self._wall_time_limit_seconds = (
            None if wall_time_limit_seconds is None else float(wall_time_limit_seconds)
        )
        self._stage_clock = stage_clock
        self._usage_binding = usage_binding
        self._capability_profile = capability_profile
        self._capability_tool_names = _CAPABILITY_TOOL_NAMES[capability_profile]
        self._allowed_direct_tool_names = (
            VALIDATION_REVISION_DIRECT_TOOL_NAMES
            if capability_profile == VALIDATION_REVISION_CAPABILITY_PROFILE
            else None
        )
        self._restricted_live_fetch_lock = Lock()
        self._restricted_live_fetch_used = False
        self._usage_state_lock = Lock()
        self._active_lifetime: _AuthoringCapabilityLifetime | None = None
        self._latest_lifetime: _AuthoringCapabilityLifetime | None = None
        self._artifact_read_ranges: dict[int, list[tuple[int, int]]] = {}
        self._review_events: list[dict[str, object]] = []
        self._catalog_meta = SiteAiMetaTools(
            SimpleNamespace(phase="build"),
            allowed_direct_tool_names=self._allowed_direct_tool_names,
        )

    @contextmanager
    def serve(self) -> Iterator[AuthoringToolCapability]:
        # Response bodies are intentionally scoped to one broker capability.
        # Every MCP call gets a fresh DB/context boundary, but continuation
        # handles must address the same in-memory observations until this
        # capability is closed.
        lifetime = self._begin_lifetime()
        live_response_cache: dict[str, object] = {}
        deferred_cleanup = False
        try:
            stage_budget = _AuthoringStageBudget(
                limit=self._stage_limit,
                draft_established=_candidate_tree_has_required_skeleton(
                    self._package_path
                ),
                time_only=self._time_only,
                wall_time_limit_seconds=self._wall_time_limit_seconds,
                clock=self._stage_clock,
            )
            directory = Path(
                tempfile.mkdtemp(
                    prefix="webarchiver-site-ai-mcp-",
                    dir=None if self._socket_root is None else self._socket_root,
                )
            )
            directory_identity: tuple[int, int] | None = None
            try:
                directory_identity = _plain_directory_identity(directory)
                os.chmod(directory, 0o700)
                socket_path = directory / "broker.sock"
                if len(os.fsencode(socket_path)) >= 104:
                    raise AuthoringToolBrokerError(
                        "authoring broker socket path is too long"
                    )

                listener: socket.socket | None = None
                try:
                    try:
                        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                        listener.bind(os.fspath(socket_path))
                        os.chmod(socket_path, 0o600)
                        _plain_socket_identity(socket_path)
                        listener.listen(1)
                        listener.settimeout(
                            min(0.2, _BROKER_SHUTDOWN_TIMEOUT_SECONDS / 2)
                        )
                    except OSError as exc:
                        raise AuthoringToolBrokerError(
                            "authoring broker listener could not be established"
                        ) from exc

                    stop = Event()
                    failure: list[BaseException] = []
                    token = secrets.token_hex(_TOKEN_BYTES)

                    def run_guarded() -> None:
                        try:
                            self._run(
                                listener,
                                stop,
                                token,
                                failure,
                                live_response_cache,
                                lifetime,
                                stage_budget,
                            )
                        except BaseException as exc:  # pragma: no cover - guard rail
                            failure.append(exc)

                    thread = Thread(
                        target=run_guarded,
                        name="site-ai-authoring-tool-broker",
                        daemon=True,
                    )
                    thread.start()
                    try:
                        yield AuthoringToolCapability(
                            socket_path=socket_path,
                            token=token,
                        )
                    finally:
                        stop.set()
                        listener.close()
                        thread.join(timeout=_BROKER_SHUTDOWN_TIMEOUT_SECONDS)
                        if thread.is_alive():
                            self._defer_lifetime_cleanup(
                                lifetime,
                                thread=thread,
                                live_response_cache=live_response_cache,
                            )
                            deferred_cleanup = True
                            raise AuthoringToolBrokerError(
                                "authoring tool broker did not stop"
                            )
                    if failure:
                        raise AuthoringToolBrokerError(
                            "authoring tool broker failed"
                        ) from failure[0]
                finally:
                    if listener is not None:
                        listener.close()
            finally:
                if directory_identity is None:
                    try:
                        directory.rmdir()
                    except OSError:
                        pass
                else:
                    _remove_private_directory(directory, directory_identity)
        finally:
            if not deferred_cleanup:
                live_response_cache.clear()
                self._seal_lifetime(lifetime)

    def usage_snapshot(self) -> dict[str, object]:
        """Return the live or most recently sealed host-owned usage snapshot."""

        with self._usage_state_lock:
            lifetime = self._latest_lifetime
        if lifetime is None:
            raise AuthoringToolBrokerError("authoring tool usage is unavailable")
        return lifetime.usage_ledger.snapshot()

    def audit_snapshot(self) -> dict[str, object]:
        """Return value-free outcomes for the same host-owned usage lifetime."""

        with self._usage_state_lock:
            lifetime = self._latest_lifetime
        if lifetime is None:
            raise AuthoringToolBrokerError("authoring tool audit is unavailable")
        with lifetime.audit_lock:
            audit = lifetime.usage_ledger.audit_snapshot()
            audit["closure"] = lifetime.closure_gate.snapshot()
            return audit

    def sealed_validated_candidate_digest(self) -> str | None:
        """Return the host-bound terminal validation digest after sealing only."""

        with self._usage_state_lock:
            lifetime = self._latest_lifetime
        if lifetime is None:
            return None
        with lifetime.audit_lock:
            usage = lifetime.usage_ledger.snapshot()
            closure = lifetime.closure_gate.snapshot()
            if (
                usage.get("state") != "sealed"
                or closure.get("lifetime_state") != "sealed"
                or closure.get("state") != "terminal_only"
            ):
                return None
            events = closure.get("events")
            if not isinstance(events, list) or not events:
                return None
            terminal = events[-1]
            if not isinstance(terminal, dict) or terminal.get("transition") not in {
                "first_validation_succeeded",
                "repair_revalidation_succeeded",
            }:
                return None
            digest = terminal.get("candidate_digest")
            return (
                digest
                if type(digest) is str
                and re.fullmatch(r"[0-9a-f]{64}", digest) is not None
                else None
            )

    def _begin_lifetime(self) -> _AuthoringCapabilityLifetime:
        with self._usage_state_lock:
            if self._active_lifetime is not None:
                raise AuthoringToolBrokerError(
                    "authoring tool broker is already serving"
                )
        lifetime = _AuthoringCapabilityLifetime(
            usage_ledger=_AuthoringToolUsageLedger(
                limit=self._tool_call_limit,
                usage_binding=self._usage_binding,
                time_only=self._time_only,
            ),
            closure_gate=_AuthoringClosureGate(
                package_path=self._package_path,
                validation_revision=(
                    self._capability_profile == VALIDATION_REVISION_CAPABILITY_PROFILE
                ),
            ),
            audit_lock=Lock(),
            live_fetch_provenance=LiveFetchProvenance.create(
                apex_hostname=self._apex_hostname,
                entry_urls=self._entry_urls,
            ),
        )
        with self._usage_state_lock:
            if self._active_lifetime is not None:
                raise AuthoringToolBrokerError(
                    "authoring tool broker is already serving"
                )
            self._active_lifetime = lifetime
            self._latest_lifetime = lifetime
        return lifetime

    def _seal_lifetime(self, lifetime: _AuthoringCapabilityLifetime) -> None:
        with lifetime.audit_lock:
            lifetime.closure_gate.snapshot()
            usage = lifetime.usage_ledger.snapshot()
            if usage["in_flight_tool_calls"] != 0:
                raise AuthoringToolBrokerError(
                    "authoring capability cannot seal with calls in flight"
                )
            lifetime.closure_gate.seal()
            lifetime.usage_ledger.seal()
            lifetime.live_fetch_provenance = None
        with self._usage_state_lock:
            if self._active_lifetime is not lifetime:
                raise AuthoringToolBrokerError(
                    "authoring capability lifetime changed unexpectedly"
                )
            self._active_lifetime = None

    def _defer_lifetime_cleanup(
        self,
        lifetime: _AuthoringCapabilityLifetime,
        *,
        thread: Thread,
        live_response_cache: dict[str, object],
    ) -> None:
        def reap() -> None:
            thread.join()
            live_response_cache.clear()
            self._seal_lifetime(lifetime)

        Thread(
            target=reap,
            name="site-ai-authoring-tool-broker-reaper",
            daemon=True,
        ).start()

    def _run(
        self,
        listener: socket.socket,
        stop: Event,
        token: str,
        failure: list[BaseException],
        live_response_cache: dict[str, object],
        lifetime: _AuthoringCapabilityLifetime,
        stage_budget: _AuthoringStageBudget,
    ) -> None:
        while not stop.is_set():
            try:
                connection, _address = listener.accept()
            except TimeoutError:
                continue
            except OSError as exc:
                if stop.is_set():
                    return
                failure.append(exc)
                return
            with connection:
                metered_request = False
                delivery_failure_recorded = False
                close_transport = False
                try:
                    envelope = _receive_json_line(
                        connection,
                        max_bytes=_BROKER_ENVELOPE_BYTES,
                    )
                    request = _authenticated_request(envelope, token=token)
                    if _is_metered_tool_call(request):
                        try:
                            with lifetime.audit_lock:
                                ticket = lifetime.usage_ledger.admit(
                                    tool_name=_authoring_tool_audit_name(request),
                                    operation=_authoring_tool_audit_operation(request),
                                    request_header_names=(
                                        _authoring_tool_audit_request_header_names(
                                            request
                                        )
                                    ),
                                )
                        except _AuthoringToolAuditEventLimitExceeded:
                            response = _tool_audit_transport_closed_response(request)
                            close_transport = True
                        else:
                            metered_request = True
                            response = (
                                _tool_budget_exhausted_response(request)
                                if ticket is None
                                else self._handle_metered_request(
                                    request,
                                    ticket=ticket,
                                    live_response_cache=live_response_cache,
                                    lifetime=lifetime,
                                    stage_budget=stage_budget,
                                )
                            )
                    else:
                        response = self._dispatch(
                            request,
                            live_response_cache=live_response_cache,
                        )
                    try:
                        _send_json_line(connection, {"response": response})
                    except BaseException:
                        if metered_request:
                            with lifetime.audit_lock:
                                lifetime.usage_ledger.record_response_delivery_failure()
                            delivery_failure_recorded = True
                        raise
                except BaseException:
                    # Authentication, framing, and host failures share one
                    # value-free response. The stdio proxy converts it to the
                    # ordinary JSON-RPC internal-error shape.
                    try:
                        _send_json_line(connection, {"error": "broker_unavailable"})
                    except OSError:
                        if metered_request and not delivery_failure_recorded:
                            with lifetime.audit_lock:
                                lifetime.usage_ledger.record_response_delivery_failure()
                finally:
                    if close_transport:
                        stop.set()
                        listener.close()
                if close_transport:
                    return

    def _handle_metered_request(
        self,
        request: object,
        *,
        ticket: int,
        live_response_cache: dict[str, object],
        lifetime: _AuthoringCapabilityLifetime,
        stage_budget: _AuthoringStageBudget,
    ) -> dict[str, object] | None:
        ledger = lifetime.usage_ledger
        closure_gate = lifetime.closure_gate
        ticket_pending = True
        mutation_before: _ClosureTree | None = None
        mutation_after: _ClosureTree | None = None

        def complete_ticket(*, failed: bool, reason_code: str) -> None:
            nonlocal ticket_pending
            if not ticket_pending:
                raise AuthoringToolBrokerError(
                    "authoring tool usage completion is invalid"
                )
            if reason_code not in AUTHORING_TOOL_AUDIT_REASON_CODES or failed is (
                reason_code == "ok"
            ):
                raise AuthoringToolBrokerError(
                    "authoring tool usage outcome is invalid"
                )
            ledger.complete(
                ticket,
                failed=failed,
                reason_code=reason_code,
            )
            ticket_pending = False

        try:
            with lifetime.audit_lock:
                block_reason = closure_gate.block_reason(request)
                if block_reason is not None:
                    response = _tool_stage_budget_response(
                        request,
                        reason="terminal_required",
                        message=(
                            _VALIDATED_TERMINAL_MESSAGE
                            if block_reason == "validated_terminal_required"
                            else None
                        ),
                    )
                    reason_code = _tool_response_audit_reason(
                        response,
                        tool_name=_authoring_tool_audit_name(request),
                    )
                    complete_ticket(failed=True, reason_code=reason_code)
                    return response

                stage_tool = _authoring_stage_tool(request)
                block_reason = stage_budget.block_reason(ticket, stage_tool)
                if block_reason is not None:
                    if block_reason == "terminal_required":
                        closure_gate.abort()
                    response = _tool_stage_budget_response(
                        request,
                        reason=block_reason,
                    )
                    reason_code = _tool_response_audit_reason(
                        response,
                        tool_name=_authoring_tool_audit_name(request),
                    )
                    complete_ticket(failed=True, reason_code=reason_code)
                    return response

                capability_error = self._capability_tool_error(request)
                if capability_error is not None:
                    response = _tool_capability_response(
                        request,
                        error=capability_error[0],
                        tool_name=capability_error[1],
                    )
                    mutation_changed = False if stage_tool.mutation else None
                    required_skeleton_present = _candidate_tree_has_required_skeleton(
                        self._package_path
                    )
                    response, close_closure, stage_transition = (
                        stage_budget.record_result(
                            ticket,
                            stage_tool,
                            response,
                            required_skeleton_present=required_skeleton_present,
                            mutation_changed=mutation_changed,
                        )
                    )
                    if stage_transition is not None:
                        closure_gate.record_stage_transition(
                            ticket,
                            stage_transition,
                        )
                    if close_closure:
                        closure_gate.abort()
                    reason_code = _tool_response_audit_reason(
                        response,
                        tool_name=_authoring_tool_audit_name(request),
                    )
                    complete_ticket(
                        failed=reason_code != "ok",
                        reason_code=reason_code,
                    )
                    return response

                closure_gate.before_dispatch(request)
                if stage_tool.mutation:
                    mutation_before = _capture_closure_tree(self._package_path)

            response = self._dispatch(
                request,
                live_response_cache=live_response_cache,
            )
            mutation_changed: bool | None = None
            if stage_tool.mutation:
                if mutation_before is None:
                    raise AuthoringToolBrokerError(
                        "authoring mutation baseline is unavailable"
                    )
                mutation_after = _capture_closure_tree(self._package_path)
                mutation_changed = mutation_after.digest != mutation_before.digest
            required_skeleton_present = _candidate_tree_has_required_skeleton(
                self._package_path
            )
            with lifetime.audit_lock:
                response = closure_gate.record_result(
                    ticket,
                    request,
                    response,
                )
                response, close_closure, stage_transition = stage_budget.record_result(
                    ticket,
                    stage_tool,
                    response,
                    required_skeleton_present=required_skeleton_present,
                    mutation_changed=mutation_changed,
                )
                if stage_transition is not None:
                    closure_gate.record_stage_transition(
                        ticket,
                        stage_transition,
                        before=mutation_before,
                        after=mutation_after,
                    )
                if close_closure:
                    closure_gate.abort()
                reason_code = _tool_response_audit_reason(
                    response,
                    tool_name=_authoring_tool_audit_name(request),
                )
                complete_ticket(
                    failed=reason_code != "ok",
                    reason_code=reason_code,
                )
            return response
        except BaseException:
            if ticket is not None and ticket_pending:
                with lifetime.audit_lock:
                    try:
                        closure_gate.abort()
                    finally:
                        complete_ticket(
                            failed=True,
                            reason_code="broker_dispatch_error",
                        )
            raise

    def _dispatch(
        self,
        request: object,
        *,
        live_response_cache: dict[str, object],
    ) -> dict[str, Any] | None:
        if not _is_metered_tool_call(request):
            return handle_request(self._catalog_meta, request)
        params = request.get("params")
        tool_name = str(params.get("name") or "") if isinstance(params, Mapping) else ""
        with self._usage_state_lock:
            lifetime = self._active_lifetime
        provenance = (
            None if lifetime is None else lifetime.live_fetch_provenance
        )
        if provenance is None:
            raise AuthoringToolBrokerError(
                "authoring live-fetch provenance is unavailable"
            )
        with self._sessions() as db:
            context = SiteAiToolContext(
                db=db,
                apex_domain_id=self._apex_domain_id,
                apex_hostname=self._apex_hostname,
                execution_scope=current_execution_scope(),
                phase="build",
                storage=build_artifact_storage(),
                archive_service=ArchiveService(),
                package_path=os.fspath(self._package_path),
                reference_root=os.fspath(self._reference_root),
                reference_sha256=self._reference_sha256,
                candidate_knowledge_scope_id=self._candidate_knowledge_scope_id,
                candidate_knowledge_baseline=self._candidate_knowledge_baseline,
                approved_knowledge_snapshot=self._approved_knowledge_snapshot,
                artifact_read_ranges=self._artifact_read_ranges,
                live_response_cache=live_response_cache,
                live_fetch_provenance=provenance,
                review_events=self._review_events,
                global_limits=(
                    self._global_limits()
                    if tool_name == "validate_candidate"
                    and self._global_limits is not None
                    else None
                ),
                candidate_validator=None,
            )
            try:
                return handle_request(
                    SiteAiMetaTools(
                        context,
                        allowed_direct_tool_names=self._allowed_direct_tool_names,
                        tool_call_gate=self._restricted_tool_call_gate,
                    ),
                    request,
                )
            finally:
                context.close()

    def _capability_tool_error(
        self,
        request: object,
    ) -> tuple[str, str] | None:
        """Reject hidden tools after stage charging, before host context setup."""

        params = request.get("params") if isinstance(request, Mapping) else None
        name = params.get("name") if isinstance(params, Mapping) else None
        if type(name) is not str or not name:
            return None
        if name in self._capability_tool_names:
            return None
        return (
            f"tool_not_allowed_in_{self._capability_profile}",
            name[:100],
        )

    def _restricted_tool_call_gate(self, name: str) -> str | None:
        """Permit one live-evidence call in the bounded validation profile."""

        if (
            self._capability_profile != VALIDATION_REVISION_CAPABILITY_PROFILE
            or name != "fetch_live_url"
            or self._time_only
        ):
            return None
        with self._restricted_live_fetch_lock:
            if self._restricted_live_fetch_used:
                return "validation_live_evidence_budget_exhausted"
            self._restricted_live_fetch_used = True
        return None


def forward_request_from_env(request: object) -> dict[str, Any] | None:
    """Forward one decoded MCP request through the injected capability."""

    raw_path = os.environ.get(BROKER_SOCKET_ENV, "").strip()
    token = os.environ.get(BROKER_TOKEN_ENV, "").strip()
    if not raw_path or not token:
        raise AuthoringToolBrokerError("authoring MCP broker capability is unavailable")
    if len(token) != _TOKEN_BYTES * 2:
        raise AuthoringToolBrokerError("authoring MCP broker token is malformed")
    try:
        bytes.fromhex(token)
    except ValueError as exc:
        raise AuthoringToolBrokerError(
            "authoring MCP broker token is malformed"
        ) from exc
    path = _absolute_path(raw_path)
    _plain_socket_identity(path)
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.connect(os.fspath(path))
        _send_json_line(connection, {"token": token, "request": request})
        envelope = _receive_json_line(
            connection,
            max_bytes=_BROKER_ENVELOPE_BYTES,
        )
    except OSError as exc:
        raise AuthoringToolBrokerError("authoring MCP broker request failed") from exc
    finally:
        connection.close()
    if not isinstance(envelope, dict) or set(envelope) != {"response"}:
        raise AuthoringToolBrokerError(
            "authoring MCP broker returned an invalid response"
        )
    response = envelope["response"]
    if response is not None and not isinstance(response, dict):
        raise AuthoringToolBrokerError(
            "authoring MCP broker returned an invalid response"
        )
    return response


def _authenticated_request(envelope: object, *, token: str) -> object:
    if not isinstance(envelope, dict) or set(envelope) != {"token", "request"}:
        raise AuthoringToolBrokerError("invalid authoring broker request")
    supplied = envelope["token"]
    if not isinstance(supplied, str) or not hmac.compare_digest(supplied, token):
        raise AuthoringToolBrokerError("invalid authoring broker capability")
    return envelope["request"]


def _is_metered_tool_call(request: object) -> bool:
    return (
        isinstance(request, dict)
        and request.get("method") == "tools/call"
        and "id" in request
    )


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


def _authoring_stage_tool(request: object) -> _AuthoringStageTool:
    params = request.get("params") if isinstance(request, Mapping) else None
    outer_name = params.get("name") if isinstance(params, Mapping) else None
    name = outer_name if type(outer_name) is str else ""
    if name in {"call_tool", "describe_tool"}:
        arguments = params.get("arguments") if isinstance(params, Mapping) else None
        inner_name = arguments.get("name") if isinstance(arguments, Mapping) else None
        effective = inner_name if type(inner_name) is str else ""
        if effective in _AUTHORING_POST_DISCOVERY_INDIRECT_TOOLS:
            return _AuthoringStageTool(
                effective_name=effective,
                draft=True,
                post_discovery=True,
                finish=False,
                mutation=(
                    name == "call_tool"
                    and effective in _AUTHORING_MUTATION_INDIRECT_TOOLS
                ),
            )
        return _AuthoringStageTool(
            effective_name=name,
            draft=False,
            post_discovery=False,
            finish=False,
            mutation=False,
        )
    return _AuthoringStageTool(
        effective_name=name,
        draft=name in AUTHORING_DRAFT_DIRECT_TOOL_NAMES,
        post_discovery=name in AUTHORING_POST_DISCOVERY_DIRECT_TOOL_NAMES,
        finish=name in AUTHORING_FINISH_DIRECT_TOOL_NAMES,
        mutation=name in AUTHORING_MUTATION_DIRECT_TOOL_NAMES,
    )


def _direct_tool_call_name(request: object) -> str:
    params = request.get("params") if isinstance(request, Mapping) else None
    name = params.get("name") if isinstance(params, Mapping) else None
    return name if type(name) is str else ""


def _capture_closure_tree(package_path: Path) -> _ClosureTree:
    try:
        tree = PackageTree.capture(
            package_path,
            limits=_AUTHORING_CLOSURE_CAPTURE_LIMITS,
        )
    except PackageTreeLimitExceeded as exc:
        raise AuthoringToolBrokerError(_AUTHORING_CLOSURE_LIMIT_ERROR) from exc
    return _ClosureTree(
        digest=tree.digest,
        entries=tuple((entry.path, entry.mode, entry.sha256) for entry in tree.entries),
    )


def _changed_file_paths(
    before: _ClosureTree,
    after: _ClosureTree,
) -> set[str]:
    before_entries = {path: (mode, digest) for path, mode, digest in before.entries}
    after_entries = {path: (mode, digest) for path, mode, digest in after.entries}
    return {
        path
        for path in before_entries.keys() | after_entries.keys()
        if before_entries.get(path) != after_entries.get(path)
    }


def _changed_file_count(before: _ClosureTree, after: _ClosureTree) -> int:
    return len(_changed_file_paths(before, after))


def _closure_delta_event(
    sequence: int,
    *,
    transition: str,
    before: _ClosureTree,
    after: _ClosureTree,
) -> dict[str, object]:
    if transition not in AUTHORING_CLOSURE_AUDIT_TRANSITIONS:
        raise ValueError("unsupported authoring closure transition")
    return {
        "sequence": sequence,
        "transition": transition,
        "before_digest": before.digest,
        "after_digest": after.digest,
        "changed_file_count": _changed_file_count(before, after),
    }


def _tool_response_payload(response: object) -> Mapping[str, object] | None:
    if not isinstance(response, Mapping):
        return None
    result = response.get("result")
    content = result.get("content") if isinstance(result, Mapping) else None
    if not isinstance(content, list) or len(content) != 1:
        return None
    item = content[0]
    text = item.get("text") if isinstance(item, Mapping) else None
    if type(text) is not str:
        return None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, Mapping) else None


def _with_authoring_stage_notice(
    response: object,
    *,
    notice: str = _AUTHORING_STAGE_NOTICE,
) -> object:
    """Add the reserved model-facing close notice without changing result shape."""

    if _tool_response_failed(response) or not isinstance(response, Mapping):
        return response
    result = response.get("result")
    content = result.get("content") if isinstance(result, Mapping) else None
    if not isinstance(content, list) or len(content) != 1:
        return response
    item = content[0]
    payload = _tool_response_payload(response)
    if (
        not isinstance(item, Mapping)
        or payload is None
        or _AUTHORING_STAGE_NOTICE_FIELD in payload
    ):
        return response

    noticed_payload = {
        _AUTHORING_STAGE_NOTICE_FIELD: notice,
        **payload,
    }
    noticed_item = dict(item)
    noticed_item["text"] = json.dumps(
        noticed_payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    noticed_content = list(content)
    noticed_content[0] = noticed_item
    noticed_result = dict(result)
    noticed_result["content"] = noticed_content
    noticed_response = dict(response)
    noticed_response["result"] = noticed_result
    return noticed_response


def _with_authoring_stage_terminal(response: object) -> object:
    """Attach the fixed next action to one host-confirmed validation success."""

    if _tool_response_failed(response) or not isinstance(response, Mapping):
        return response
    result = response.get("result")
    content = result.get("content") if isinstance(result, Mapping) else None
    if not isinstance(content, list) or len(content) != 1:
        return response
    item = content[0]
    payload = _tool_response_payload(response)
    if (
        not isinstance(item, Mapping)
        or payload is None
        or payload.get("status") != "ok"
    ):
        return response

    terminal_payload = {
        **payload,
        _AUTHORING_STAGE_TERMINAL_FIELD: dict(_AUTHORING_STAGE_TERMINAL),
    }
    terminal_item = dict(item)
    terminal_item["text"] = json.dumps(
        terminal_payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    terminal_content = list(content)
    terminal_content[0] = terminal_item
    terminal_result = dict(result)
    terminal_result["content"] = terminal_content
    terminal_response = dict(response)
    terminal_response["result"] = terminal_result
    return terminal_response


def _tool_response_is_repairable_static_validation(response: object) -> bool:
    payload = _tool_response_payload(response)
    if (
        payload is None
        or payload.get("status") != "error"
        or payload.get("error") != "validation_failed"
    ):
        return False
    issues = payload.get("issues")
    return bool(
        isinstance(issues, list)
        and issues
        and all(
            isinstance(issue, Mapping) and issue.get("stage") == "static"
            for issue in issues
        )
    )


def _tool_response_digest(response: object) -> str | None:
    payload = _tool_response_payload(response)
    digest = payload.get("digest") if payload is not None else None
    return (
        digest
        if type(digest) is str and re.fullmatch(r"[0-9a-f]{64}", digest)
        else None
    )


def _tool_stage_budget_response_from_response(
    response: object,
    *,
    reason: str,
    message: str | None = None,
) -> dict[str, object]:
    request_id = response.get("id") if isinstance(response, Mapping) else None
    return _tool_stage_budget_response(
        {"id": request_id},
        reason=reason,
        message=message,
    )


def _tool_budget_exhausted_response(request: object) -> dict[str, object]:
    request_id = request.get("id") if isinstance(request, dict) else None
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "content": [{"type": "text", "text": _BUDGET_EXHAUSTED_PAYLOAD}],
            "isError": True,
        },
    }


def _tool_audit_transport_closed_response(request: object) -> dict[str, object]:
    request_id = request.get("id") if isinstance(request, dict) else None
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {
            "code": -32000,
            "message": _AUTHORING_AUDIT_TRANSPORT_CLOSED,
        },
    }


def _tool_stage_budget_response(
    request: object,
    *,
    reason: str,
    message: str | None = None,
) -> dict[str, object]:
    request_id = request.get("id") if isinstance(request, dict) else None
    if message is not None:
        resolved_message = message
    elif reason == "draft_required":
        resolved_message = (
            "Initial exploration allowance ended; create or repair the required "
            "router/lifecycle skeleton with direct draft tools before more evidence."
        )
    elif reason == "progress_required":
        resolved_message = (
            "Exploration cadence ended; make one successful candidate draft mutation "
            "from current evidence, or validate/refuse. More evidence stays closed "
            "until draft progress."
        )
    elif reason == "validation_required":
        resolved_message = (
            "Edits are closed. Refuse for any known non-static reliability gap; "
            "otherwise call validate_candidate({}) once on the unchanged tree to "
            "close it or use the single static-repair lane."
        )
    elif reason == "repair_required":
        resolved_message = (
            "Static validation failed. Make exactly one candidate mutation from "
            "its feedback now; reads and validation are closed. A changed tree "
            "unlocks one immediate revalidation; failure or no delta ends authoring."
        )
    elif reason == "revalidation_required":
        resolved_message = (
            "The single repair changed the candidate tree; call "
            "validate_candidate({}) exactly once now. No intervening read or "
            "mutation is allowed, and this revalidation ends authoring."
        )
    elif reason == "terminal_required":
        resolved_message = (
            "The authoring tool phase ended; return finish or refuse now without "
            "another tool call."
        )
    elif reason == "finish_required":
        resolved_message = (
            "Live, reference and optional work are closed; use only bounded candidate "
            "I/O and static validation, then finish/refuse."
        )
    elif reason == "broad_discovery_closed":
        resolved_message = (
            "Broad discovery is closed. This is not authoring_stage_notice and "
            "does not limit candidate mutations. Use current evidence, targeted "
            "guide/reference reads and bounded draft or codec work, then validate "
            "or refuse."
        )
    else:
        resolved_message = "The requested authoring stage is closed."
    payload = json.dumps(
        {
            "status": "error",
            "error": _STAGE_BUDGET_ERROR,
            "stage": reason,
            "message": resolved_message,
        },
        separators=(",", ":"),
    )
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "content": [{"type": "text", "text": payload}],
            "isError": True,
        },
    }


def _tool_capability_response(
    request: object,
    *,
    error: str,
    tool_name: str,
) -> dict[str, object]:
    request_id = request.get("id") if isinstance(request, dict) else None
    payload = json.dumps(
        {
            "status": "error",
            "error": error,
            "tool": tool_name,
        },
        separators=(",", ":"),
    )
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "result": {
            "content": [{"type": "text", "text": payload}],
            "isError": True,
        },
    }


def _tool_response_failed(response: object) -> bool:
    if not isinstance(response, Mapping) or "error" in response:
        return True
    result = response.get("result")
    return not isinstance(result, Mapping) or result.get("isError") is True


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


def _receive_json_line(connection: socket.socket, *, max_bytes: int) -> object:
    chunks: list[bytes] = []
    observed = 0
    while True:
        chunk = connection.recv(min(65_536, max_bytes + 1 - observed))
        if not chunk:
            raise AuthoringToolBrokerError("authoring broker request is incomplete")
        newline = chunk.find(b"\n")
        if newline >= 0:
            chunks.append(chunk[:newline])
            observed += newline
            if newline != len(chunk) - 1:
                raise AuthoringToolBrokerError(
                    "authoring broker request has trailing bytes"
                )
            break
        chunks.append(chunk)
        observed += len(chunk)
        if observed > max_bytes:
            raise AuthoringToolBrokerError("authoring broker request is too large")
    try:
        return json.loads(b"".join(chunks), parse_constant=_reject_nonfinite_json)
    except (UnicodeDecodeError, ValueError) as exc:
        raise AuthoringToolBrokerError("authoring broker request is malformed") from exc


def _send_json_line(connection: socket.socket, value: object) -> None:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(payload) > _BROKER_ENVELOPE_BYTES:
        raise AuthoringToolBrokerError("authoring broker response is too large")
    connection.sendall(payload + b"\n")


def _reject_nonfinite_json(value: str) -> None:
    raise ValueError(f"non-finite JSON number is forbidden: {value}")


def _absolute_path(value: str | Path) -> Path:
    path = Path(os.path.abspath(os.fspath(Path(value).expanduser())))
    if not path.is_absolute():  # pragma: no cover - os.path.abspath guarantees it
        raise ValueError("path must be absolute")
    return path


def _absolute_existing_directory(value: str | Path, *, label: str) -> Path:
    path = _absolute_path(value)
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise ValueError(f"{label} is unavailable") from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"{label} must be a plain directory")
    return path


def _candidate_tree_has_required_skeleton(root: Path) -> bool:
    try:
        for name in ("router.py", "lifecycle.py"):
            metadata = (root / name).lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
                return False
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise AuthoringToolBrokerError("candidate draft state is unavailable") from exc
    return True


def _plain_directory_identity(path: Path) -> tuple[int, int]:
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise AuthoringToolBrokerError(
            "authoring broker directory is not a plain directory"
        )
    return metadata.st_dev, metadata.st_ino


def _plain_socket_identity(path: Path) -> tuple[int, int]:
    try:
        metadata = path.lstat()
    except OSError as exc:
        raise AuthoringToolBrokerError(
            "authoring broker socket is unavailable"
        ) from exc
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISSOCK(metadata.st_mode):
        raise AuthoringToolBrokerError("authoring broker endpoint is not a Unix socket")
    return metadata.st_dev, metadata.st_ino


def _remove_private_directory(
    directory: Path,
    expected_identity: tuple[int, int],
) -> None:
    try:
        if _plain_directory_identity(directory) != expected_identity:
            raise AuthoringToolBrokerError(
                "authoring broker directory identity changed"
            )
        entries = tuple(directory.iterdir())
        for entry in entries:
            metadata = entry.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISSOCK(metadata.st_mode):
                raise AuthoringToolBrokerError(
                    "authoring broker directory contains an unknown entry"
                )
            entry.unlink()
        directory.rmdir()
    except FileNotFoundError:
        return
    except AuthoringToolBrokerError:
        raise
    except OSError as exc:
        raise AuthoringToolBrokerError(
            "authoring broker endpoint cleanup failed"
        ) from exc


__all__ = [
    "AUTHORING_TOOL_AUDIT_PROFILE",
    "AUTHORING_TOOL_AUDIT_REASON_CODES",
    "AUTHORING_TOOL_AUDIT_TOOL_NAMES",
    "AUTHORING_TOOL_USAGE_PROFILE",
    "DEFAULT_AUTHORING_TOOL_CALL_LIMIT",
    "FRESH_AUTHORING_CAPABILITY_PROFILE",
    "VALIDATION_REVISION_CAPABILITY_PROFILE",
    "AuthoringToolBroker",
    "AuthoringToolBrokerError",
    "AuthoringToolCapability",
    "BROKER_SOCKET_ENV",
    "BROKER_TOKEN_ENV",
    "forward_request_from_env",
]
