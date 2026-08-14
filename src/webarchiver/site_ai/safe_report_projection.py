"""Host-only, value-free projection of real Site-AI generation reports.

The real-generation report is an internal evidence envelope and deliberately
contains fields that must not be rendered during routine host review.  This
module accepts only the fixed run identity and bounded scalar contracts below,
then constructs fresh dictionaries containing the small public projection.

Malformed core evidence fails closed.  Generation observability is different:
it is optional telemetry, so a malformed v2 payload is discarded as a whole
without hiding the otherwise valid run outcome.  No raw report container is
ever returned.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
from typing import Mapping

from webarchiver.site_ai.admitted_run_receipt import (
    admitted_run_receipt_is_verified,
)
from webarchiver.site_ai.authoring_tool_contract import (
    AUTHORING_CLOSURE_AUDIT_PROFILE,
    AUTHORING_TOOL_AUDIT_MAX_EVENTS,
    valid_authoring_tool_audit_outcome,
    valid_authoring_tool_audit_request_header_names,
)
from webarchiver.site_ai.resolver_boundary import (
    RESOLVER_CLEANUP_PROFILE,
    RESOLVER_CONFIG_GENERATION_PROFILE,
    RESOLVER_OBSERVATION_PROFILE,
    safe_resolver_cleanup_receipt,
    safe_resolver_config_generation_sha256,
    safe_resolver_observation_sha256,
)

REAL_GENERATION_REPORT_PROFILE = "webarchiver-site-ai-real-generation-v1"
SAFE_REPORT_PROJECTION_PROFILE = "webarchiver-site-ai-safe-report-projection-v1"
SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE = (
    "webarchiver-site-ai-safe-pre-admission-failure-projection-v1"
)
TIME_ONLY_GENERATION_PROFILE = "webarchiver-site-ai-time-only-generation-v3"
TIME_ONLY_INVOCATION_PROFILE = (
    "webarchiver-site-ai-time-only-invocation-observability-v2"
)

_REPORT_MAX_BYTES = 8 * 1024 * 1024
_COUNTER_MAX = 10**18
_LOGICAL_TURN_TIMEOUT_MAX_SECONDS = 5_400
_MAX_INVOCATIONS = 1_024
_MAX_TOTAL_TOOL_EVENTS = 4_096
_ROUND_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}\Z")
_PACKAGE_VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+:~_-]{0,255}\Z")
_MODELS = frozenset(
    {
        "gpt-5.6-luna",
        "gpt-5.6-terra",
        "gpt-5.6-sol",
    }
)
_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max", "ultra"})
_REPORT_STATUSES = frozenset({"complete", "failed"})
_CANDIDATE_OUTCOMES = frozenset(
    {
        "awaiting_review",
        "failed_no_candidate",
        "failed_with_audited_draft",
        "refused_no_candidate",
        "refused_with_audited_draft",
    }
)
_WORKFLOW_STATUSES = frozenset({"awaiting_review", "failed", "refused"})
_FINALIZATION_ERROR_KINDS = frozenset(
    {
        "ReportFinalizationFailure",
        "AgentRunExportFailure",
        "ResolverCleanupFailure",
    }
)
_DATABASE_CLEANUP_ERROR_KIND = "DatabaseCleanupFailure"
_REFERENCE_ATTESTATION_ERROR_KIND = "ReferenceSnapshotAttestationFailed"
_GENERATION_FAILURE_PROFILE = "webarchiver-site-ai-generation-failure-v1"
_GENERATION_FAILURE_KEYS = frozenset({"profile", "phase", "action"})
_GENERATION_FAILURE_VISIBILITY_KEYS = _GENERATION_FAILURE_KEYS | {"visibility_phase"}
_GENERATION_FAILURE_PHASES = frozenset(
    {"provider_turn", "finish_validation", "post_generation", "unknown"}
)
_GENERATION_FAILURE_ACTIONS = frozenset(
    {
        "model_visible_leakage",
        "budget_exhausted",
        "provider_stall",
        "timeout",
        "transport_error",
        "invalid_control_envelope",
        "invalid_session_identity",
        "host_integrity_error",
        "unknown",
    }
)
_GENERATION_FAILURE_VISIBILITY_PHASES = frozenset(
    {"prelaunch", "attempt", "terminal_rollout", "unknown"}
)
_WORKFLOW_FAILURE_PROFILE = "webarchiver-site-ai-workflow-failure-v1"
_WORKFLOW_FAILURE_KEYS = frozenset({"profile", "classification"})
_WORKFLOW_FAILURE_CLASSIFICATIONS = frozenset(
    {
        "validation_no_progress",
        "validation_revision_stopped",
        "dynamic_candidate_failure",
        "workflow_infrastructure",
        "unknown",
    }
)
_REFERENCE_FAILURE_KEYS = frozenset(
    {
        "status",
        "profile",
        "file_count",
        "bytes",
        "aggregate_sha256",
        "model_binding",
        "model_binding_error_kind",
    }
)
_PREFLIGHT_RECEIPT_PROFILE = "webarchiver-site-ai-preflight-receipt-binding-v1"
_PREFLIGHT_RECEIPT_KEYS = frozenset(
    {
        "profile",
        "status",
        "binding",
        "preflight_round",
        "report_sha256",
        "harness_sha256",
    }
)
_PRE_ADMISSION_MODEL_EVIDENCE_KEYS = frozenset(
    {
        "workflow",
        "generation_usage",
        "round_budget",
        "generation_metrics",
        "authoring_tool_usage",
        "authoring_tool_audit",
    }
)
_ERROR_KIND_MAX_CHARS = 128
_DATABASE_CLEANUP_KEYS = frozenset(
    {
        "profile",
        "status",
        "database_absent",
        "roles_absent",
        "verified_role_count",
    }
)
_DATABASE_CLEANUP_PROFILE = "webarchiver-site-ai-database-cleanup-v1"
_RESOLVER_CONFIG_GENERATION_FIELDS = (
    "status",
    "profile",
    "implementation_sha256",
    "binary_sha256",
    "package_version",
    "config_sha256",
    "resolv_sha256",
    "cache_enabled",
    "monitoring_enabled",
    "proxy_argument_exposed",
    "proxy_log_enabled",
    "application_dns_only",
    "connection_level_ssrf_closed",
    "proxy_secondary_resolution_pinned",
)
_RESOLVER_CONFIG_GENERATION_KEYS = frozenset(
    _RESOLVER_CONFIG_GENERATION_FIELDS
)
_RESOLVER_CONFIG_STRING_FIELDS = frozenset(
    {
        "status",
        "profile",
        "implementation_sha256",
        "binary_sha256",
        "package_version",
        "config_sha256",
        "resolv_sha256",
    }
)
_RESOLVER_CONFIG_BOOL_FIELDS = _RESOLVER_CONFIG_GENERATION_KEYS.difference(
    _RESOLVER_CONFIG_STRING_FIELDS
)
_RESOLVER_OBSERVATION_FIELDS = (
    "status",
    "profile",
    "config_generation_sha256",
    "activation_id_sha256",
    "fresh_daemon_observed",
    "service_active_observed",
    "main_pid_observed",
    "cgroup_membership_observed",
    "environment_file_absent_observed",
    "direct_dns_answer_observed",
    "mount_namespace_private_observed",
    "resolv_conf_read_only_observed",
    "getaddrinfo_observed",
    "application_dns_only",
    "connection_level_ssrf_closed",
    "proxy_secondary_resolution_pinned",
)
_RESOLVER_OBSERVATION_KEYS = frozenset(_RESOLVER_OBSERVATION_FIELDS)
_RESOLVER_OBSERVATION_STRING_FIELDS = frozenset(
    {
        "status",
        "profile",
        "config_generation_sha256",
        "activation_id_sha256",
    }
)
_RESOLVER_OBSERVATION_BOOL_FIELDS = _RESOLVER_OBSERVATION_KEYS.difference(
    _RESOLVER_OBSERVATION_STRING_FIELDS
)
_RESOLVER_CLEANUP_FIELDS = (
    "status",
    "profile",
    "unit_absent",
    "main_pid_absent",
    "cgroup_processes_absent",
    "runtime_root_absent",
)
_RESOLVER_CLEANUP_KEYS = frozenset(_RESOLVER_CLEANUP_FIELDS)
_GENERATION_USAGE_KEYS = frozenset(
    {
        "profile",
        "enforcement",
        "timeout_seconds_per_logical_turn",
        "retry_resume_share_turn_deadline",
        "validation_revision_gets_fresh_deadline",
        "model_calls",
        "generation_invocations",
        "codex_turns",
        "telemetry_rows",
        "telemetry_complete",
        "usage",
        "invocations",
    }
)
_USAGE_KEYS = frozenset(
    {
        "model_elapsed_seconds",
        "tool_calls",
        "exec_attempts",
        "total_tokens",
        "uncached_tokens",
    }
)
_USAGE_DELTA_KEYS = _USAGE_KEYS | {"codex_turns"}
_INVOCATION_BASE_KEYS = frozenset(
    {
        "profile",
        "ordinal",
        "disposition",
        "usage_delta",
        "usage_delta_complete",
        "delivery",
        "tool_events",
        "tool_events_complete",
        "closure",
        "closure_complete",
        "complete",
    }
)
_USAGE_INCOMPLETE_REASON_KEY = "usage_incomplete_reason_code"
_USAGE_INCOMPLETE_REASON_CODES = frozenset(
    {
        "elapsed_invalid",
        "turn_count_invalid",
        "stream_missing",
        "stream_profile_invalid",
        "usage_accounting_incomplete",
        "observed_invalid",
    }
)
_REFUSAL_KEYS = frozenset(
    {
        "refusal_reason_code",
        "last_audited_candidate_invocation_index",
    }
)
_INVOCATION_DISPOSITIONS = frozenset({"ready", "refused", "error", "invalid"})
_DELIVERY_KEYS = frozenset(
    {
        "attempted",
        "accepted",
        "completed",
        "failed",
        "rejected",
        "response_delivery_failures",
        "in_flight",
        "complete",
    }
)
_TOOL_EVENT_KEYS = frozenset(
    {"sequence", "tool_name", "operation", "failed", "reason_code"}
)
_TOOL_EVENT_HEADER_NAMES_KEY = "request_header_names"
_CLOSURE_KEYS = frozenset({"profile", "lifetime_state", "state", "events"})
_CLOSURE_EVENT_KEYS = frozenset({"sequence", "transition"})
_MISSING = object()


class SafeReportProjectionError(RuntimeError):
    """A report cannot be represented by the host-safe projection."""


@dataclass(frozen=True, slots=True)
class _StablePlainFile:
    payload: bytes
    fingerprint: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class _LoadedRealGenerationReport:
    path: Path
    document: dict[str, object]
    payload_sha256: str
    fingerprint: tuple[int, ...]


def project_finalized_real_generation_report(
    document: object,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    """Project an admitted run or one strictly pre-admission failure.

    The admitted projector remains a separate capability used by candidate
    consumers.  This dispatcher exists only for the report CLI so a host can
    diagnose a finalized failure that happened before model admission.
    """

    _validate_expectations(
        expected_round=expected_round,
        expected_model=expected_model,
        expected_effort=expected_effort,
        expected_timeout_seconds=expected_timeout_seconds,
    )
    if type(document) is not dict:
        raise SafeReportProjectionError("safe report projection is unavailable")
    uses_real_llm = document.get("uses_real_llm")
    if uses_real_llm is True:
        return project_real_generation_report(
            document,
            expected_round=expected_round,
            expected_model=expected_model,
            expected_effort=expected_effort,
            expected_timeout_seconds=expected_timeout_seconds,
        )
    if uses_real_llm is not False:
        raise SafeReportProjectionError("safe report projection is unavailable")
    return _project_pre_admission_failure(
        document,
        expected_round=expected_round,
        expected_model=expected_model,
        expected_effort=expected_effort,
        expected_timeout_seconds=expected_timeout_seconds,
    )


def _project_pre_admission_failure(
    document: dict[str, object],
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    profile = document.get("profile")
    round_name = document.get("round")
    mode = document.get("mode")
    model = document.get("model")
    effort = document.get("reasoning_effort")
    budget_profile = document.get("generation_budget_profile")
    candidate_outcome = document.get("candidate_outcome")
    if (
        type(profile) is not str
        or profile != REAL_GENERATION_REPORT_PROFILE
        or type(round_name) is not str
        or round_name != expected_round
        or type(mode) is not str
        or mode != "run"
        or type(model) is not str
        or model != expected_model
        or type(effort) is not str
        or effort != expected_effort
        or type(budget_profile) is not str
        or budget_profile != "time_only"
        or type(candidate_outcome) is not str
        or candidate_outcome != "failed_no_candidate"
        or not _PRE_ADMISSION_MODEL_EVIDENCE_KEYS.isdisjoint(document)
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")

    limits = document.get("requested_limits")
    if (
        type(limits) is not dict
        or set(limits) != {"timeout_seconds"}
        or type(limits.get("timeout_seconds")) is not int
        or limits.get("timeout_seconds") != expected_timeout_seconds
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")

    status = document.get("status")
    if type(status) is not str or status not in {"failed", "not_ready"}:
        raise SafeReportProjectionError("safe report projection is unavailable")
    _started_at, started = _project_timestamp(document.get("started_at"))
    _finished_at, finished = _project_timestamp(document.get("finished_at"))
    if finished < started or _bounded_number(document.get("elapsed_seconds")) is None:
        raise SafeReportProjectionError("safe report projection is unavailable")

    cleanup = _project_database_cleanup(document.get("sections"))
    (
        resolver_config_generation,
        resolver_observation,
        resolver_cleanup,
    ) = _project_resolver_evidence(document.get("sections"))
    _require_resolver_cleanup_error_coherence(document)
    error_kind = document.get("error_kind", _MISSING)
    if error_kind is not _MISSING and (
        type(error_kind) is not str
        or not error_kind
        or len(error_kind) > _ERROR_KIND_MAX_CHARS
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")

    failure = _classify_pre_admission_failure(
        document,
        status=status,
        error_kind=error_kind,
        cleanup=cleanup,
    )
    return {
        "profile": SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE,
        "run": {
            "report_profile": REAL_GENERATION_REPORT_PROFILE,
            "round": expected_round,
            "mode": "run",
            "model": expected_model,
            "reasoning_effort": expected_effort,
            "generation_budget_profile": "time_only",
            "requested_limits": {"timeout_seconds": expected_timeout_seconds},
            "uses_real_llm": False,
            "status": status,
            "candidate_outcome": "failed_no_candidate",
            "finalized": True,
        },
        "failure": failure,
        "database_cleanup": cleanup,
        "resolver_config_generation": resolver_config_generation,
        "resolver_observation": resolver_observation,
        "resolver_cleanup": resolver_cleanup,
    }


def _classify_pre_admission_failure(
    document: Mapping[str, object],
    *,
    status: str,
    error_kind: object,
    cleanup: Mapping[str, object],
) -> dict[str, str]:
    receipt_status, receipt_binding = _pre_admission_receipt_state(document)
    cleanup_status = cleanup.get("status")
    if cleanup_status == "failed":
        if status != "failed" or error_kind != _DATABASE_CLEANUP_ERROR_KIND:
            raise SafeReportProjectionError("safe report projection is unavailable")
        return {
            "phase": "finalization",
            "classification": "database_cleanup_failure",
        }
    if error_kind == _DATABASE_CLEANUP_ERROR_KIND:
        raise SafeReportProjectionError("safe report projection is unavailable")
    if status == "not_ready":
        if error_kind is not _MISSING or (receipt_status, receipt_binding) != (
            "ready",
            "verified",
        ):
            raise SafeReportProjectionError("safe report projection is unavailable")
        return {
            "phase": "admission_gate",
            "classification": "readiness_failure",
        }
    if error_kind in _FINALIZATION_ERROR_KINDS:
        return {
            "phase": "finalization",
            "classification": "report_finalization_failure",
        }

    if receipt_status == "failed":
        return {
            "phase": "admission_gate",
            "classification": "preflight_binding_failure",
        }
    return {"phase": "pre_admission", "classification": "host_failure"}


def _pre_admission_receipt_state(
    document: Mapping[str, object],
) -> tuple[str, str]:
    sections = document.get("sections")
    if type(sections) is not dict:
        raise SafeReportProjectionError("safe report projection is unavailable")
    receipt = sections.get("preflight_receipt", _MISSING)
    if type(receipt) is not dict or set(receipt) != _PREFLIGHT_RECEIPT_KEYS:
        raise SafeReportProjectionError("safe report projection is unavailable")
    receipt_profile = receipt.get("profile")
    receipt_status = receipt.get("status")
    receipt_binding = receipt.get("binding")
    if (
        type(receipt_profile) is not str
        or receipt_profile != _PREFLIGHT_RECEIPT_PROFILE
        or type(receipt_status) is not str
        or type(receipt_binding) is not str
        or (receipt_status, receipt_binding)
        not in {
            ("pending", "pending"),
            ("ready", "verified"),
            ("failed", "failed"),
        }
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")
    reference = sections.get("reference", _MISSING)
    if reference is not _MISSING:
        if type(reference) is not dict:
            raise SafeReportProjectionError("safe report projection is unavailable")
        model_binding = reference.get("model_binding", _MISSING)
        if type(model_binding) is not str or model_binding != "not_invoked":
            raise SafeReportProjectionError("safe report projection is unavailable")
    return receipt_status, receipt_binding


def project_real_generation_report(
    document: object,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    """Return a detached, fixed-field projection of one finalized run report."""

    _validate_expectations(
        expected_round=expected_round,
        expected_model=expected_model,
        expected_effort=expected_effort,
        expected_timeout_seconds=expected_timeout_seconds,
    )
    if type(document) is not dict:
        raise SafeReportProjectionError("safe report projection is unavailable")

    if (
        document.get("profile") != REAL_GENERATION_REPORT_PROFILE
        or document.get("round") != expected_round
        or document.get("mode") != "run"
        or document.get("model") != expected_model
        or document.get("reasoning_effort") != expected_effort
        or document.get("generation_budget_profile") != "time_only"
        or document.get("uses_real_llm") is not True
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")

    limits = document.get("requested_limits")
    if (
        type(limits) is not dict
        or set(limits) != {"timeout_seconds"}
        or type(limits.get("timeout_seconds")) is not int
        or limits.get("timeout_seconds") != expected_timeout_seconds
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")

    report_status = document.get("status")
    candidate_outcome = document.get("candidate_outcome")
    if (
        type(report_status) is not str
        or report_status not in _REPORT_STATUSES
        or type(candidate_outcome) is not str
        or candidate_outcome not in _CANDIDATE_OUTCOMES
        or (
            report_status == "complete"
            and candidate_outcome
            not in {
                "awaiting_review",
                "refused_no_candidate",
                "refused_with_audited_draft",
            }
        )
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")

    started_at, started = _project_timestamp(document.get("started_at"))
    finished_at, finished = _project_timestamp(document.get("finished_at"))
    elapsed_seconds = _bounded_number(document.get("elapsed_seconds"))
    if finished < started or elapsed_seconds is None:
        raise SafeReportProjectionError("safe report projection is unavailable")

    workflow, raw_workflow = _project_workflow(
        document.get("workflow", _MISSING),
        candidate_outcome=candidate_outcome,
    )
    cleanup = _project_database_cleanup(document.get("sections"))
    (
        resolver_config_generation,
        resolver_observation,
        resolver_cleanup,
    ) = _project_resolver_evidence(document.get("sections"))
    if report_status == "failed":
        _require_resolver_cleanup_error_coherence(document)
    if report_status == "complete" and cleanup.get("status") != "ready":
        raise SafeReportProjectionError("safe report projection is unavailable")
    if not admitted_run_receipt_is_verified(document):
        raise SafeReportProjectionError("safe report projection is unavailable")

    projection: dict[str, object] = {
        "profile": SAFE_REPORT_PROJECTION_PROFILE,
        "run": {
            "report_profile": REAL_GENERATION_REPORT_PROFILE,
            "round": expected_round,
            "mode": "run",
            "model": expected_model,
            "reasoning_effort": expected_effort,
            "generation_budget_profile": "time_only",
            "requested_limits": {
                "timeout_seconds": expected_timeout_seconds,
            },
            "uses_real_llm": True,
            "status": report_status,
            "candidate_outcome": candidate_outcome,
            "started_at": started_at,
            "finished_at": finished_at,
            "elapsed_seconds": elapsed_seconds,
        },
        "workflow": workflow,
        "database_cleanup": cleanup,
        "resolver_config_generation": resolver_config_generation,
        "resolver_observation": resolver_observation,
        "resolver_cleanup": resolver_cleanup,
    }
    if report_status == "failed":
        projection["failure"] = _project_admitted_failure(
            document,
            cleanup=cleanup,
        )

    raw_usage = document.get("generation_usage", _MISSING)
    workflow_usage = (
        raw_workflow.get("generation_usage", _MISSING)
        if raw_workflow is not None
        else _MISSING
    )
    usage_status = "absent"
    usage_projection: dict[str, object] | None = None
    if raw_usage is not _MISSING or workflow_usage is not _MISSING:
        usage_status = "discarded"
        if raw_usage is not _MISSING:
            top_projection = _project_generation_usage(
                raw_usage,
                expected_timeout_seconds=expected_timeout_seconds,
            )
            workflow_projection = (
                top_projection
                if workflow_usage is _MISSING
                else _project_generation_usage(
                    workflow_usage,
                    expected_timeout_seconds=expected_timeout_seconds,
                )
            )
            if top_projection is not None and workflow_projection == top_projection:
                usage_projection = top_projection
                usage_status = "valid"
    projection["generation_usage_status"] = usage_status
    if usage_projection is not None:
        projection["generation_usage"] = usage_projection
    return projection


def _project_admitted_failure(
    document: Mapping[str, object],
    *,
    cleanup: Mapping[str, object],
) -> dict[str, str]:
    """Rebuild one admitted failure from fixed, host-owned classifications."""

    raw_generation_failure = document.get("generation_failure", _MISSING)
    generation_failure = (
        None
        if raw_generation_failure is _MISSING
        else _project_generation_failure(raw_generation_failure)
    )
    workflow_failure = _project_workflow_failure(document.get("workflow", _MISSING))
    error_kind = document.get("error_kind", _MISSING)
    if error_kind is not _MISSING and (type(error_kind) is not str):
        raise SafeReportProjectionError("safe report projection is unavailable")

    cleanup_status = cleanup.get("status")
    if cleanup_status == "failed":
        if error_kind != _DATABASE_CLEANUP_ERROR_KIND:
            raise SafeReportProjectionError("safe report projection is unavailable")
        return {
            "phase": "finalization",
            "classification": "database_cleanup_failure",
        }
    if error_kind == _DATABASE_CLEANUP_ERROR_KIND:
        raise SafeReportProjectionError("safe report projection is unavailable")
    if error_kind in _FINALIZATION_ERROR_KINDS:
        return {
            "phase": "finalization",
            "classification": "report_finalization_failure",
        }
    if error_kind == _REFERENCE_ATTESTATION_ERROR_KIND:
        if not _canonical_reference_attestation_failure(document.get("sections")):
            raise SafeReportProjectionError("safe report projection is unavailable")
        return {
            "phase": "post_generation",
            "classification": "reference_attestation_failure",
        }
    if generation_failure is not None:
        return generation_failure
    if workflow_failure is not None:
        return workflow_failure
    return {"phase": "unknown", "classification": "unclassified_failure"}


def _project_generation_failure(value: object) -> dict[str, str]:
    if type(value) is not dict or set(value) not in {
        _GENERATION_FAILURE_KEYS,
        _GENERATION_FAILURE_VISIBILITY_KEYS,
    }:
        raise SafeReportProjectionError("safe report projection is unavailable")
    profile = value.get("profile")
    phase = value.get("phase")
    action = value.get("action")
    if (
        type(profile) is not str
        or profile != _GENERATION_FAILURE_PROFILE
        or type(phase) is not str
        or phase not in _GENERATION_FAILURE_PHASES
        or type(action) is not str
        or action not in _GENERATION_FAILURE_ACTIONS
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")
    if "visibility_phase" in value:
        visibility_phase = value.get("visibility_phase")
        if (
            action != "model_visible_leakage"
            or type(visibility_phase) is not str
            or visibility_phase not in _GENERATION_FAILURE_VISIBILITY_PHASES
        ):
            raise SafeReportProjectionError("safe report projection is unavailable")
    return {"phase": phase, "classification": action}


def _project_workflow_failure(value: object) -> dict[str, str] | None:
    if type(value) is not dict:
        return None
    raw = value.get("workflow_failure", _MISSING)
    if raw is _MISSING:
        return None
    if type(raw) is not dict or set(raw) != _WORKFLOW_FAILURE_KEYS:
        raise SafeReportProjectionError("safe report projection is unavailable")
    profile = raw.get("profile")
    classification = raw.get("classification")
    if (
        type(profile) is not str
        or profile != _WORKFLOW_FAILURE_PROFILE
        or type(classification) is not str
        or classification not in _WORKFLOW_FAILURE_CLASSIFICATIONS
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")
    return {"phase": "workflow_validation", "classification": classification}


def _canonical_reference_attestation_failure(sections: object) -> bool:
    if type(sections) is not dict:
        return False
    reference = sections.get("reference", _MISSING)
    if type(reference) is not dict or set(reference) != _REFERENCE_FAILURE_KEYS:
        return False
    model_binding = reference.get("model_binding")
    marker = reference.get("model_binding_error_kind")
    return bool(
        type(model_binding) is str
        and model_binding == "failed"
        and type(marker) is str
        and marker == _REFERENCE_ATTESTATION_ERROR_KIND
    )


def load_and_project_real_generation_report(
    report_path: str | Path,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    """Load one stable plain JSON file and return its safe projection."""

    loaded = _load_real_generation_report(report_path)
    try:
        return project_real_generation_report(
            loaded.document,
            expected_round=expected_round,
            expected_model=expected_model,
            expected_effort=expected_effort,
            expected_timeout_seconds=expected_timeout_seconds,
        )
    finally:
        _require_loaded_report_unchanged(loaded)


def load_and_project_finalized_real_generation_report(
    report_path: str | Path,
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> dict[str, object]:
    """Load one stable report for the host report-only dispatcher."""

    loaded = _load_real_generation_report(report_path)
    try:
        return project_finalized_real_generation_report(
            loaded.document,
            expected_round=expected_round,
            expected_model=expected_model,
            expected_effort=expected_effort,
            expected_timeout_seconds=expected_timeout_seconds,
        )
    finally:
        _require_loaded_report_unchanged(loaded)


def _load_real_generation_report(
    report_path: str | Path,
) -> _LoadedRealGenerationReport:
    """Load strict report JSON while retaining only host-internal identity."""

    try:
        path = Path(report_path).absolute()
    except (TypeError, ValueError, OSError):
        raise SafeReportProjectionError(
            "safe report projection is unavailable"
        ) from None
    stable = _read_stable_plain_file_record(path, max_bytes=_REPORT_MAX_BYTES)
    try:
        document = json.loads(
            stable.payload.decode("utf-8"),
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=_reject_json_constant,
            parse_float=_parse_finite_json_float,
        )
    except (
        UnicodeDecodeError,
        json.JSONDecodeError,
        RecursionError,
        ValueError,
    ):
        raise SafeReportProjectionError(
            "safe report projection is unavailable"
        ) from None
    if type(document) is not dict:
        raise SafeReportProjectionError("safe report projection is unavailable")
    return _LoadedRealGenerationReport(
        path=path,
        document=document,
        payload_sha256=hashlib.sha256(stable.payload).hexdigest(),
        fingerprint=stable.fingerprint,
    )


def _require_loaded_report_unchanged(
    loaded: _LoadedRealGenerationReport,
) -> None:
    """Fail closed when the report path or bytes changed after initial load."""

    stable = _read_stable_plain_file_record(
        loaded.path,
        max_bytes=_REPORT_MAX_BYTES,
    )
    if (
        stable.fingerprint != loaded.fingerprint
        or hashlib.sha256(stable.payload).hexdigest() != loaded.payload_sha256
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")


def _validate_expectations(
    *,
    expected_round: str,
    expected_model: str,
    expected_effort: str,
    expected_timeout_seconds: int,
) -> None:
    if (
        type(expected_round) is not str
        or len(expected_round) > 64
        or _ROUND_RE.fullmatch(expected_round) is None
        or type(expected_model) is not str
        or expected_model not in _MODELS
        or type(expected_effort) is not str
        or expected_effort not in _EFFORTS
        or type(expected_timeout_seconds) is not int
        or expected_timeout_seconds <= 0
        or expected_timeout_seconds > _LOGICAL_TURN_TIMEOUT_MAX_SECONDS
    ):
        raise ValueError("safe report expectations are invalid")


def _project_timestamp(value: object) -> tuple[str, datetime]:
    if type(value) is not str or len(value) > 64:
        raise SafeReportProjectionError("safe report projection is unavailable")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise SafeReportProjectionError(
            "safe report projection is unavailable"
        ) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise SafeReportProjectionError("safe report projection is unavailable")
    normalized = parsed.astimezone(UTC)
    return normalized.isoformat(), normalized


def _project_workflow(
    value: object,
    *,
    candidate_outcome: str,
) -> tuple[dict[str, object], dict[str, object] | None]:
    if value is _MISSING:
        if candidate_outcome != "failed_no_candidate":
            raise SafeReportProjectionError("safe report projection is unavailable")
        return {"status": None, "host_validation_retries": None}, None
    if type(value) is not dict:
        raise SafeReportProjectionError("safe report projection is unavailable")
    status = value.get("status")
    if type(status) is not str or status not in _WORKFLOW_STATUSES:
        raise SafeReportProjectionError("safe report projection is unavailable")
    expected_status = (
        "awaiting_review"
        if candidate_outcome == "awaiting_review"
        else "refused" if candidate_outcome.startswith("refused_") else "failed"
    )
    if status != expected_status:
        raise SafeReportProjectionError("safe report projection is unavailable")
    retries = value.get("host_validation_retries", None)
    if retries is not None and _bounded_count(retries) is None:
        raise SafeReportProjectionError("safe report projection is unavailable")
    return {
        "status": status,
        "host_validation_retries": retries,
    }, value


def _project_database_cleanup(sections: object) -> dict[str, object]:
    if type(sections) is not dict:
        raise SafeReportProjectionError("safe report projection is unavailable")
    value = sections.get("database_cleanup")
    if type(value) is not dict or set(value) != _DATABASE_CLEANUP_KEYS:
        raise SafeReportProjectionError("safe report projection is unavailable")
    profile = value.get("profile")
    status = value.get("status")
    if type(profile) is not str or type(status) is not str:
        raise SafeReportProjectionError("safe report projection is unavailable")
    canonical_ready = (
        status == "ready"
        and value.get("database_absent") is True
        and value.get("roles_absent") is True
        and type(value.get("verified_role_count")) is int
        and value.get("verified_role_count") == 4
    )
    canonical_failed = (
        status == "failed"
        and value.get("database_absent") is False
        and value.get("roles_absent") is False
        and type(value.get("verified_role_count")) is int
        and value.get("verified_role_count") == 0
    )
    if profile != _DATABASE_CLEANUP_PROFILE or not (
        canonical_ready or canonical_failed
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")
    return {
        "profile": _DATABASE_CLEANUP_PROFILE,
        "status": status,
        "database_absent": value["database_absent"],
        "roles_absent": value["roles_absent"],
        "verified_role_count": value["verified_role_count"],
    }


def _project_resolver_evidence(
    sections: object,
) -> tuple[dict[str, object], dict[str, object], dict[str, object]]:
    """Validate and detach the three host-free resolver evidence layers."""

    if type(sections) is not dict:
        raise SafeReportProjectionError("safe report projection is unavailable")
    config = sections.get("resolver_config_generation")
    observation = sections.get("resolver_observation")
    cleanup = sections.get("resolver_cleanup")
    if (
        not _plain_resolver_mapping(
            config,
            keys=_RESOLVER_CONFIG_GENERATION_KEYS,
            string_fields=_RESOLVER_CONFIG_STRING_FIELDS,
            bool_fields=_RESOLVER_CONFIG_BOOL_FIELDS,
        )
        or config.get("profile") != RESOLVER_CONFIG_GENERATION_PROFILE
        or _PACKAGE_VERSION_RE.fullmatch(config["package_version"]) is None
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")
    config_sha256 = safe_resolver_config_generation_sha256(config)
    if config_sha256 is None:
        raise SafeReportProjectionError("safe report projection is unavailable")
    if (
        not _plain_resolver_mapping(
            observation,
            keys=_RESOLVER_OBSERVATION_KEYS,
            string_fields=_RESOLVER_OBSERVATION_STRING_FIELDS,
            bool_fields=_RESOLVER_OBSERVATION_BOOL_FIELDS,
        )
        or observation.get("profile") != RESOLVER_OBSERVATION_PROFILE
        or safe_resolver_observation_sha256(
            observation,
            config_generation_sha256=config_sha256,
        )
        is None
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")
    if (
        not _exact_plain_dict_keys(cleanup, _RESOLVER_CLEANUP_KEYS)
        or type(cleanup.get("status")) is not str
        or type(cleanup.get("profile")) is not str
        or cleanup.get("profile") != RESOLVER_CLEANUP_PROFILE
        or any(
            type(cleanup.get(key)) is not bool
            for key in _RESOLVER_CLEANUP_KEYS.difference({"status", "profile"})
        )
    ):
        raise SafeReportProjectionError("safe report projection is unavailable")
    detached_cleanup = safe_resolver_cleanup_receipt(cleanup)
    if detached_cleanup is None:
        raise SafeReportProjectionError("safe report projection is unavailable")
    return (
        {key: config[key] for key in _RESOLVER_CONFIG_GENERATION_FIELDS},
        {key: observation[key] for key in _RESOLVER_OBSERVATION_FIELDS},
        {key: detached_cleanup[key] for key in _RESOLVER_CLEANUP_FIELDS},
    )


def _plain_resolver_mapping(
    value: object,
    *,
    keys: frozenset[str],
    string_fields: frozenset[str],
    bool_fields: frozenset[str],
) -> bool:
    """Preclude coercion hooks before calling the shared pure validators."""

    return bool(
        _exact_plain_dict_keys(value, keys)
        and all(type(value.get(key)) is str for key in string_fields)
        and all(type(value.get(key)) is bool for key in bool_fields)
    )


def _exact_plain_dict_keys(value: object, keys: frozenset[str]) -> bool:
    return bool(
        type(value) is dict
        and len(value) == len(keys)
        and all(type(key) is str for key in value)
        and frozenset(value) == keys
    )


def _require_resolver_cleanup_error_coherence(
    document: Mapping[str, object],
) -> None:
    """A finalized ready receipt cannot coexist with cleanup-failure status."""

    error_kind = document.get("error_kind", _MISSING)
    if type(error_kind) is str and error_kind == "ResolverCleanupFailure":
        raise SafeReportProjectionError("safe report projection is unavailable")


def _project_generation_usage(
    value: object,
    *,
    expected_timeout_seconds: int,
) -> dict[str, object] | None:
    """Validate and detach v2 observability; malformed telemetry returns None."""

    try:
        if type(value) is not dict or set(value) != _GENERATION_USAGE_KEYS:
            return None
        if (
            value.get("profile") != TIME_ONLY_GENERATION_PROFILE
            or value.get("enforcement") != "per_logical_turn_deadline_only"
            or value.get("retry_resume_share_turn_deadline") is not True
            or value.get("validation_revision_gets_fresh_deadline") is not True
            or type(value.get("timeout_seconds_per_logical_turn")) not in {int, float}
            or value.get("timeout_seconds_per_logical_turn") != expected_timeout_seconds
        ):
            return None

        model_calls = _bounded_count(value.get("model_calls"))
        generation_invocations = _bounded_count(value.get("generation_invocations"))
        codex_turns = _bounded_count(value.get("codex_turns"))
        telemetry_rows = _bounded_count(value.get("telemetry_rows"))
        telemetry_complete = value.get("telemetry_complete")
        raw_invocations = value.get("invocations")
        if (
            model_calls is None
            or generation_invocations != model_calls
            or codex_turns is None
            or telemetry_rows != model_calls
            or type(telemetry_complete) is not bool
            or type(raw_invocations) is not list
            or len(raw_invocations) != model_calls
            or len(raw_invocations) > _MAX_INVOCATIONS
        ):
            return None

        usage = _project_usage(value.get("usage"), delta=False)
        if usage is None:
            return None
        invocations: list[dict[str, object]] = []
        aggregate: dict[str, int | float] = {
            "model_elapsed_seconds": 0.0,
            "codex_turns": 0,
            "tool_calls": 0,
            "exec_attempts": 0,
            "total_tokens": 0,
            "uncached_tokens": 0,
        }
        total_events = 0
        for ordinal, raw_invocation in enumerate(raw_invocations, start=1):
            invocation = _project_invocation(raw_invocation, ordinal=ordinal)
            if invocation is None:
                return None
            invocations.append(invocation)
            events = invocation["tool_events"]
            assert isinstance(events, list)
            total_events += len(events)
            if total_events > _MAX_TOTAL_TOOL_EVENTS:
                return None
            if invocation["usage_delta_complete"] is True:
                delta = invocation["usage_delta"]
                assert isinstance(delta, dict)
                if not _accumulate_usage(aggregate, delta):
                    return None

        aggregate["model_elapsed_seconds"] = round(
            float(aggregate["model_elapsed_seconds"]),
            6,
        )
        if codex_turns != aggregate["codex_turns"]:
            return None
        if any(usage[key] != aggregate[key] for key in _USAGE_KEYS):
            return None
        if telemetry_complete is not all(
            invocation["complete"] is True for invocation in invocations
        ):
            return None
        return {
            "profile": TIME_ONLY_GENERATION_PROFILE,
            "enforcement": "per_logical_turn_deadline_only",
            "timeout_seconds_per_logical_turn": expected_timeout_seconds,
            "retry_resume_share_turn_deadline": True,
            "validation_revision_gets_fresh_deadline": True,
            "model_calls": model_calls,
            "generation_invocations": generation_invocations,
            "codex_turns": codex_turns,
            "telemetry_rows": telemetry_rows,
            "telemetry_complete": telemetry_complete,
            "usage": usage,
            "invocations": invocations,
        }
    except (ArithmeticError, AssertionError, KeyError, TypeError, ValueError):
        return None


def _project_invocation(
    value: object,
    *,
    ordinal: int,
) -> dict[str, object] | None:
    if type(value) is not dict:
        return None
    disposition = value.get("disposition")
    usage_delta_complete = value.get("usage_delta_complete")
    expected_keys = _INVOCATION_BASE_KEYS
    if usage_delta_complete is False:
        expected_keys |= {_USAGE_INCOMPLETE_REASON_KEY}
    if disposition == "refused":
        expected_keys |= _REFUSAL_KEYS
    if (
        set(value) != expected_keys
        or value.get("profile") != TIME_ONLY_INVOCATION_PROFILE
        or type(value.get("ordinal")) is not int
        or value.get("ordinal") != ordinal
        or type(disposition) is not str
        or disposition not in _INVOCATION_DISPOSITIONS
        or type(usage_delta_complete) is not bool
        or type(value.get("tool_events_complete")) is not bool
        or type(value.get("closure_complete")) is not bool
        or type(value.get("complete")) is not bool
    ):
        return None

    raw_delta = value.get("usage_delta")
    delta = None if raw_delta is None else _project_usage(raw_delta, delta=True)
    if raw_delta is not None and delta is None:
        return None
    if (delta is not None) is not value["usage_delta_complete"]:
        return None
    incomplete_reason: str | None = None
    if usage_delta_complete is False:
        raw_incomplete_reason = value.get(_USAGE_INCOMPLETE_REASON_KEY)
        if (
            type(raw_incomplete_reason) is not str
            or raw_incomplete_reason not in _USAGE_INCOMPLETE_REASON_CODES
        ):
            return None
        incomplete_reason = raw_incomplete_reason

    delivery = _project_delivery(value.get("delivery"))
    if delivery is None:
        return None
    raw_events = value.get("tool_events")
    if type(raw_events) is not list:
        return None
    events = _project_tool_events(raw_events, delivery=delivery)
    if events is None:
        return None
    events_complete = bool(
        delivery["complete"] is True and len(events) == int(delivery["attempted"])
    )
    if value["tool_events_complete"] is not events_complete:
        return None

    raw_closure = value.get("closure")
    if delivery["complete"] is False:
        if events or raw_closure is not None or value["closure_complete"] is not False:
            return None
        closure = None
    else:
        closure = _project_closure(
            raw_closure,
            attempted=int(delivery["attempted"]),
            events=events,
        )
        if closure is None or value["closure_complete"] is not True:
            return None
    complete = bool(delta is not None and events_complete)
    if value["complete"] is not complete:
        return None

    projection: dict[str, object] = {
        "profile": TIME_ONLY_INVOCATION_PROFILE,
        "ordinal": ordinal,
        "disposition": disposition,
        "usage_delta": delta,
        "usage_delta_complete": delta is not None,
        "delivery": delivery,
        "tool_events": events,
        "tool_events_complete": events_complete,
        "closure": closure,
        "closure_complete": closure is not None,
        "complete": complete,
    }
    if disposition == "refused":
        last_audited = value.get("last_audited_candidate_invocation_index")
        if value.get("refusal_reason_code") != "authoring_agent_refused" or (
            last_audited is not None
            and (
                type(last_audited) is not int
                or last_audited <= 0
                or last_audited > ordinal
            )
        ):
            return None
        projection["refusal_reason_code"] = "authoring_agent_refused"
        projection["last_audited_candidate_invocation_index"] = last_audited
    if incomplete_reason is not None:
        projection[_USAGE_INCOMPLETE_REASON_KEY] = incomplete_reason
    return projection


def _project_usage(value: object, *, delta: bool) -> dict[str, object] | None:
    keys = _USAGE_DELTA_KEYS if delta else _USAGE_KEYS
    if type(value) is not dict or set(value) != keys:
        return None
    elapsed = _bounded_number(value.get("model_elapsed_seconds"))
    if elapsed is None:
        return None
    result: dict[str, object] = {"model_elapsed_seconds": elapsed}
    count_names = (("codex_turns",) if delta else ()) + (
        "tool_calls",
        "exec_attempts",
        "total_tokens",
        "uncached_tokens",
    )
    for name in count_names:
        count = _bounded_count(value.get(name))
        if count is None:
            return None
        result[name] = count
    return result


def _project_delivery(value: object) -> dict[str, object] | None:
    if type(value) is not dict:
        return None
    if set(value) == {"complete"}:
        return {"complete": False} if value.get("complete") is False else None
    if set(value) != _DELIVERY_KEYS or value.get("complete") is not True:
        return None
    counts: dict[str, int] = {}
    for name in _DELIVERY_KEYS - {"complete"}:
        count = _bounded_count(value.get(name))
        if count is None:
            return None
        counts[name] = count
    if not (
        counts["attempted"] == counts["accepted"] == counts["completed"]
        and counts["rejected"] == 0
        and counts["in_flight"] == 0
        and counts["failed"] <= counts["completed"]
        and counts["response_delivery_failures"] <= counts["attempted"]
    ):
        return None
    return {
        "attempted": counts["attempted"],
        "accepted": counts["accepted"],
        "completed": counts["completed"],
        "failed": counts["failed"],
        "rejected": 0,
        "response_delivery_failures": counts["response_delivery_failures"],
        "in_flight": 0,
        "complete": True,
    }


def _project_tool_events(
    value: list[object],
    *,
    delivery: Mapping[str, object],
) -> list[dict[str, object]] | None:
    if delivery.get("complete") is False:
        return [] if not value else None
    attempted = int(delivery["attempted"])
    if len(value) != min(attempted, AUTHORING_TOOL_AUDIT_MAX_EVENTS):
        return None
    events: list[dict[str, object]] = []
    last_sequence = 0
    sampled_failed = 0
    for raw_event in value:
        if type(raw_event) is not dict or set(raw_event) not in {
            _TOOL_EVENT_KEYS,
            _TOOL_EVENT_KEYS | {_TOOL_EVENT_HEADER_NAMES_KEY},
        }:
            return None
        sequence = raw_event.get("sequence")
        if (
            type(sequence) is not int
            or sequence <= last_sequence
            or sequence > attempted
            or not valid_authoring_tool_audit_outcome(
                raw_event.get("tool_name"),
                raw_event.get("operation"),
                raw_event.get("failed"),
                raw_event.get("reason_code"),
            )
            or raw_event.get("reason_code") == "authoring_tool_budget_exhausted"
        ):
            return None
        event = {
            "sequence": sequence,
            "tool_name": raw_event["tool_name"],
            "operation": raw_event["operation"],
            "failed": raw_event["failed"],
            "reason_code": raw_event["reason_code"],
        }
        if _TOOL_EVENT_HEADER_NAMES_KEY in raw_event:
            names = raw_event.get(_TOOL_EVENT_HEADER_NAMES_KEY)
            if not valid_authoring_tool_audit_request_header_names(
                raw_event.get("tool_name"),
                raw_event.get("operation"),
                names,
            ):
                return None
            assert type(names) is list
            event[_TOOL_EVENT_HEADER_NAMES_KEY] = list(names)
        events.append(event)
        sampled_failed += int(raw_event["failed"] is True)
        last_sequence = sequence
    if attempted <= AUTHORING_TOOL_AUDIT_MAX_EVENTS and [
        event["sequence"] for event in events
    ] != list(range(1, attempted + 1)):
        return None
    if sampled_failed > int(delivery["failed"]) or (
        len(events) == attempted and sampled_failed != int(delivery["failed"])
    ):
        return None
    return events


def _project_closure(
    value: object,
    *,
    attempted: int,
    events: list[dict[str, object]],
) -> dict[str, object] | None:
    if (
        type(value) is not dict
        or set(value) != _CLOSURE_KEYS
        or value.get("profile") != AUTHORING_CLOSURE_AUDIT_PROFILE
        or value.get("lifetime_state") != "sealed"
        or value.get("state") not in {"open", "terminal_only"}
    ):
        return None
    raw_events = value.get("events")
    if type(raw_events) is not list or len(raw_events) > 1:
        return None
    projected_events: list[dict[str, object]] = []
    if raw_events:
        raw_event = raw_events[0]
        if type(raw_event) is not dict or set(raw_event) != _CLOSURE_EVENT_KEYS:
            return None
        sequence = raw_event.get("sequence")
        if (
            type(sequence) is not int
            or sequence <= 0
            or sequence > attempted
            or raw_event.get("transition") != "first_validation_succeeded"
            or value.get("state") != "terminal_only"
        ):
            return None
        sampled = next(
            (event for event in events if event["sequence"] == sequence),
            None,
        )
        if sampled is not None and not (
            sampled["tool_name"] == "validate_candidate"
            and sampled["failed"] is False
            and sampled["reason_code"] == "ok"
        ):
            return None
        projected_events.append(
            {
                "sequence": sequence,
                "transition": "first_validation_succeeded",
            }
        )
    return {
        "profile": AUTHORING_CLOSURE_AUDIT_PROFILE,
        "lifetime_state": "sealed",
        "state": value["state"],
        "events": projected_events,
    }


def _accumulate_usage(
    aggregate: dict[str, int | float],
    delta: Mapping[str, object],
) -> bool:
    next_elapsed = float(aggregate["model_elapsed_seconds"]) + float(
        delta["model_elapsed_seconds"]
    )
    if not math.isfinite(next_elapsed) or next_elapsed > _COUNTER_MAX:
        return False
    aggregate["model_elapsed_seconds"] = next_elapsed
    for name in (
        "codex_turns",
        "tool_calls",
        "exec_attempts",
        "total_tokens",
        "uncached_tokens",
    ):
        next_value = int(aggregate[name]) + int(delta[name])
        if next_value > _COUNTER_MAX:
            return False
        aggregate[name] = next_value
    return True


def _bounded_count(value: object) -> int | None:
    if type(value) is not int or value < 0 or value > _COUNTER_MAX:
        return None
    return value


def _bounded_number(value: object) -> float | None:
    if type(value) not in {int, float}:
        return None
    parsed = float(value)
    if not math.isfinite(parsed) or parsed < 0 or parsed > _COUNTER_MAX:
        return None
    return round(max(0.0, parsed), 6)


def _object_without_duplicate_keys(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> object:
    raise ValueError("non-finite JSON number")


def _parse_finite_json_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("non-finite JSON number")
    return value


def _read_stable_plain_file(path: Path, *, max_bytes: int) -> bytes:
    return _read_stable_plain_file_record(path, max_bytes=max_bytes).payload


def _read_stable_plain_file_record(
    path: Path,
    *,
    max_bytes: int,
) -> _StablePlainFile:
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise SafeReportProjectionError(
            "safe report projection is unavailable"
        ) from None
    try:
        try:
            before = os.fstat(descriptor)
        except OSError:
            raise SafeReportProjectionError(
                "safe report projection is unavailable"
            ) from None
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_size < 0
            or before.st_size > max_bytes
            or before.st_nlink != 1
        ):
            raise SafeReportProjectionError("safe report projection is unavailable")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining > 0:
            try:
                chunk = os.read(descriptor, min(1024 * 1024, remaining))
            except OSError:
                raise SafeReportProjectionError(
                    "safe report projection is unavailable"
                ) from None
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        payload = b"".join(chunks)
        try:
            after = os.fstat(descriptor)
        except OSError:
            raise SafeReportProjectionError(
                "safe report projection is unavailable"
            ) from None
        if len(payload) > max_bytes or _stat_fingerprint(after) != _stat_fingerprint(
            before
        ):
            raise SafeReportProjectionError("safe report projection is unavailable")
        try:
            visible = path.lstat()
        except OSError:
            raise SafeReportProjectionError(
                "safe report projection is unavailable"
            ) from None
        if (visible.st_dev, visible.st_ino) != (
            before.st_dev,
            before.st_ino,
        ) or _stat_fingerprint(visible) != _stat_fingerprint(before):
            raise SafeReportProjectionError("safe report projection is unavailable")
        return _StablePlainFile(
            payload=payload,
            fingerprint=_stat_fingerprint(before),
        )
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass


def _stat_fingerprint(value: os.stat_result) -> tuple[int, ...]:
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_size,
        value.st_nlink,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


__all__ = [
    "REAL_GENERATION_REPORT_PROFILE",
    "SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE",
    "SAFE_REPORT_PROJECTION_PROFILE",
    "SafeReportProjectionError",
    "load_and_project_finalized_real_generation_report",
    "load_and_project_real_generation_report",
    "project_finalized_real_generation_report",
    "project_real_generation_report",
]
