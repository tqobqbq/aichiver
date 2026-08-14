"""Read validation feedback only through its finalized run-report binding.

The real-generation report contains substantially more evidence than a host
needs to diagnose one validation stop.  This boundary validates the admitted
run, cleanup receipt, current visibility-attested candidate, and the host's
revision-control fingerprint before returning the codec's detached canonical
summary.  It never opens a candidate, rollout, session, or history artifact.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from typing import Mapping

from webarchiver.site_ai.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CandidateVisibilityAttestationError,
    require_candidate_visibility_attestation,
)
from webarchiver.site_ai.package_tree import PackageTreeError, normalize_tree_path
from webarchiver.site_ai.safe_report_projection import (
    _LoadedRealGenerationReport,
    _load_real_generation_report,
    _require_loaded_report_unchanged,
    project_real_generation_report,
)
from webarchiver.site_ai.validation_feedback_codec import (
    ValidationFeedbackError,
    dumps_summary,
    loads_summary,
)

REPORT_BOUND_VALIDATION_FEEDBACK_ERROR = (
    "report-bound validation feedback inspection unavailable"
)

_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_URL_COORDINATE_RE = re.compile(
    r"(?i)(?:\b[a-z][a-z0-9+.-]{1,31}://|(?:^|[\s(\[])www\.)"
)
_BARE_NETWORK_COORDINATE_RE = re.compile(
    r"(?i)(?<![\w.-])(?:[a-z0-9-]{1,63}\.){2,}[a-z]{2,24}"
    r"(?::\d{1,5})?(?:[/?#]|\b)"
)
_LOCAL_COORDINATE_RE = re.compile(
    r"(?i)\b(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0)(?::\d{1,5})?\b"
)
_PROXY_COORDINATE_RE = re.compile(
    r"(?i)\b(?:all|https?|socks[45]?)?_?proxy\b\s*(?:=|:)"
)
_NON_DIAGNOSTIC_NARRATIVE_RE = re.compile(
    r"(?i)\b(?:chain[- ]of[- ]thought|reasoning|rollout|session history|"
    r"conversation history|prior[- ]round|previous[- ]round)\b"
)
_CANDIDATE_BASE_KEYS = frozenset(
    {
        "digest",
        "file_count",
        "bytes",
        "files",
        CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    }
)
_QUALITY_SIGNAL_KEYS = frozenset(
    {
        "fetch_time",
        "durable_progress",
        "deduplication",
        "periodic_entrypoint",
        "artifact_handling",
    }
)
_DATABASE_CLEANUP = {
    "profile": "webarchiver-site-ai-database-cleanup-v1",
    "status": "ready",
    "database_absent": True,
    "roles_absent": True,
    "verified_role_count": 4,
}
_PROGRESS_PROFILE = "webarchiver-validation-state-progress-v1"
_ADMISSION_PROFILE = "webarchiver-validation-revision-admission-v1"
_REVISION_CONTROL_KEYS = frozenset(
    {"profile", "fingerprint", "candidate_digest", "decision", "reason"}
)
_PROGRESS_REASONS = frozenset(
    {
        "exact_candidate_validation_state_cycle",
        "ready_without_candidate_delta",
        "same_validation_failure_after_candidate_delta",
    }
)


class ReportBoundValidationFeedbackError(RuntimeError):
    """A report cannot safely expose its validation feedback."""


def inspect_report_validation_feedback(
    report_path: str | Path,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    """Return only one report-bound canonical validation-feedback summary."""

    loaded: _LoadedRealGenerationReport | None = None
    result: dict[str, object] | None = None
    failed = False
    try:
        loaded = _load_real_generation_report(report_path)
        result = _inspect_loaded_report(
            loaded,
            expected_round=expected_round,
            expected_model=expected_model,
            expected_effort=expected_effort,
            expected_timeout_seconds=expected_timeout_seconds,
        )
    except Exception:
        failed = True
    if loaded is not None:
        try:
            _require_loaded_report_unchanged(loaded)
        except Exception:
            failed = True
    if failed or result is None:
        raise ReportBoundValidationFeedbackError(
            REPORT_BOUND_VALIDATION_FEEDBACK_ERROR
        ) from None
    return result


def _inspect_loaded_report(
    loaded: _LoadedRealGenerationReport,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    projection = project_real_generation_report(
        loaded.document,
        expected_round=expected_round,
        expected_model=expected_model,
        expected_effort=expected_effort,
        expected_timeout_seconds=expected_timeout_seconds,
    )
    run = projection.get("run")
    projected_workflow = projection.get("workflow")
    failure = projection.get("failure")
    if (
        type(run) is not dict
        or run.get("status") != "failed"
        or run.get("candidate_outcome") != "failed_with_audited_draft"
        or type(projected_workflow) is not dict
        or projected_workflow.get("status") != "failed"
        or projection.get("database_cleanup") != _DATABASE_CLEANUP
        or type(failure) is not dict
        or failure.get("phase") != "workflow_validation"
        or failure.get("classification")
        not in {"validation_no_progress", "validation_revision_stopped"}
    ):
        raise ValueError("validation feedback report outcome is unavailable")

    workflow = loaded.document.get("workflow")
    if type(workflow) is not dict:
        raise ValueError("validation feedback workflow is unavailable")
    candidate_digest = _require_candidate_binding(workflow.get("candidate"))
    revision_fingerprint = _require_revision_binding(
        workflow.get("revision_control"),
        candidate_digest=candidate_digest,
        classification=str(failure["classification"]),
    )
    raw_feedback = workflow.get("validation_feedback")
    if type(raw_feedback) is not str:
        raise ValueError("validation feedback value is unavailable")
    try:
        summary = loads_summary(raw_feedback)
    except ValidationFeedbackError:
        raise ValueError("validation feedback value is invalid") from None
    if _feedback_fingerprint(summary) != revision_fingerprint:
        raise ValueError("validation feedback fingerprint is unbound")
    _require_coordinate_free_output(summary)
    return summary


def _require_candidate_binding(value: object) -> str:
    if type(value) is not dict:
        raise ValueError("validation feedback candidate is unavailable")
    if set(value) == _CANDIDATE_BASE_KEYS | {"quality_signals"}:
        signals = value.get("quality_signals")
        receipt_kind_valid = bool(
            type(signals) is dict
            and set(signals) == _QUALITY_SIGNAL_KEYS
            and all(type(item) is bool for item in signals.values())
        )
    elif set(value) == _CANDIDATE_BASE_KEYS | {"source"}:
        receipt_kind_valid = (
            value.get("source") == "last_static_and_visibility_audited_draft"
        )
    else:
        receipt_kind_valid = False

    digest = value.get("digest")
    file_count = value.get("file_count")
    total_bytes = value.get("bytes")
    raw_files = value.get("files")
    if (
        not receipt_kind_valid
        or type(digest) is not str
        or _SHA256_RE.fullmatch(digest) is None
        or type(file_count) is not int
        or file_count <= 0
        or type(total_bytes) is not int
        or total_bytes <= 0
        or type(raw_files) is not list
        or len(raw_files) != file_count
        or any(type(path) is not str for path in raw_files)
    ):
        raise ValueError("validation feedback candidate is malformed")
    try:
        files = tuple(normalize_tree_path(path) for path in raw_files)
    except (PackageTreeError, TypeError, ValueError):
        raise ValueError("validation feedback candidate is malformed") from None
    canonical_files = tuple(
        sorted(set(files), key=lambda path: path.encode("utf-8"))
    )
    if files != canonical_files:
        raise ValueError("validation feedback candidate inventory is not canonical")
    try:
        require_candidate_visibility_attestation(
            value.get(CANDIDATE_VISIBILITY_ATTESTATION_KEY),
            candidate_digest=digest,
            file_count=file_count,
            total_bytes=total_bytes,
        )
    except CandidateVisibilityAttestationError:
        raise ValueError(
            "validation feedback candidate visibility is invalid"
        ) from None
    return digest


def _require_revision_binding(
    value: object,
    *,
    candidate_digest: str,
    classification: str,
) -> str:
    if type(value) is not dict or set(value) != _REVISION_CONTROL_KEYS:
        raise ValueError("validation feedback revision binding is unavailable")
    fingerprint = value.get("fingerprint")
    if (
        type(fingerprint) is not str
        or _SHA256_RE.fullmatch(fingerprint) is None
        or value.get("candidate_digest") != candidate_digest
    ):
        raise ValueError("validation feedback revision binding is invalid")
    if classification == "validation_no_progress":
        valid = bool(
            value.get("profile") == _PROGRESS_PROFILE
            and value.get("decision") == "stop_no_progress"
            and value.get("reason") in _PROGRESS_REASONS
        )
    else:
        valid = bool(
            classification == "validation_revision_stopped"
            and value.get("profile") == _ADMISSION_PROFILE
            and value.get("decision") == "stop_without_model"
            and value.get("reason") == "minimum_viable_next_turn_unavailable"
        )
    if not valid:
        raise ValueError("validation feedback revision binding is invalid")
    return fingerprint


def _feedback_fingerprint(summary: Mapping[str, object]) -> str:
    payload = json.dumps(
        {
            "profile": "webarchiver-validation-fingerprint-v1",
            "feedback": dict(summary),
        },
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _require_coordinate_free_output(summary: Mapping[str, object]) -> None:
    # ``loads_summary`` closes the key vocabulary.  These final checks cover
    # its intentionally bounded free-text candidate-error messages so the
    # report inspector cannot become a URL, proxy-coordinate, or local-endpoint
    # renderer even if a hand-edited report still satisfies the codec.
    payload = dumps_summary(summary)
    if any(
        detector.search(payload) is not None
        for detector in (
            _URL_COORDINATE_RE,
            _LOCAL_COORDINATE_RE,
            _PROXY_COORDINATE_RE,
            _NON_DIAGNOSTIC_NARRATIVE_RE,
        )
    ):
        raise ValueError("validation feedback contains forbidden narrative")
    # Bare domains are ambiguous with candidate file paths such as
    # ``lifecycle.py``.  Apply that stricter detector only to the codec's one
    # bounded free-text field.
    for message in _candidate_error_messages(summary):
        if _BARE_NETWORK_COORDINATE_RE.search(message) is not None:
            raise ValueError(
                "validation feedback contains a forbidden coordinate"
            )


def _candidate_error_messages(
    summary: Mapping[str, object],
) -> tuple[str, ...]:
    messages: list[str] = []
    pending: list[Mapping[str, object]] = [summary]
    while pending:
        current = pending.pop()
        previous = current.get("previous_failure")
        if type(previous) is dict:
            pending.append(previous)
        diagnostics = current.get("diagnostics")
        if type(diagnostics) is not list:
            continue
        for diagnostic in diagnostics:
            if type(diagnostic) is not dict:
                continue
            candidate_errors = diagnostic.get("candidate_error")
            if type(candidate_errors) is not list:
                continue
            for candidate_error in candidate_errors:
                if type(candidate_error) is not dict:
                    continue
                message = candidate_error.get("message")
                if type(message) is str:
                    messages.append(message)
    return tuple(messages)


__all__ = [
    "REPORT_BOUND_VALIDATION_FEEDBACK_ERROR",
    "ReportBoundValidationFeedbackError",
    "inspect_report_validation_feedback",
]
