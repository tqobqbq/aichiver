"""Authoring stage admission, response shaping, and charged budget policy."""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
from pathlib import Path
import re
import stat
import time

from aichiver.site_ai.authoring.tools.broker.models import (
    AuthoringToolBrokerError,
    _AuthoringStageAdmission,
    _AuthoringStageTool,
)
from aichiver.site_ai.authoring.tools.catalog import AUTHORING_STAGE_NOTICE_POLICY
from aichiver.site_ai.authoring.tools.contracts import (
    AUTHORING_DRAFT_DIRECT_TOOL_NAMES,
    AUTHORING_FINISH_DIRECT_TOOL_NAMES,
    AUTHORING_MUTATION_DIRECT_TOOL_NAMES,
    AUTHORING_POST_DISCOVERY_DIRECT_TOOL_NAMES,
)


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
