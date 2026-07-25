from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Final


# Values over a limit are omitted, not truncated.  A truncated identifier or
# enum-like value can describe the wrong object/state; losing optional evidence
# is safer than changing its meaning.
MAX_CAPTURE_RESULT_STRING_CHARS: Final = 512
MAX_CAPTURE_RESULT_LIST_ITEMS: Final = 16
MAX_CAPTURE_RESULT_MAPPING_ITEMS: Final = 32
MAX_CAPTURE_RESULT_INTEGER: Final = (2**63) - 1
MAX_WORKER_LOG_ITEMS: Final = 16

PAGE_QUALITY_PROFILE: Final = "readable-page-quality-v1"

CAPTURE_RESULT_FIELDS: Final = frozenset(
    {
        "capture_kind",
        "capture_id",
        "artifact_id",
        "response_artifact_id",
        "request_body_id",
        "request_artifact_id",
        "request_content_type_code",
        "url_id",
        "status",
        "status_code",
        "http_status",
        "content_type",
        "is_html_capture",
        "capture_action",
        "reason",
        "reused",
        "discovered_count",
        "page_topic_score",
        "page_quality",
        "relevant_child_count",
        "escalation",
        "site_ai",
        "saved_information_summary",
    }
)
AUTO_GENERATION_RESULT_FIELDS: Final = frozenset(
    {
        "status",
        "apex_domain_id",
        "route_script_id",
        "script_id",
        "site_package_id",
        "trial_run_id",
        "error_kind",
        "reason",
        "next_action",
        "signal",
    }
)
WORKER_LOG_FIELDS: Final = frozenset(
    {
        "stage",
        "event",
        "worker",
        "reason",
        "error_kind",
        "ok",
        "enforced",
        "cancel_requested",
        "kill_requested",
        "stderr_present",
        "timeout_seconds",
        "memory_limit_mb",
        "memory_limit_bytes",
        "returncode",
    }
)

_CAPTURE_ID_FIELDS: Final = (
    "artifact_id",
    "response_artifact_id",
    "request_body_id",
    "request_artifact_id",
    "request_content_type_code",
    "url_id",
)
_CAPTURE_ACTIONS: Final = frozenset({"fetch", "revalidate", "reuse", "defer", "skip"})
_CAPTURE_KINDS: Final = frozenset({"get", "post"})
_ESCALATION_OUTCOMES: Final = frozenset({"success", "challenge", "blocked"})
_SITE_AI_STAGES: Final = frozenset({"staging", "production"})
_AUTO_GENERATION_STATUSES: Final = frozenset(
    {"staging", "refused", "failed", "skipped", "not_eligible"}
)
_AUTO_GENERATION_POSITIVE_ID_FIELDS: Final = (
    "apex_domain_id",
    "script_id",
    "site_package_id",
    "trial_run_id",
)
_AUTO_GENERATION_SIGNAL_COUNT_FIELDS: Final = (
    "success_count",
    "failure_count",
    "generation_score",
    "site_ai_generation_attempt_count",
    "next_generation_score",
)
_WORKER_LOG_TEXT_FIELDS: Final = (
    "stage",
    "event",
    "worker",
    "reason",
    "error_kind",
)
_WORKER_LOG_BOOL_FIELDS: Final = (
    "ok",
    "enforced",
    "cancel_requested",
    "kill_requested",
    "stderr_present",
)
_UNSET: Final = object()


def project_capture_result(
    result: Mapping[str, object] | None,
    *,
    trusted_capture_kind: object = _UNSET,
    trusted_capture_id: object = _UNSET,
    trusted_saved_record_count: object = _UNSET,
) -> dict[str, object]:
    """Return the small, JSON-safe capture evidence allowed on mainline APIs.

    The function deliberately is not a generic JSON sanitizer.  Every emitted
    field has a schema below; unknown fields and large content such as HTML,
    bytes, DOMs, records, and discovered URL lists are never copied.

    Capture identity is emitted only when a platform persistence boundary
    passes both ``trusted_capture_kind`` and ``trusted_capture_id``.  Omitting
    the pair, or explicitly passing ``None`` for both, drops any identity
    authored by a script.  Supplying only half of the trusted pair is rejected
    so the other half can never fall back to script data accidentally.
    Saved-record claims are also platform-only. Omitting
    ``trusted_saved_record_count`` (or passing ``None``) drops authored
    ``saved_record_count`` and ``saved_tables`` declarations; a non-negative
    trusted count is the only saved-record fact this projector emits. Raw
    record-shaped return values are never interpreted as persistence proof.
    """

    source: Mapping[str, object] = result if isinstance(result, Mapping) else {}
    projected: dict[str, object] = {}

    identity = _capture_identity(
        source,
        trusted_capture_kind=trusted_capture_kind,
        trusted_capture_id=trusted_capture_id,
    )
    projected.update(identity)

    for field in _CAPTURE_ID_FIELDS:
        value = _positive_int(source.get(field))
        if value is not None:
            projected[field] = value

    status = _bounded_text(source.get("status"))
    if status is not None:
        projected["status"] = status

    for field in ("status_code", "http_status"):
        value = _http_status(source.get(field))
        if value is not None:
            projected[field] = value

    content_type = _bounded_text(source.get("content_type"))
    if content_type is not None:
        projected["content_type"] = content_type

    is_html_capture = source.get("is_html_capture")
    if isinstance(is_html_capture, bool):
        projected["is_html_capture"] = is_html_capture

    capture_action = _normalized_member(source.get("capture_action"), _CAPTURE_ACTIONS)
    if capture_action is not None:
        projected["capture_action"] = capture_action

    reason = _bounded_text(source.get("reason"))
    if reason is not None:
        projected["reason"] = reason

    reused = source.get("reused")
    if isinstance(reused, bool):
        projected["reused"] = reused

    discovered_count = _nonnegative_int(source.get("discovered_count"))
    if discovered_count is None:
        discovered_count = _first_sequence_count(
            source,
            ("discovered_preview", "discovered_urls", "route_discovered_urls"),
        )
    if discovered_count is not None:
        projected["discovered_count"] = discovered_count

    page_topic_score = _integer_in_range(source.get("page_topic_score"), minimum=0, maximum=100)
    if page_topic_score is not None:
        projected["page_topic_score"] = page_topic_score

    page_quality = _project_page_quality(source.get("page_quality"))
    if page_quality is not None:
        projected["page_quality"] = page_quality

    relevant_child_count = _nonnegative_int(source.get("relevant_child_count"))
    if relevant_child_count is not None:
        projected["relevant_child_count"] = relevant_child_count

    escalation = _project_escalation(source.get("escalation"))
    if escalation is not None:
        projected["escalation"] = escalation

    site_ai = _project_site_ai(source.get("site_ai"))
    if site_ai is not None:
        projected["site_ai"] = site_ai

    saved_summary = _project_saved_information_summary(
        source,
        projected_discovered_count=discovered_count,
        projected_status=status,
        trusted_saved_record_count=trusted_saved_record_count,
    )
    if saved_summary is not None:
        projected["saved_information_summary"] = saved_summary

    if not set(projected).issubset(CAPTURE_RESULT_FIELDS):  # pragma: no cover - invariant
        raise AssertionError("capture result projector emitted a non-allowlisted field")
    return _bounded_mapping(projected)


def project_auto_generation_result(
    result: Mapping[str, object] | None,
) -> dict[str, object]:
    """Project automatic Site-AI generation onto its small Archive contract.

    Agent transcripts, validation payloads, generated source folders, and
    unknown nested content are intentionally never traversed or copied.
    """

    source: Mapping[str, object] = result if isinstance(result, Mapping) else {}
    status = _normalized_member(source.get("status"), _AUTO_GENERATION_STATUSES)
    if status is None:
        return {}

    projected: dict[str, object] = {"status": status}
    for field in _AUTO_GENERATION_POSITIVE_ID_FIELDS:
        value = _positive_int(source.get(field))
        if value is not None:
            projected[field] = value

    route_script_id = _nonnegative_int(source.get("route_script_id"))
    if route_script_id is not None:
        projected["route_script_id"] = route_script_id

    for field in ("error_kind", "reason", "next_action"):
        value = _bounded_text(source.get(field))
        if value is not None:
            projected[field] = value

    signal = _project_auto_generation_signal(source.get("signal"))
    if signal is not None:
        projected["signal"] = signal
    if not set(projected).issubset(AUTO_GENERATION_RESULT_FIELDS):  # pragma: no cover - invariant
        raise AssertionError("auto-generation projector emitted a non-allowlisted field")
    return _bounded_mapping(projected)


def project_worker_logs(logs: object) -> list[dict[str, object]]:
    """Return a fixed-field, fixed-count view of worker lifecycle logs."""

    if not isinstance(logs, list):
        return []
    projected_logs: list[dict[str, object]] = []
    for index in range(min(len(logs), MAX_WORKER_LOG_ITEMS)):
        entry = logs[index]
        if not isinstance(entry, Mapping):
            continue
        projected: dict[str, object] = {}
        for field in _WORKER_LOG_TEXT_FIELDS:
            value = _bounded_text(entry.get(field))
            if value is not None:
                projected[field] = value
        for field in _WORKER_LOG_BOOL_FIELDS:
            value = entry.get(field)
            if isinstance(value, bool):
                projected[field] = value
        timeout_seconds = _nonnegative_finite_number(entry.get("timeout_seconds"))
        if timeout_seconds is not None:
            projected["timeout_seconds"] = timeout_seconds
        for field in ("memory_limit_mb", "memory_limit_bytes"):
            value = _nonnegative_int(entry.get(field))
            if value is not None:
                projected[field] = value
        returncode = _integer_in_range(
            entry.get("returncode"),
            minimum=-MAX_CAPTURE_RESULT_INTEGER,
            maximum=MAX_CAPTURE_RESULT_INTEGER,
        )
        if returncode is not None:
            projected["returncode"] = returncode
        if projected:
            if not set(projected).issubset(WORKER_LOG_FIELDS):  # pragma: no cover - invariant
                raise AssertionError("worker log projector emitted a non-allowlisted field")
            projected_logs.append(_bounded_mapping(projected))
    return projected_logs


def _project_auto_generation_signal(value: object) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    projected: dict[str, object] = {}

    eligible = value.get("eligible")
    if isinstance(eligible, bool):
        projected["eligible"] = eligible
    for field in ("reason", "trigger"):
        text = _bounded_text(value.get(field))
        if text is not None:
            projected[field] = text
    for field in _AUTO_GENERATION_SIGNAL_COUNT_FIELDS:
        count = _nonnegative_int(value.get(field))
        if count is not None:
            projected[field] = count
    route_script_id = _nonnegative_int(value.get("route_script_id"))
    if route_script_id is not None:
        projected["route_script_id"] = route_script_id
    return _bounded_mapping(projected) if projected else None


def _capture_identity(
    source: Mapping[str, object],
    *,
    trusted_capture_kind: object,
    trusted_capture_id: object,
) -> dict[str, object]:
    kind_is_set = trusted_capture_kind is not _UNSET
    id_is_set = trusted_capture_id is not _UNSET
    if kind_is_set != id_is_set:
        raise TypeError("trusted capture identity requires both kind and id")

    if kind_is_set:
        if trusted_capture_kind is None and trusted_capture_id is None:
            return {}
        kind = _normalized_member(trusted_capture_kind, _CAPTURE_KINDS)
        capture_id = _positive_int(trusted_capture_id)
        if kind is None or capture_id is None:
            raise ValueError("trusted capture identity must be a valid get/post pair")
        return {"capture_kind": kind, "capture_id": capture_id}

    # A script-authored mapping is never a persistence receipt.  Callers at a
    # verified runtime/DB boundary must supply the trusted pair explicitly.
    return {}


def _project_page_quality(value: object) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    profile = value.get("profile")
    if profile is not None and profile != PAGE_QUALITY_PROFILE:
        return None

    projected: dict[str, object] = {"profile": PAGE_QUALITY_PROFILE}
    readable = value.get("is_probably_readable")
    if isinstance(readable, bool):
        projected["is_probably_readable"] = readable

    ratio = value.get("template_noise_ratio")
    if isinstance(ratio, (int, float)) and not isinstance(ratio, bool):
        normalized_ratio = float(ratio)
        if math.isfinite(normalized_ratio) and 0.0 <= normalized_ratio <= 1.0:
            projected["template_noise_ratio"] = normalized_ratio

    content_block_count = _nonnegative_int(value.get("content_block_count"))
    if content_block_count is not None:
        projected["content_block_count"] = content_block_count

    if len(projected) == 1:
        return None
    return _bounded_mapping(projected)


def _project_escalation(value: object) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    outcome = _normalized_member(value.get("outcome"), _ESCALATION_OUTCOMES)
    if outcome is None:
        return None
    projected: dict[str, object] = {"outcome": outcome}
    challenge_kind = _bounded_text(value.get("challenge_kind"))
    if outcome == "challenge" and challenge_kind is not None:
        projected["challenge_kind"] = challenge_kind
    replay_suppressed = value.get("replay_suppressed")
    if isinstance(replay_suppressed, bool):
        projected["replay_suppressed"] = replay_suppressed
    return _bounded_mapping(projected)


def _project_site_ai(value: object) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    package_id = _positive_int(value.get("package_id"))
    stage = _normalized_member(value.get("stage"), _SITE_AI_STAGES)
    if package_id is None or stage is None:
        return None

    projected: dict[str, object] = {"package_id": package_id, "stage": stage}
    status = _bounded_text(value.get("status"))
    if status is not None:
        projected["status"] = status
    record_view_count = _nonnegative_int(value.get("record_view_count"))
    if record_view_count is not None:
        projected["record_view_count"] = record_view_count
    staging_run_id = _bounded_text(value.get("staging_run_id"))
    if staging_run_id is not None:
        projected["staging_run_id"] = staging_run_id
    return _bounded_mapping(projected)


def _project_saved_information_summary(
    source: Mapping[str, object],
    *,
    projected_discovered_count: int | None,
    projected_status: str | None,
    trusted_saved_record_count: object,
) -> dict[str, object] | None:
    existing = source.get("saved_information_summary")
    summary_source: Mapping[str, object] = existing if isinstance(existing, Mapping) else {}
    projected: dict[str, object] = {}

    capture_status = _bounded_text(summary_source.get("capture_result_status"))
    if capture_status is None:
        capture_status = projected_status
    if capture_status is not None:
        projected["capture_result_status"] = capture_status

    discovered_count = _nonnegative_int(summary_source.get("discovered_count"))
    if discovered_count is None:
        discovered_count = projected_discovered_count
    if discovered_count is not None:
        projected["discovered_count"] = discovered_count

    preview_count = _nonnegative_int(summary_source.get("discovered_preview_count"))
    if preview_count is None:
        preview_count = _sequence_count(source.get("discovered_preview"))
    if preview_count is not None:
        projected["discovered_preview_count"] = preview_count

    structured_field_count = _nonnegative_int(summary_source.get("structured_field_count"))
    if structured_field_count is None:
        structured_fields = source.get("structured_fields")
        if isinstance(structured_fields, Mapping):
            structured_field_count = _nonnegative_int(len(structured_fields))
    if structured_field_count is not None:
        projected["structured_field_count"] = structured_field_count

    if trusted_saved_record_count is _UNSET or trusted_saved_record_count is None:
        saved_record_count = None
    else:
        saved_record_count = _nonnegative_int(trusted_saved_record_count)
        if saved_record_count is None:
            raise ValueError("trusted saved record count must be a non-negative integer or None")
    if saved_record_count is not None:
        projected["saved_record_count"] = saved_record_count

    return _bounded_mapping(projected) if projected else None


def _bounded_text(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > MAX_CAPTURE_RESULT_STRING_CHARS:
        return None
    normalized = value.strip()
    return normalized or None


def _normalized_member(value: object, members: frozenset[str]) -> str | None:
    text = _bounded_text(value)
    if text is None:
        return None
    normalized = text.casefold()
    return normalized if normalized in members else None


def _positive_int(value: object) -> int | None:
    return _integer_in_range(value, minimum=1, maximum=MAX_CAPTURE_RESULT_INTEGER)


def _nonnegative_int(value: object) -> int | None:
    return _integer_in_range(value, minimum=0, maximum=MAX_CAPTURE_RESULT_INTEGER)


def _http_status(value: object) -> int | None:
    return _integer_in_range(value, minimum=100, maximum=599)


def _integer_in_range(value: object, *, minimum: int, maximum: int) -> int | None:
    if not isinstance(value, int) or isinstance(value, bool):
        return None
    return value if minimum <= value <= maximum else None


def _nonnegative_finite_number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, int):
        return value if 0 <= value <= MAX_CAPTURE_RESULT_INTEGER else None
    return value if math.isfinite(value) and value >= 0.0 else None


def _sequence_count(value: object) -> int | None:
    if not isinstance(value, (list, tuple)):
        return None
    return _nonnegative_int(len(value))


def _first_sequence_count(
    source: Mapping[str, object],
    fields: tuple[str, ...],
) -> int | None:
    # ``len`` is intentional: record and URL sequences are never iterated to
    # construct a mainline summary.
    for field in fields:
        count = _sequence_count(source.get(field))
        if count is not None:
            return count
    return None


def _bounded_mapping(value: dict[str, object]) -> dict[str, object]:
    if len(value) > MAX_CAPTURE_RESULT_MAPPING_ITEMS:  # pragma: no cover - invariant
        raise AssertionError("capture result mapping exceeds its fixed field cap")
    return value


__all__ = [
    "AUTO_GENERATION_RESULT_FIELDS",
    "CAPTURE_RESULT_FIELDS",
    "MAX_CAPTURE_RESULT_INTEGER",
    "MAX_CAPTURE_RESULT_LIST_ITEMS",
    "MAX_CAPTURE_RESULT_MAPPING_ITEMS",
    "MAX_CAPTURE_RESULT_STRING_CHARS",
    "MAX_WORKER_LOG_ITEMS",
    "PAGE_QUALITY_PROFILE",
    "WORKER_LOG_FIELDS",
    "project_auto_generation_result",
    "project_capture_result",
    "project_worker_logs",
]
