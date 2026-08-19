"""Candidate closure gate and immutable tree transition evidence."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import re
from threading import Lock

from aichiver.site_ai.authoring.tools.broker.budget import (
    _tool_response_digest,
    _tool_response_failed,
    _tool_stage_budget_response_from_response,
    _with_authoring_stage_terminal,
)
from aichiver.site_ai.authoring.tools.broker.models import (
    AuthoringToolBrokerError,
    _ClosureTree,
)
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AUTHORING_CLOSURE_AUDIT_TRANSITIONS,
)
from aichiver.site_ai.package.tree import (
    PackageTree,
    PackageTreeLimitExceeded,
    SITE_AI_CANDIDATE_TREE_LIMITS,
)


_AUTHORING_CLOSURE_LIMIT_ERROR = "authoring closure candidate exceeds host limits"
_AUTHORING_CLOSURE_CAPTURE_LIMITS = SITE_AI_CANDIDATE_TREE_LIMITS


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
