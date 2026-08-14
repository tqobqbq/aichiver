"""Canonical, value-safe validation feedback shared across the model boundary."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re

STATUS = "failed"
INVOCATION_KIND = "InvocationFailed"
VALIDATION_KIND = "ValidationFailure"
NO_OP_KIND = "NoOpValidationRevision"
INVOCATION_MESSAGE = "candidate execution failed"
VALIDATION_MESSAGE = "candidate validation failed"
NO_OP_MESSAGE = (
    "validation revision produced no candidate digest delta; "
    "change the implicated draft bytes, then validate immediately"
)
MAX_BYTES = 4000
MAX_DIAGNOSTICS = 8
VALIDATION_CODES = frozenset(
    {
        "LifecycleContractError",
        "LifecycleLoadError",
        "MissingCandidateModule",
        "ValidationFailure",
        "ValidationPlanEvidenceMissing",
        "ValidationTargetEvidenceMissing",
    }
)

# The helper observation is derived only from the host broker's own record of
# the calls it served.  Every field below is host-computed and drawn from a
# closed vocabulary, so no candidate-controlled text, response body, URL or
# route coordinate can reach the model through it.
HELPER_METHODS = frozenset(
    {
        "archive_capture",
        "browser.fetch",
        "ensure_crawl_plan",
        "http.get",
        "http.post",
        "store_artifact",
        "submit_url",
    }
)
HELPER_TARGET_ORIGINS = frozenset({"cross_origin", "invalid", "target_origin"})
HELPER_TARGET_PATHS = frozenset(
    {"api", "detail", "listing", "media", "other", "root"}
)
HELPER_OUTCOMES = frozenset(
    {
        "blocked_url",
        "browser_failed",
        "deadline_exceeded",
        "helper_closed",
        "helper_failed",
        "http_failed",
        "invalid_arguments",
        "network_error",
        "ok",
        "plan_budget_exhausted",
        "redirect_loop",
        "response_too_large",
        "rpc_limit",
        "timeout",
        "unknown_method",
    }
)

# The candidate error chain and code frames are this run's own symptom: the
# exception entries come from the sandboxed invocation (which can observe no
# host secret or prior-round material) and are host-bounded, and the frames
# are host-validated against the frozen candidate tree.  The feedback builder
# additionally scrubs infrastructure coordinates from messages before they
# enter this canonical shape.
MAX_CANDIDATE_ERRORS = 3
MAX_CANDIDATE_ERROR_MESSAGE_CHARS = 600
MAX_FAILURE_FRAMES = 3
FAILURE_FRAME_ROLES = frozenset({"upstream", "caller", "symptom"})
FAILURE_FRAME_ROLE_SEQUENCES = frozenset(
    {
        ("symptom",),
        ("caller", "symptom"),
        ("upstream", "caller", "symptom"),
    }
)
_CANDIDATE_ERROR_TYPE_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_FRAME_PATH_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}\Z")
_FRAME_FUNCTION_RE = re.compile(r"[A-Za-z0-9_<>]{1,120}\Z")


class ValidationFeedbackError(ValueError):
    """A validation-feedback value is not canonical."""


def invocation_diagnostic(
    *,
    stage: str | None = None,
    helper: Mapping[str, object] | None = None,
    candidate_error: Sequence[Mapping[str, object]] | None = None,
    frames: Sequence[Mapping[str, object]] | None = None,
) -> dict[str, object]:
    item: dict[str, object] = {
        "kind": INVOCATION_KIND,
        "message": INVOCATION_MESSAGE,
    }
    if stage in {"prepare", "trial", "run"}:
        item["stage"] = stage
    if helper is not None:
        item["helper"] = dict(helper)
    if candidate_error:
        item["candidate_error"] = [dict(entry) for entry in candidate_error]
    if frames:
        item["frames"] = [dict(frame) for frame in frames]
    return _validate_diagnostic(item)


def helper_observation(
    *,
    method: str,
    outcome: str,
    target_class: str | None = None,
    http_status: int | None = None,
) -> dict[str, object]:
    """Build the host's own last-call observation from closed vocabularies."""

    item: dict[str, object] = {"method": method, "outcome": outcome}
    if target_class is not None:
        item["target_class"] = target_class
    if http_status is not None:
        item["http_status"] = http_status
    return _validate_helper_observation(item)


def _validate_helper_observation(value: object) -> dict[str, object]:
    if type(value) is not dict:
        raise ValidationFeedbackError("helper observation is invalid")
    if not {"method", "outcome"} <= set(value) <= {
        "method",
        "outcome",
        "target_class",
        "http_status",
    }:
        raise ValidationFeedbackError("helper observation keys are invalid")
    method = value["method"]
    if type(method) is not str or method not in HELPER_METHODS:
        raise ValidationFeedbackError("helper observation method is invalid")
    outcome = value["outcome"]
    if type(outcome) is not str or outcome not in HELPER_OUTCOMES:
        raise ValidationFeedbackError("helper observation outcome is invalid")
    result: dict[str, object] = {"method": method, "outcome": outcome}
    if "target_class" in value:
        target_class = value["target_class"]
        if type(target_class) is not str:
            raise ValidationFeedbackError("helper observation target is invalid")
        origin, _, path = target_class.partition(":")
        if origin not in HELPER_TARGET_ORIGINS or path not in HELPER_TARGET_PATHS:
            raise ValidationFeedbackError("helper observation target is invalid")
        result["target_class"] = target_class
    if "http_status" in value:
        status = value["http_status"]
        if type(status) is not int or isinstance(status, bool) or not 100 <= status <= 599:
            raise ValidationFeedbackError("helper observation status is invalid")
        result["http_status"] = status
    return result


def validation_diagnostic() -> dict[str, object]:
    return {"kind": VALIDATION_KIND, "message": VALIDATION_MESSAGE}


def validation_diagnostic_code(code: str) -> dict[str, object]:
    if type(code) is not str or code not in VALIDATION_CODES:
        raise ValidationFeedbackError("validation failure code is invalid")
    return {
        "kind": VALIDATION_KIND,
        "message": VALIDATION_MESSAGE,
        "code": code,
    }


def validation_diagnostic_contract(code: str, issue: str) -> dict[str, object]:
    if type(issue) is not str or issue not in {
        "missing_prepare",
        "missing_trial",
        "invalid_contract",
    }:
        raise ValidationFeedbackError("validation contract issue is invalid")
    item = validation_diagnostic_code(code)
    item["issue"] = issue
    return item


def base_summary(diagnostics: Sequence[Mapping[str, object]]) -> dict[str, object]:
    if not 1 <= len(diagnostics) <= MAX_DIAGNOSTICS:
        raise ValidationFeedbackError("validation diagnostics are invalid")
    checked = [_validate_diagnostic(dict(item)) for item in diagnostics]
    message = checked[0]["message"] if len(checked) == 1 else VALIDATION_MESSAGE
    return {
        "status": STATUS,
        "error_kinds": [item["kind"] for item in checked],
        "message": message,
        "diagnostics": checked,
    }


def fallback_summary() -> dict[str, object]:
    return base_summary([validation_diagnostic()])


def no_op_summary(previous: Mapping[str, object]) -> dict[str, object]:
    checked = validate_summary(dict(previous), allow_no_op=False)
    return {
        "status": STATUS,
        "error_kinds": [NO_OP_KIND],
        "message": NO_OP_MESSAGE,
        "diagnostics": [{"kind": NO_OP_KIND, "message": NO_OP_MESSAGE}],
        "previous_failure": checked,
    }


def dumps_summary(
    summary: Mapping[str, object],
    *,
    limit: int = MAX_BYTES,
) -> str:
    if type(limit) is not int or isinstance(limit, bool) or limit <= 0:
        raise ValueError("validation feedback limit must be a positive integer")
    canonical = validate_summary(dict(summary), allow_no_op=True)
    candidates = _compaction_candidates(canonical)
    for candidate in candidates:
        payload = json.dumps(
            candidate,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
        if len(payload.encode("utf-8")) <= limit:
            return payload
    raise ValueError("validation feedback limit is too small")


def loads_summary(value: str, *, limit: int = MAX_BYTES) -> dict[str, object]:
    if type(limit) is not int or isinstance(limit, bool) or limit <= 0:
        raise ValueError("validation feedback limit must be a positive integer")
    if type(value) is not str or not value:
        raise ValidationFeedbackError("validation feedback is invalid")
    try:
        encoded_size = len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise ValidationFeedbackError("validation feedback is invalid") from exc
    if encoded_size > limit:
        raise ValidationFeedbackError("validation feedback is invalid")

    def reject_constant(_value: str) -> object:
        raise ValidationFeedbackError("validation feedback is non-finite")

    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in pairs:
            if key in result:
                raise ValidationFeedbackError("validation feedback has duplicate keys")
            result[key] = item
        return result

    try:
        decoded = json.loads(
            value,
            parse_constant=reject_constant,
            object_pairs_hook=unique_object,
        )
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValidationFeedbackError("validation feedback is invalid") from exc
    if type(decoded) is not dict:
        raise ValidationFeedbackError("validation feedback is invalid")
    return validate_summary(decoded, allow_no_op=True)


def validate_summary(
    value: dict[str, object],
    *,
    allow_no_op: bool,
) -> dict[str, object]:
    base_keys = {"status", "error_kinds", "message", "diagnostics"}
    if set(value) not in (base_keys, base_keys | {"previous_failure"}):
        raise ValidationFeedbackError("validation summary keys are invalid")
    if value.get("status") != STATUS:
        raise ValidationFeedbackError("validation summary status is invalid")
    raw_diagnostics = value.get("diagnostics")
    if (
        type(raw_diagnostics) is not list
        or not 1 <= len(raw_diagnostics) <= MAX_DIAGNOSTICS
    ):
        raise ValidationFeedbackError("validation diagnostics are invalid")
    diagnostics = [_validate_diagnostic(item) for item in raw_diagnostics]
    expected_kinds = [item["kind"] for item in diagnostics]
    if (
        type(value.get("error_kinds")) is not list
        or value["error_kinds"] != expected_kinds
    ):
        raise ValidationFeedbackError("validation summary kinds are invalid")
    is_no_op = expected_kinds == [NO_OP_KIND]
    if any(kind == NO_OP_KIND for kind in expected_kinds) and not is_no_op:
        raise ValidationFeedbackError("no-op diagnostic is misplaced")
    expected_message = (
        NO_OP_MESSAGE
        if is_no_op
        else diagnostics[0]["message"] if len(diagnostics) == 1 else VALIDATION_MESSAGE
    )
    if value.get("message") != expected_message:
        raise ValidationFeedbackError("validation summary message is invalid")
    result: dict[str, object] = {
        "status": STATUS,
        "error_kinds": expected_kinds,
        "message": expected_message,
        "diagnostics": diagnostics,
    }
    has_previous = "previous_failure" in value
    if is_no_op:
        if (
            not allow_no_op
            or not has_previous
            or type(value["previous_failure"]) is not dict
        ):
            raise ValidationFeedbackError("validation previous failure is invalid")
        result["previous_failure"] = validate_summary(
            value["previous_failure"],  # type: ignore[arg-type]
            allow_no_op=False,
        )
    elif has_previous:
        raise ValidationFeedbackError("validation previous failure is misplaced")
    return result


def _validate_diagnostic(value: object) -> dict[str, object]:
    if type(value) is not dict:
        raise ValidationFeedbackError("validation diagnostic is invalid")
    kind = value.get("kind")
    message = value.get("message")
    if kind == VALIDATION_KIND:
        if (
            set(value)
            not in (
                {"kind", "message"},
                {"kind", "message", "code"},
                {"kind", "message", "code", "issue"},
            )
            or message != VALIDATION_MESSAGE
        ):
            raise ValidationFeedbackError("validation fallback diagnostic is invalid")
        result: dict[str, object] = {
            "kind": VALIDATION_KIND,
            "message": VALIDATION_MESSAGE,
        }
        if "code" in value:
            code = value["code"]
            if type(code) is not str or code not in VALIDATION_CODES:
                raise ValidationFeedbackError("validation failure code is invalid")
            result["code"] = code
        if "issue" in value:
            issue = value["issue"]
            if type(issue) is not str or issue not in {
                "missing_prepare",
                "missing_trial",
                "invalid_contract",
            }:
                raise ValidationFeedbackError("validation contract issue is invalid")
            if result.get("code") not in {
                "LifecycleContractError",
                "LifecycleLoadError",
                "MissingCandidateModule",
            }:
                raise ValidationFeedbackError("validation contract issue is misplaced")
            result["issue"] = issue
        return result
    if kind == NO_OP_KIND:
        if set(value) != {"kind", "message"} or message != NO_OP_MESSAGE:
            raise ValidationFeedbackError("validation no-op diagnostic is invalid")
        return {"kind": NO_OP_KIND, "message": NO_OP_MESSAGE}
    if kind != INVOCATION_KIND:
        raise ValidationFeedbackError("validation diagnostic kind is invalid")
    if not {"kind", "message"} <= set(value) <= {
        "kind",
        "message",
        "stage",
        "helper",
        "candidate_error",
        "frames",
    }:
        raise ValidationFeedbackError("validation diagnostic keys are invalid")
    if message != INVOCATION_MESSAGE:
        raise ValidationFeedbackError("validation invocation message is invalid")
    result: dict[str, object] = {
        "kind": INVOCATION_KIND,
        "message": INVOCATION_MESSAGE,
    }
    if "stage" in value:
        stage = value["stage"]
        if type(stage) is not str or stage not in {"prepare", "trial", "run"}:
            raise ValidationFeedbackError("validation stage is invalid")
        result["stage"] = stage
    if "helper" in value:
        result["helper"] = _validate_helper_observation(value["helper"])
    if "candidate_error" in value:
        result["candidate_error"] = _validate_candidate_error_entries(
            value["candidate_error"]
        )
    if "frames" in value:
        result["frames"] = _validate_failure_frame_entries(value["frames"])
    return result


def _validate_candidate_error_entries(value: object) -> list[dict[str, object]]:
    if type(value) is not list or not 1 <= len(value) <= MAX_CANDIDATE_ERRORS:
        raise ValidationFeedbackError("candidate error chain is invalid")
    entries: list[dict[str, object]] = []
    for raw in value:
        if type(raw) is not dict or not {"type"} <= set(raw) <= {
            "type",
            "message",
        }:
            raise ValidationFeedbackError("candidate error entry is invalid")
        name = raw["type"]
        if type(name) is not str or _CANDIDATE_ERROR_TYPE_RE.fullmatch(name) is None:
            raise ValidationFeedbackError("candidate error type is invalid")
        entry: dict[str, object] = {"type": name}
        if "message" in raw:
            text = raw["message"]
            if (
                type(text) is not str
                or not text
                or len(text) > MAX_CANDIDATE_ERROR_MESSAGE_CHARS
                or any(not character.isprintable() for character in text)
            ):
                raise ValidationFeedbackError("candidate error message is invalid")
            entry["message"] = text
        entries.append(entry)
    return entries


def _validate_failure_frame_entries(value: object) -> list[dict[str, object]]:
    if type(value) is not list or not 1 <= len(value) <= MAX_FAILURE_FRAMES:
        raise ValidationFeedbackError("candidate failure frames are invalid")
    frames: list[dict[str, object]] = []
    for raw in value:
        if type(raw) is not dict or set(raw) != {"role", "path", "line", "function"}:
            raise ValidationFeedbackError("candidate failure frame is invalid")
        role = raw["role"]
        path = raw["path"]
        line = raw["line"]
        function = raw["function"]
        if (
            type(role) is not str
            or role not in FAILURE_FRAME_ROLES
            or type(path) is not str
            or _FRAME_PATH_RE.fullmatch(path) is None
            or ".." in path
            or type(line) is not int
            or isinstance(line, bool)
            or not 1 <= line <= 2_147_483_647
            or type(function) is not str
            or _FRAME_FUNCTION_RE.fullmatch(function) is None
        ):
            raise ValidationFeedbackError("candidate failure frame is invalid")
        frames.append(
            {"role": role, "path": path, "line": line, "function": function}
        )
    roles = tuple(frame["role"] for frame in frames)
    if roles not in FAILURE_FRAME_ROLE_SEQUENCES:
        raise ValidationFeedbackError("candidate failure frame order is invalid")
    identities = {
        (frame["path"], frame["line"], frame["function"]) for frame in frames
    }
    if len(identities) != len(frames):
        raise ValidationFeedbackError("candidate failure frames contain a duplicate")
    return frames


def _compaction_candidates(summary: dict[str, object]) -> list[dict[str, object]]:
    candidates = [summary]
    if "previous_failure" in summary:
        previous = summary["previous_failure"]
        assert type(previous) is dict
        for compacted in _base_compactions(previous):
            candidates.append(no_op_summary(compacted))
        candidates.append(no_op_summary(fallback_summary()))
    else:
        candidates.extend(_base_compactions(summary))
        candidates.append(fallback_summary())
    unique: list[dict[str, object]] = []
    seen: set[str] = set()
    for candidate in candidates:
        identity = json.dumps(candidate, sort_keys=True, separators=(",", ":"))
        if identity not in seen:
            seen.add(identity)
            unique.append(candidate)
    return unique


def _base_compactions(summary: dict[str, object]) -> list[dict[str, object]]:
    diagnostics = [dict(item) for item in summary["diagnostics"]]  # type: ignore[union-attr]
    result: list[dict[str, object]] = []
    current = diagnostics
    # Shed optional detail before dropping whole diagnostics: the host helper
    # observation first, then code frames, and the candidate's own error chain
    # last because it carries the most repair signal.
    for optional in ("helper", "frames", "candidate_error"):
        stripped = [
            {key: item[key] for key in item if key != optional} for item in current
        ]
        if stripped != current:
            result.append(base_summary(stripped))
            current = stripped
    while len(current) > 1:
        current = current[:-1]
        result.append(base_summary(current))
    return result


__all__ = [
    "FAILURE_FRAME_ROLES",
    "FAILURE_FRAME_ROLE_SEQUENCES",
    "HELPER_METHODS",
    "HELPER_OUTCOMES",
    "HELPER_TARGET_ORIGINS",
    "HELPER_TARGET_PATHS",
    "INVOCATION_KIND",
    "INVOCATION_MESSAGE",
    "MAX_BYTES",
    "MAX_CANDIDATE_ERRORS",
    "MAX_CANDIDATE_ERROR_MESSAGE_CHARS",
    "MAX_FAILURE_FRAMES",
    "NO_OP_KIND",
    "NO_OP_MESSAGE",
    "VALIDATION_KIND",
    "VALIDATION_MESSAGE",
    "VALIDATION_CODES",
    "ValidationFeedbackError",
    "base_summary",
    "dumps_summary",
    "fallback_summary",
    "helper_observation",
    "invocation_diagnostic",
    "loads_summary",
    "no_op_summary",
    "validate_summary",
    "validation_diagnostic",
    "validation_diagnostic_code",
    "validation_diagnostic_contract",
]
