from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import subprocess
from typing import Callable

import pytest

from scripts import project_site_ai_report
from webarchiver.site_ai import safe_report_projection as projection_module
from webarchiver.site_ai.safe_report_projection import (
    REAL_GENERATION_REPORT_PROFILE,
    SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE,
    SAFE_REPORT_PROJECTION_PROFILE,
    SafeReportProjectionError,
    load_and_project_finalized_real_generation_report,
    load_and_project_real_generation_report,
    project_finalized_real_generation_report,
    project_real_generation_report,
)
from webarchiver.site_ai.resolver_boundary import (
    RESOLVER_CLEANUP_PROFILE,
    RESOLVER_CONFIG_GENERATION_PROFILE,
    RESOLVER_OBSERVATION_PROFILE,
    safe_resolver_config_generation_sha256,
)

ROUND = "r107-safe"
MODEL = "gpt-5.6-terra"
EFFORT = "max"
TIMEOUT = 5_400
SECRET_PROMPT = "PRIVATE_PROMPT_TEXT"
SECRET_PATH = "/private/evaluation/candidate/router.py"
SECRET_URL = "https://private.invalid/secret"
SECRET_SESSION = "PRIVATE_SESSION_BINDING"
SECRET_DIGEST = "d" * 64


def _resolver_config_generation() -> dict[str, object]:
    return {
        "status": "ready",
        "profile": RESOLVER_CONFIG_GENERATION_PROFILE,
        "implementation_sha256": "1" * 64,
        "binary_sha256": "2" * 64,
        "package_version": "0.0-test",
        "config_sha256": "3" * 64,
        "resolv_sha256": "4" * 64,
        "cache_enabled": False,
        "monitoring_enabled": False,
        "proxy_argument_exposed": False,
        "proxy_log_enabled": False,
        "application_dns_only": True,
        "connection_level_ssrf_closed": False,
        "proxy_secondary_resolution_pinned": False,
    }


def _resolver_observation(
    config: dict[str, object],
) -> dict[str, object]:
    config_sha256 = safe_resolver_config_generation_sha256(config)
    assert config_sha256 is not None
    return {
        "status": "ready",
        "profile": RESOLVER_OBSERVATION_PROFILE,
        "config_generation_sha256": config_sha256,
        "activation_id_sha256": "5" * 64,
        "fresh_daemon_observed": True,
        "service_active_observed": True,
        "main_pid_observed": True,
        "cgroup_membership_observed": True,
        "environment_file_absent_observed": True,
        "direct_dns_answer_observed": True,
        "mount_namespace_private_observed": True,
        "resolv_conf_read_only_observed": True,
        "getaddrinfo_observed": True,
        "application_dns_only": True,
        "connection_level_ssrf_closed": False,
        "proxy_secondary_resolution_pinned": False,
    }


def _resolver_cleanup() -> dict[str, object]:
    return {
        "status": "ready",
        "profile": RESOLVER_CLEANUP_PROFILE,
        "unit_absent": True,
        "main_pid_absent": True,
        "cgroup_processes_absent": True,
        "runtime_root_absent": True,
    }


def _generation_usage() -> dict[str, object]:
    invocation = {
        "profile": "webarchiver-site-ai-time-only-invocation-observability-v2",
        "ordinal": 1,
        "disposition": "ready",
        "usage_delta": {
            "model_elapsed_seconds": 1.0,
            "codex_turns": 1,
            "tool_calls": 2,
            "exec_attempts": 1,
            "total_tokens": 1_000,
            "uncached_tokens": 100,
        },
        "usage_delta_complete": True,
        "delivery": {
            "attempted": 1,
            "accepted": 1,
            "completed": 1,
            "failed": 0,
            "rejected": 0,
            "response_delivery_failures": 0,
            "in_flight": 0,
            "complete": True,
        },
        "tool_events": [
            {
                "sequence": 1,
                "tool_name": "validate_candidate",
                "operation": "generic",
                "failed": False,
                "reason_code": "ok",
            }
        ],
        "tool_events_complete": True,
        "closure": {
            "profile": "webarchiver-authoring-closure-audit-v2",
            "lifetime_state": "sealed",
            "state": "terminal_only",
            "events": [
                {
                    "sequence": 1,
                    "transition": "first_validation_succeeded",
                }
            ],
        },
        "closure_complete": True,
        "complete": True,
    }
    return {
        "profile": "webarchiver-site-ai-time-only-generation-v3",
        "enforcement": "per_logical_turn_deadline_only",
        "timeout_seconds_per_logical_turn": float(TIMEOUT),
        "retry_resume_share_turn_deadline": True,
        "validation_revision_gets_fresh_deadline": True,
        "model_calls": 1,
        "generation_invocations": 1,
        "codex_turns": 1,
        "telemetry_rows": 1,
        "telemetry_complete": True,
        "usage": {
            "model_elapsed_seconds": 1.0,
            "tool_calls": 2,
            "exec_attempts": 1,
            "total_tokens": 1_000,
            "uncached_tokens": 100,
        },
        "invocations": [invocation],
    }


def _report() -> dict[str, object]:
    usage = _generation_usage()
    resolver_config = _resolver_config_generation()
    return {
        "profile": REAL_GENERATION_REPORT_PROFILE,
        "round": ROUND,
        "mode": "run",
        "model": MODEL,
        "reasoning_effort": EFFORT,
        "harness_sha256": SECRET_DIGEST,
        "generation_budget_profile": "time_only",
        "requested_limits": {"timeout_seconds": TIMEOUT},
        "started_at": "2026-08-11T10:00:00+00:00",
        "finished_at": "2026-08-11T10:00:02+00:00",
        "elapsed_seconds": 2.0,
        "uses_real_llm": True,
        "status": "complete",
        "candidate_outcome": "awaiting_review",
        "message": SECRET_PROMPT,
        "failure_diagnostics": [{"message": SECRET_URL}],
        "invocation_trace": [{"target": SECRET_PATH}],
        "database_before": {"samples": [SECRET_SESSION]},
        "database_after": {"samples": [SECRET_URL]},
        "new_tables": [SECRET_PATH],
        "generation_usage": usage,
        "workflow": {
            "status": "awaiting_review",
            "host_validation_retries": 0,
            "job": {
                "candidate_digest": SECRET_DIGEST,
                "message": SECRET_PROMPT,
            },
            "candidate": {
                "digest": SECRET_DIGEST,
                "files": [SECRET_PATH],
                "target_url": SECRET_URL,
            },
            "generation_usage": deepcopy(usage),
        },
        "sections": {
            "preflight_receipt": {
                "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
                "status": "ready",
                "binding": "verified",
                "preflight_round": "r116-preflight",
                "report_sha256": "b" * 64,
                "harness_sha256": SECRET_DIGEST,
            },
            "database_cleanup": {
                "profile": "webarchiver-site-ai-database-cleanup-v1",
                "status": "ready",
                "database_absent": True,
                "roles_absent": True,
                "verified_role_count": 4,
            },
            "resolver_config_generation": resolver_config,
            "resolver_observation": _resolver_observation(resolver_config),
            "resolver_cleanup": _resolver_cleanup(),
            "candidate_knowledge_review": {
                "status": "ready",
                "content": SECRET_PROMPT,
            },
            "approved_knowledge": {
                "status": "ready",
                "path": SECRET_PATH,
            },
        },
        "unknown_raw": {
            "prompt": SECRET_PROMPT,
            "url": SECRET_URL,
            "session": SECRET_SESSION,
        },
    }


def _failed_report(
    *,
    phase: str = "provider_turn",
    action: str = "transport_error",
) -> dict[str, object]:
    document = _report()
    document["status"] = "failed"
    document["candidate_outcome"] = "failed_no_candidate"
    document["generation_failure"] = {
        "profile": "webarchiver-site-ai-generation-failure-v1",
        "phase": phase,
        "action": action,
    }
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    workflow["status"] = "failed"
    return document


def _pre_admission_failure_report() -> dict[str, object]:
    document = _report()
    document.update(
        {
            "uses_real_llm": False,
            "status": "failed",
            "candidate_outcome": "failed_no_candidate",
            "error_kind": "RuntimeError",
            "message": SECRET_PROMPT,
            "failure_diagnostics": [{"message": SECRET_URL}],
            "invocation_trace": [{"target": SECRET_PATH}],
        }
    )
    document.pop("workflow")
    document.pop("generation_usage")
    sections = document["sections"]
    assert isinstance(sections, dict)
    sections["preflight_receipt"] = {
        "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
        "status": "ready",
        "binding": "verified",
        "preflight_round": SECRET_SESSION,
        "report_sha256": SECRET_DIGEST,
        "harness_sha256": SECRET_DIGEST,
    }
    return document


def _project(document: object) -> dict[str, object]:
    return project_real_generation_report(
        document,
        expected_round=ROUND,
        expected_model=MODEL,
        expected_effort=EFFORT,
        expected_timeout_seconds=TIMEOUT,
    )


def _project_finalized(document: object) -> dict[str, object]:
    return project_finalized_real_generation_report(
        document,
        expected_round=ROUND,
        expected_model=MODEL,
        expected_effort=EFFORT,
        expected_timeout_seconds=TIMEOUT,
    )


def _write_report(path: Path, document: object) -> Path:
    path.write_text(
        json.dumps(document, ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )
    return path


def _usage_copies(document: dict[str, object]) -> tuple[dict[str, object], ...]:
    top = document["generation_usage"]
    workflow = document["workflow"]
    assert isinstance(top, dict)
    assert isinstance(workflow, dict)
    nested = workflow["generation_usage"]
    assert isinstance(nested, dict)
    return top, nested


def test_projection_emits_only_fixed_detached_fields() -> None:
    document = _report()
    projected = _project(document)

    assert set(projected) == {
        "profile",
        "run",
        "workflow",
        "database_cleanup",
        "resolver_config_generation",
        "resolver_observation",
        "resolver_cleanup",
        "generation_usage_status",
        "generation_usage",
    }
    assert projected["profile"] == SAFE_REPORT_PROJECTION_PROFILE
    assert set(projected["run"]) == {
        "report_profile",
        "round",
        "mode",
        "model",
        "reasoning_effort",
        "generation_budget_profile",
        "requested_limits",
        "uses_real_llm",
        "status",
        "candidate_outcome",
        "started_at",
        "finished_at",
        "elapsed_seconds",
    }
    assert projected["workflow"] == {
        "status": "awaiting_review",
        "host_validation_retries": 0,
    }
    assert projected["generation_usage_status"] == "valid"
    rendered = json.dumps(projected, ensure_ascii=False, sort_keys=True)
    for forbidden in (
        SECRET_PROMPT,
        SECRET_PATH,
        SECRET_URL,
        SECRET_SESSION,
        SECRET_DIGEST,
        "harness_sha256",
        "database_before",
        "database_after",
        "failure_diagnostics",
        "candidate_knowledge_review",
        "approved_knowledge",
        "ledger_id",
        "usage_binding",
    ):
        assert forbidden not in rendered

    projected["workflow"]["status"] = "mutated"
    projected["generation_usage"]["invocations"].clear()
    assert document["workflow"]["status"] == "awaiting_review"
    assert len(document["generation_usage"]["invocations"]) == 1


def test_finalized_dispatcher_preserves_admitted_projection_exactly() -> None:
    document = _report()

    assert _project_finalized(document) == _project(document)


def test_projection_detaches_bound_resolver_evidence_without_host_identity() -> None:
    document = _report()

    projected = _project(document)

    assert projected["resolver_config_generation"] == (
        document["sections"]["resolver_config_generation"]
    )
    assert projected["resolver_observation"] == (
        document["sections"]["resolver_observation"]
    )
    assert projected["resolver_cleanup"] == _resolver_cleanup()
    assert projected["resolver_config_generation"] is not (
        document["sections"]["resolver_config_generation"]
    )
    assert projected["resolver_observation"] is not (
        document["sections"]["resolver_observation"]
    )
    rendered = json.dumps(projected, sort_keys=True)
    for forbidden in (
        "unit_name",
        "MainPID",
        "ControlGroup",
        "/run/",
        "/proc/",
    ):
        assert forbidden not in rendered


@pytest.mark.parametrize(
    ("section_name", "mutation"),
    (
        ("resolver_config_generation", "missing"),
        ("resolver_config_generation", "extra"),
        ("resolver_config_generation", "wrong_type"),
        ("resolver_observation", "missing"),
        ("resolver_observation", "extra"),
        ("resolver_observation", "wrong_type"),
        ("resolver_cleanup", "missing"),
        ("resolver_cleanup", "extra"),
        ("resolver_cleanup", "wrong_type"),
        ("resolver_cleanup", "partial"),
    ),
)
def test_projection_rejects_malformed_resolver_evidence(
    section_name: str,
    mutation: str,
) -> None:
    document = _report()
    sections = document["sections"]
    assert isinstance(sections, dict)
    if mutation == "missing":
        sections.pop(section_name)
    else:
        value = sections[section_name]
        assert isinstance(value, dict)
        if mutation == "extra":
            value["unit"] = "/run/systemd/private"
        elif mutation == "wrong_type":
            value["status"] = True
        else:
            value["main_pid_absent"] = False
            value["status"] = "failed"

    with pytest.raises(SafeReportProjectionError):
        _project(document)


def test_projection_binds_resolver_observation_to_exact_config_generation() -> None:
    document = _report()
    sections = document["sections"]
    assert isinstance(sections, dict)
    observation = sections["resolver_observation"]
    assert isinstance(observation, dict)
    observation["config_generation_sha256"] = "f" * 64

    with pytest.raises(SafeReportProjectionError):
        _project(document)


def test_projection_rejects_ready_resolver_cleanup_failure_marker() -> None:
    for document, project in (
        (_failed_report(), _project),
        (_pre_admission_failure_report(), _project_finalized),
    ):
        document["error_kind"] = "ResolverCleanupFailure"
        with pytest.raises(SafeReportProjectionError):
            project(document)


def test_resolver_projection_validation_performs_no_host_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    document = _report()
    calls: list[str] = []
    original_open = projection_module.os.open
    original_stat = projection_module.os.stat
    original_read = projection_module.os.read

    def watched(name: str, delegate: Callable[..., object]) -> Callable[..., object]:
        def wrapper(*args: object, **kwargs: object) -> object:
            calls.append(name)
            return delegate(*args, **kwargs)

        return wrapper

    with monkeypatch.context() as patch:
        patch.setattr(projection_module.os, "open", watched("open", original_open))
        patch.setattr(projection_module.os, "stat", watched("stat", original_stat))
        patch.setattr(projection_module.os, "read", watched("read", original_read))
        projected = _project(document)

    assert projected["resolver_cleanup"] == _resolver_cleanup()
    assert calls == []


@pytest.mark.parametrize(
    ("phase", "action"),
    (
        ("provider_turn", "provider_stall"),
        ("provider_turn", "timeout"),
        ("provider_turn", "transport_error"),
        ("finish_validation", "invalid_control_envelope"),
        ("finish_validation", "invalid_session_identity"),
        ("post_generation", "host_integrity_error"),
        ("unknown", "budget_exhausted"),
        ("unknown", "unknown"),
    ),
)
def test_failed_admitted_projection_emits_fixed_generation_failure(
    phase: str,
    action: str,
) -> None:
    document = _failed_report(phase=phase, action=action)

    projected = _project(document)

    assert projected["failure"] == {
        "phase": phase,
        "classification": action,
    }
    rendered = json.dumps(projected, sort_keys=True)
    for forbidden in (
        SECRET_PROMPT,
        SECRET_PATH,
        SECRET_URL,
        SECRET_SESSION,
        SECRET_DIGEST,
        "generation_failure",
        "error_kind",
    ):
        assert forbidden not in rendered


def test_failed_admitted_projection_accepts_bounded_leakage_visibility_marker() -> None:
    document = _failed_report(action="model_visible_leakage")
    generation_failure = document["generation_failure"]
    assert isinstance(generation_failure, dict)
    generation_failure["visibility_phase"] = "terminal_rollout"

    projected = _project(document)

    assert projected["failure"] == {
        "phase": "provider_turn",
        "classification": "model_visible_leakage",
    }
    assert "terminal_rollout" not in json.dumps(projected, sort_keys=True)


def test_complete_projection_does_not_access_failure_values() -> None:
    class HostileFailure:
        def __eq__(self, _other: object) -> bool:
            pytest.fail("complete projection compared a failure value")

        def __iter__(self):
            pytest.fail("complete projection iterated a failure value")

        def __repr__(self) -> str:
            pytest.fail("complete projection rendered a failure value")

        def __str__(self) -> str:
            pytest.fail("complete projection stringified a failure value")

    document = _report()
    document["generation_failure"] = HostileFailure()
    document["error_kind"] = HostileFailure()

    projected = _project(document)

    assert "failure" not in projected


@pytest.mark.parametrize(
    "candidate_outcome",
    ("refused_no_candidate", "refused_with_audited_draft"),
)
def test_complete_refusal_projection_does_not_access_failure_values(
    candidate_outcome: str,
) -> None:
    class HostileFailure:
        def __eq__(self, _other: object) -> bool:
            pytest.fail("complete refusal compared a failure value")

        def __iter__(self):
            pytest.fail("complete refusal iterated a failure value")

        def __repr__(self) -> str:
            pytest.fail("complete refusal rendered a failure value")

    document = _report()
    document["candidate_outcome"] = candidate_outcome
    document["generation_failure"] = HostileFailure()
    document["error_kind"] = HostileFailure()
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    workflow["status"] = "refused"

    projected = _project(document)

    assert projected["run"]["candidate_outcome"] == candidate_outcome
    assert "failure" not in projected


@pytest.mark.parametrize(
    "candidate_outcome",
    ("failed_no_candidate", "failed_with_audited_draft"),
)
def test_complete_projection_rejects_failed_candidate_outcome(
    candidate_outcome: str,
) -> None:
    document = _report()
    document["candidate_outcome"] = candidate_outcome
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    workflow["status"] = "failed"

    with pytest.raises(SafeReportProjectionError):
        _project(document)


def test_failed_admitted_projection_rebuilds_without_touching_raw_secrets() -> None:
    class HostileValue:
        def __eq__(self, _other: object) -> bool:
            pytest.fail("failure projection compared an unrelated value")

        def __iter__(self):
            pytest.fail("failure projection iterated an unrelated value")

        def __repr__(self) -> str:
            pytest.fail("failure projection rendered an unrelated value")

        def __str__(self) -> str:
            pytest.fail("failure projection stringified an unrelated value")

    document = _failed_report()
    document["message"] = HostileValue()
    document["failure_diagnostics"] = HostileValue()
    document["invocation_trace"] = HostileValue()

    assert _project(document)["failure"] == {
        "phase": "provider_turn",
        "classification": "transport_error",
    }


@pytest.mark.parametrize(
    "mutation",
    (
        "not_mapping",
        "extra_key",
        "missing_key",
        "wrong_profile",
        "bad_phase",
        "bad_action",
        "visibility_without_leakage",
        "bad_visibility",
        "str_subclass",
    ),
)
def test_malformed_generation_failure_fails_closed(mutation: str) -> None:
    document = _failed_report()
    failure = document["generation_failure"]
    assert isinstance(failure, dict)
    if mutation == "not_mapping":
        document["generation_failure"] = [SECRET_PROMPT]
    elif mutation == "extra_key":
        failure["message"] = SECRET_PROMPT
    elif mutation == "missing_key":
        failure.pop("action")
    elif mutation == "wrong_profile":
        failure["profile"] = SECRET_SESSION
    elif mutation == "bad_phase":
        failure["phase"] = SECRET_PATH
    elif mutation == "bad_action":
        failure["action"] = SECRET_URL
    elif mutation == "visibility_without_leakage":
        failure["visibility_phase"] = "attempt"
    elif mutation == "bad_visibility":
        failure["action"] = "model_visible_leakage"
        failure["visibility_phase"] = SECRET_SESSION
    elif mutation == "str_subclass":

        class StringSpoof(str):
            def __eq__(self, _other: object) -> bool:
                pytest.fail("generation failure compared a string subclass")

            def __hash__(self) -> int:
                pytest.fail("generation failure hashed a string subclass")

        failure["action"] = StringSpoof("transport_error")

    with pytest.raises(SafeReportProjectionError):
        _project(document)


def test_failed_admitted_projection_uses_unclassified_legacy_fallback() -> None:
    document = _failed_report()
    document.pop("generation_failure")
    document["error_kind"] = SECRET_SESSION

    assert _project(document)["failure"] == {
        "phase": "unknown",
        "classification": "unclassified_failure",
    }


@pytest.mark.parametrize(
    "classification",
    (
        "validation_no_progress",
        "validation_revision_stopped",
        "dynamic_candidate_failure",
        "workflow_infrastructure",
        "unknown",
    ),
)
def test_failed_admitted_projection_emits_fixed_workflow_failure(
    classification: str,
) -> None:
    document = _failed_report()
    document.pop("generation_failure")
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    workflow["workflow_failure"] = {
        "profile": "webarchiver-site-ai-workflow-failure-v1",
        "classification": classification,
    }

    assert _project(document)["failure"] == {
        "phase": "workflow_validation",
        "classification": classification,
    }


@pytest.mark.parametrize(
    "mutation",
    ("not_mapping", "extra", "bad_profile", "bad_classification", "str_subclass"),
)
def test_malformed_workflow_failure_fails_closed(mutation: str) -> None:
    document = _failed_report()
    document.pop("generation_failure")
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    failure: object = {
        "profile": "webarchiver-site-ai-workflow-failure-v1",
        "classification": "validation_no_progress",
    }
    workflow["workflow_failure"] = failure
    assert isinstance(failure, dict)
    if mutation == "not_mapping":
        workflow["workflow_failure"] = SECRET_PROMPT
    elif mutation == "extra":
        failure["message"] = SECRET_PROMPT
    elif mutation == "bad_profile":
        failure["profile"] = SECRET_SESSION
    elif mutation == "bad_classification":
        failure["classification"] = SECRET_URL
    elif mutation == "str_subclass":

        class StringSpoof(str):
            def __eq__(self, _other: object) -> bool:
                pytest.fail("workflow failure compared a string subclass")

            def __hash__(self) -> int:
                pytest.fail("workflow failure hashed a string subclass")

        failure["classification"] = StringSpoof("validation_no_progress")

    with pytest.raises(SafeReportProjectionError):
        _project(document)


@pytest.mark.parametrize(
    ("error_kind", "expected"),
    (
        (
            "ReportFinalizationFailure",
            {"phase": "finalization", "classification": "report_finalization_failure"},
        ),
        (
            "AgentRunExportFailure",
            {"phase": "finalization", "classification": "report_finalization_failure"},
        ),
    ),
)
def test_failed_admitted_projection_maps_fixed_finalization_kinds(
    error_kind: str,
    expected: dict[str, str],
) -> None:
    document = _failed_report()
    document["error_kind"] = error_kind

    assert _project(document)["failure"] == expected


def test_failed_admitted_projection_requires_canonical_database_cleanup_kind() -> None:
    document = _failed_report()
    document["error_kind"] = "DatabaseCleanupFailure"
    cleanup = document["sections"]["database_cleanup"]
    cleanup.update(
        {
            "status": "failed",
            "database_absent": False,
            "roles_absent": False,
            "verified_role_count": 0,
        }
    )

    assert _project(document)["failure"] == {
        "phase": "finalization",
        "classification": "database_cleanup_failure",
    }

    document["error_kind"] = "RuntimeError"
    with pytest.raises(SafeReportProjectionError):
        _project(document)


def test_failed_admitted_projection_requires_reference_failure_marker() -> None:
    document = _failed_report()
    document["error_kind"] = "ReferenceSnapshotAttestationFailed"
    sections = document["sections"]
    assert isinstance(sections, dict)
    sections["reference"] = {
        "status": "ready",
        "profile": "webarchiver-site-ai-real-generation-source-v1",
        "file_count": 1,
        "bytes": 1,
        "aggregate_sha256": SECRET_DIGEST,
        "model_binding": "failed",
        "model_binding_error_kind": "ReferenceSnapshotAttestationFailed",
    }

    assert _project(document)["failure"] == {
        "phase": "post_generation",
        "classification": "reference_attestation_failure",
    }

    reference = sections["reference"]
    assert isinstance(reference, dict)
    reference["model_binding_error_kind"] = SECRET_SESSION
    with pytest.raises(SafeReportProjectionError):
        _project(document)


def test_projection_emits_fixed_pre_admission_failure_without_raw_values() -> None:
    document = _pre_admission_failure_report()

    projected = _project_finalized(document)

    assert projected == {
        "profile": SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE,
        "run": {
            "report_profile": REAL_GENERATION_REPORT_PROFILE,
            "round": ROUND,
            "mode": "run",
            "model": MODEL,
            "reasoning_effort": EFFORT,
            "generation_budget_profile": "time_only",
            "requested_limits": {"timeout_seconds": TIMEOUT},
            "uses_real_llm": False,
            "status": "failed",
            "candidate_outcome": "failed_no_candidate",
            "finalized": True,
        },
        "failure": {
            "phase": "pre_admission",
            "classification": "host_failure",
        },
        "database_cleanup": {
            "profile": "webarchiver-site-ai-database-cleanup-v1",
            "status": "ready",
            "database_absent": True,
            "roles_absent": True,
            "verified_role_count": 4,
        },
        "resolver_config_generation": _resolver_config_generation(),
        "resolver_observation": _resolver_observation(
            _resolver_config_generation()
        ),
        "resolver_cleanup": _resolver_cleanup(),
    }
    rendered = json.dumps(projected, ensure_ascii=False, sort_keys=True)
    for forbidden in (
        SECRET_PROMPT,
        SECRET_PATH,
        SECRET_URL,
        SECRET_SESSION,
        SECRET_DIGEST,
        "error_kind",
        "failure_diagnostics",
        "invocation_trace",
        "preflight_round",
        "report_sha256",
        "harness_sha256",
        "sections",
    ):
        assert forbidden not in rendered


def test_admitted_only_projection_still_rejects_pre_admission_report() -> None:
    with pytest.raises(SafeReportProjectionError):
        _project(_pre_admission_failure_report())


@pytest.mark.parametrize(
    "mutation",
    ("missing", "pending", "failed", "malformed", "same_round", "wrong_harness"),
)
def test_admitted_projection_requires_verified_preflight_receipt(mutation: str) -> None:
    document = _report()
    sections = document["sections"]
    assert isinstance(sections, dict)
    if mutation == "missing":
        sections.pop("preflight_receipt")
    else:
        receipt = sections["preflight_receipt"]
        assert isinstance(receipt, dict)
        if mutation == "pending":
            receipt["status"], receipt["binding"] = "pending", "pending"
        elif mutation == "failed":
            receipt["status"], receipt["binding"] = "failed", "failed"
        elif mutation == "malformed":
            receipt["report_sha256"] = "invalid"
        elif mutation == "same_round":
            receipt["preflight_round"] = ROUND
        elif mutation == "wrong_harness":
            receipt["harness_sha256"] = "c" * 64

    with pytest.raises(SafeReportProjectionError):
        _project(document)


def test_pre_admission_projection_never_touches_forbidden_values() -> None:
    class ForbiddenValue:
        def __eq__(self, _other: object) -> bool:
            pytest.fail("pre-admission projection compared a forbidden value")

        def __iter__(self):
            pytest.fail("pre-admission projection iterated a forbidden value")

        def __repr__(self) -> str:
            pytest.fail("pre-admission projection rendered a forbidden value")

    document = _pre_admission_failure_report()
    sections = document["sections"]
    assert isinstance(sections, dict)
    receipt = sections["preflight_receipt"]
    assert isinstance(receipt, dict)
    document["message"] = ForbiddenValue()
    document["failure_diagnostics"] = ForbiddenValue()
    document["invocation_trace"] = ForbiddenValue()
    document["candidate"] = ForbiddenValue()
    sections["approved_knowledge"] = ForbiddenValue()
    sections["candidate_knowledge_review"] = ForbiddenValue()
    receipt["preflight_round"] = ForbiddenValue()
    receipt["report_sha256"] = ForbiddenValue()
    receipt["harness_sha256"] = ForbiddenValue()

    projected = _project_finalized(document)

    assert projected["failure"] == {
        "phase": "pre_admission",
        "classification": "host_failure",
    }


@pytest.mark.parametrize(
    "model_evidence_key",
    (
        "workflow",
        "generation_usage",
        "round_budget",
        "generation_metrics",
        "authoring_tool_usage",
        "authoring_tool_audit",
    ),
)
def test_pre_admission_projection_rejects_model_evidence_without_touching_value(
    model_evidence_key: str,
) -> None:
    class ForbiddenValue:
        def __eq__(self, _other: object) -> bool:
            pytest.fail("pre-admission projection compared model evidence")

        def __iter__(self):
            pytest.fail("pre-admission projection iterated model evidence")

        def __repr__(self) -> str:
            pytest.fail("pre-admission projection rendered model evidence")

    document = _pre_admission_failure_report()
    document[model_evidence_key] = ForbiddenValue()

    with pytest.raises(SafeReportProjectionError):
        _project_finalized(document)


@pytest.mark.parametrize(
    "path",
    (
        ("sections", "preflight_receipt", "profile"),
        ("sections", "preflight_receipt", "status"),
        ("sections", "preflight_receipt", "binding"),
        ("sections", "database_cleanup", "profile"),
        ("sections", "database_cleanup", "status"),
    ),
)
def test_pre_admission_projection_rejects_string_enum_spoofs_without_comparison(
    path: tuple[str, ...],
) -> None:
    class StringEnumSpoof(str):
        def __eq__(self, _other: object) -> bool:
            pytest.fail("pre-admission projection compared a string enum spoof")

        def __hash__(self) -> int:
            pytest.fail("pre-admission projection hashed a string enum spoof")

    document = _pre_admission_failure_report()
    target = document
    for key in path[:-1]:
        nested = target[key]
        assert isinstance(nested, dict)
        target = nested
    key = path[-1]
    raw = target[key]
    assert isinstance(raw, str)
    target[key] = StringEnumSpoof(raw)

    with pytest.raises(SafeReportProjectionError):
        _project_finalized(document)


@pytest.mark.parametrize(
    ("status", "error_kind", "cleanup_status", "receipt_state", "expected"),
    (
        (
            "failed",
            "RuntimeError",
            "ready",
            "pending",
            {"phase": "pre_admission", "classification": "host_failure"},
        ),
        (
            "failed",
            "RuntimeError",
            "ready",
            "failed",
            {"phase": "admission_gate", "classification": "preflight_binding_failure"},
        ),
        (
            "not_ready",
            None,
            "ready",
            "ready",
            {"phase": "admission_gate", "classification": "readiness_failure"},
        ),
        (
            "failed",
            "ReportFinalizationFailure",
            "ready",
            "ready",
            {"phase": "finalization", "classification": "report_finalization_failure"},
        ),
        (
            "failed",
            "AgentRunExportFailure",
            "ready",
            "ready",
            {"phase": "finalization", "classification": "report_finalization_failure"},
        ),
        (
            "failed",
            "DatabaseCleanupFailure",
            "failed",
            "ready",
            {"phase": "finalization", "classification": "database_cleanup_failure"},
        ),
    ),
)
def test_pre_admission_failure_classification_is_low_cardinality(
    status: str,
    error_kind: str | None,
    cleanup_status: str,
    receipt_state: str,
    expected: dict[str, str],
) -> None:
    document = _pre_admission_failure_report()
    document["status"] = status
    if error_kind is None:
        document.pop("error_kind", None)
    else:
        document["error_kind"] = error_kind
    sections = document["sections"]
    assert isinstance(sections, dict)
    receipt = sections["preflight_receipt"]
    assert isinstance(receipt, dict)
    if receipt_state == "pending":
        receipt["status"] = "pending"
        receipt["binding"] = "pending"
    elif receipt_state == "failed":
        receipt["status"] = "failed"
        receipt["binding"] = "failed"
    if cleanup_status == "failed":
        cleanup = sections["database_cleanup"]
        assert isinstance(cleanup, dict)
        cleanup.update(
            {
                "status": "failed",
                "database_absent": False,
                "roles_absent": False,
                "verified_role_count": 0,
            }
        )

    assert _project_finalized(document)["failure"] == expected


@pytest.mark.parametrize(
    "mutation",
    (
        "complete",
        "ready",
        "wrong_outcome",
        "workflow",
        "generation_usage",
        "round_budget",
        "reference_attested",
        "missing_receipt",
        "extra_receipt_key",
        "not_ready_error",
        "not_ready_pending_receipt",
        "not_ready_failed_cleanup",
        "failed_cleanup_wrong_error",
        "database_error_ready_cleanup",
        "malformed_receipt",
        "pending_verified_receipt",
        "ready_pending_receipt",
        "failed_verified_receipt",
        "non_string_error",
        "oversized_error",
    ),
)
def test_pre_admission_projection_rejects_incoherent_reports(mutation: str) -> None:
    document = _pre_admission_failure_report()
    sections = document["sections"]
    assert isinstance(sections, dict)
    cleanup = sections["database_cleanup"]
    assert isinstance(cleanup, dict)
    if mutation in {"complete", "ready"}:
        document["status"] = mutation
    elif mutation == "wrong_outcome":
        document["candidate_outcome"] = "refused_no_candidate"
    elif mutation == "workflow":
        document["workflow"] = {"status": "failed"}
    elif mutation == "generation_usage":
        document["generation_usage"] = {}
    elif mutation == "round_budget":
        document["round_budget"] = {}
    elif mutation == "reference_attested":
        sections["reference"] = {"model_binding": "not_attested"}
    elif mutation == "missing_receipt":
        sections.pop("preflight_receipt")
    elif mutation == "extra_receipt_key":
        receipt = sections["preflight_receipt"]
        assert isinstance(receipt, dict)
        receipt["raw"] = SECRET_PROMPT
    elif mutation == "not_ready_error":
        document["status"] = "not_ready"
    elif mutation == "not_ready_pending_receipt":
        document["status"] = "not_ready"
        document.pop("error_kind")
        receipt = sections["preflight_receipt"]
        assert isinstance(receipt, dict)
        receipt["status"] = "pending"
        receipt["binding"] = "pending"
    elif mutation == "not_ready_failed_cleanup":
        document["status"] = "not_ready"
        document.pop("error_kind")
        cleanup.update(
            {
                "status": "failed",
                "database_absent": False,
                "roles_absent": False,
                "verified_role_count": 0,
            }
        )
    elif mutation == "failed_cleanup_wrong_error":
        cleanup.update(
            {
                "status": "failed",
                "database_absent": False,
                "roles_absent": False,
                "verified_role_count": 0,
            }
        )
    elif mutation == "database_error_ready_cleanup":
        document["error_kind"] = "DatabaseCleanupFailure"
    elif mutation == "malformed_receipt":
        receipt = sections["preflight_receipt"]
        assert isinstance(receipt, dict)
        receipt["binding"] = "verified"
        receipt["status"] = "failed"
    elif mutation in {
        "pending_verified_receipt",
        "ready_pending_receipt",
        "failed_verified_receipt",
    }:
        receipt = sections["preflight_receipt"]
        assert isinstance(receipt, dict)
        receipt["status"], receipt["binding"] = {
            "pending_verified_receipt": ("pending", "verified"),
            "ready_pending_receipt": ("ready", "pending"),
            "failed_verified_receipt": ("failed", "verified"),
        }[mutation]
    elif mutation == "non_string_error":
        document["error_kind"] = [SECRET_PROMPT]
    elif mutation == "oversized_error":
        document["error_kind"] = "E" * 129

    with pytest.raises(SafeReportProjectionError):
        _project_finalized(document)


def test_projection_never_touches_forbidden_nested_values() -> None:
    class ForbiddenValue:
        def __eq__(self, _other: object) -> bool:
            pytest.fail("safe projection compared a forbidden nested value")

        def __iter__(self):
            pytest.fail("safe projection iterated a forbidden nested value")

        def __repr__(self) -> str:
            pytest.fail("safe projection rendered a forbidden nested value")

    document = _report()
    workflow = document["workflow"]
    sections = document["sections"]
    assert isinstance(workflow, dict)
    assert isinstance(sections, dict)
    workflow["candidate"] = ForbiddenValue()
    workflow["job"] = ForbiddenValue()
    sections["candidate_knowledge_review"] = ForbiddenValue()
    document["message"] = ForbiddenValue()

    projected = _project(document)

    assert projected["run"]["candidate_outcome"] == "awaiting_review"


def test_projection_recursively_excludes_raw_key_classes_and_host_value_shapes() -> None:
    projected = _project(_report())
    forbidden_keys = {
        "digest",
        "files",
        "path",
        "url",
        "message",
        "raw",
        "prompt",
        "session",
        "ledger_id",
        "usage_binding",
        "job",
        "sections",
    }

    def walk(value: object) -> None:
        if isinstance(value, dict):
            assert forbidden_keys.isdisjoint(value)
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)
        elif isinstance(value, str):
            assert "://" not in value
            assert not value.startswith(("/", "./", "../"))

    walk(projected)


def _extra_usage_key(value: dict[str, object]) -> None:
    value["raw"] = SECRET_PROMPT


def _wrong_usage_profile(value: dict[str, object]) -> None:
    value["profile"] = "unsupported"


def _bool_timeout(value: dict[str, object]) -> None:
    value["timeout_seconds_per_logical_turn"] = True


def _count_mismatch(value: dict[str, object]) -> None:
    value["model_calls"] = 2


def _aggregate_bool(value: dict[str, object]) -> None:
    usage = value["usage"]
    assert isinstance(usage, dict)
    usage["tool_calls"] = True


def _aggregate_mismatch(value: dict[str, object]) -> None:
    usage = value["usage"]
    assert isinstance(usage, dict)
    usage["total_tokens"] = 999


def _row_extra_key(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["candidate_path"] = SECRET_PATH


def _row_replayed_ordinal(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["ordinal"] = 2


def _delta_extra_key(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["usage_delta"]["candidate_digest"] = SECRET_DIGEST


def _delta_flag_mismatch(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["usage_delta_complete"] = False


def _invalid_delta_hidden_by_false_flag(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["usage_delta"] = {"raw": SECRET_PROMPT}
    row["usage_delta_complete"] = False


def _delivery_accounting_mismatch(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["delivery"]["attempted"] = 2


def _event_unknown_reason(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["tool_events"][0]["reason_code"] = SECRET_SESSION


def _event_replayed_sequence(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["tool_events"][0]["sequence"] = 2


def _closure_digest(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["closure"]["events"][0]["candidate_digest"] = SECRET_DIGEST


def _closure_unknown_transition(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["closure"]["events"][0]["transition"] = SECRET_SESSION


def _row_complete_mismatch(value: dict[str, object]) -> None:
    row = value["invocations"][0]
    row["complete"] = False


def _telemetry_complete_mismatch(value: dict[str, object]) -> None:
    value["telemetry_complete"] = False


_TELEMETRY_MUTATIONS: tuple[tuple[str, Callable[[dict[str, object]], None]], ...] = (
    ("extra_usage_key", _extra_usage_key),
    ("wrong_profile", _wrong_usage_profile),
    ("bool_timeout", _bool_timeout),
    ("count_mismatch", _count_mismatch),
    ("aggregate_bool", _aggregate_bool),
    ("aggregate_mismatch", _aggregate_mismatch),
    ("row_extra_key", _row_extra_key),
    ("row_replayed_ordinal", _row_replayed_ordinal),
    ("delta_extra_key", _delta_extra_key),
    ("delta_flag_mismatch", _delta_flag_mismatch),
    ("invalid_delta_hidden_by_false_flag", _invalid_delta_hidden_by_false_flag),
    ("delivery_accounting_mismatch", _delivery_accounting_mismatch),
    ("event_unknown_reason", _event_unknown_reason),
    ("event_replayed_sequence", _event_replayed_sequence),
    ("closure_digest", _closure_digest),
    ("closure_unknown_transition", _closure_unknown_transition),
    ("row_complete_mismatch", _row_complete_mismatch),
    ("telemetry_complete_mismatch", _telemetry_complete_mismatch),
)


@pytest.mark.parametrize(
    ("_name", "mutate"),
    _TELEMETRY_MUTATIONS,
    ids=[name for name, _mutate in _TELEMETRY_MUTATIONS],
)
def test_malformed_generation_usage_is_discarded_as_one_unit(
    _name: str,
    mutate: Callable[[dict[str, object]], None],
) -> None:
    document = _report()
    for usage in _usage_copies(document):
        mutate(usage)

    projected = _project(document)

    assert projected["generation_usage_status"] == "discarded"
    assert "generation_usage" not in projected
    rendered = json.dumps(projected, sort_keys=True)
    for forbidden in (SECRET_PROMPT, SECRET_PATH, SECRET_SESSION, SECRET_DIGEST):
        assert forbidden not in rendered


def test_generation_usage_copy_mismatch_is_discarded() -> None:
    document = _report()
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    nested = workflow["generation_usage"]
    assert isinstance(nested, dict)
    nested["telemetry_complete"] = False

    projected = _project(document)

    assert projected["generation_usage_status"] == "discarded"
    assert "generation_usage" not in projected


def test_generation_usage_projects_canonical_request_header_names_without_values() -> None:
    document = _report()
    for usage in _usage_copies(document):
        event = usage["invocations"][0]["tool_events"][0]
        event.update(
            {
                "tool_name": "fetch_live_url",
                "operation": "live_url_request",
                "request_header_names": ["accept", "referer"],
            }
        )
        usage["invocations"][0]["closure"].update(
            {"state": "open", "events": []}
        )

    projected = _project(document)

    assert projected["generation_usage_status"] == "valid"
    event = projected["generation_usage"]["invocations"][0]["tool_events"][0]
    assert event["request_header_names"] == ["accept", "referer"]


@pytest.mark.parametrize(
    "names",
    (["Referer"], ["referer", "accept"], ["authorization"], []),
)
def test_generation_usage_discards_tampered_request_header_names(
    names: list[str],
) -> None:
    document = _report()
    for usage in _usage_copies(document):
        event = usage["invocations"][0]["tool_events"][0]
        event.update(
            {
                "tool_name": "fetch_live_url",
                "operation": "live_url_request",
                "request_header_names": names,
            }
        )
        usage["invocations"][0]["closure"].update(
            {"state": "open", "events": []}
        )

    projected = _project(document)

    assert projected["generation_usage_status"] == "discarded"
    assert "generation_usage" not in projected


def test_cyclic_generation_telemetry_is_discarded_without_raw_comparison() -> None:
    document = _report()
    top, nested = _usage_copies(document)
    top_invocations: list[object] = []
    top_invocations.append(top_invocations)
    nested_invocations: list[object] = []
    nested_invocations.append(nested_invocations)
    top["invocations"] = top_invocations
    nested["invocations"] = nested_invocations

    projected = _project(document)

    assert projected["generation_usage_status"] == "discarded"
    assert "generation_usage" not in projected


def test_generation_usage_absence_is_reported_without_synthesizing_values() -> None:
    document = _report()
    del document["generation_usage"]
    workflow = document["workflow"]
    assert isinstance(workflow, dict)
    del workflow["generation_usage"]

    projected = _project(document)

    assert projected["generation_usage_status"] == "absent"
    assert "generation_usage" not in projected


def test_incomplete_value_free_invocation_remains_valid_telemetry() -> None:
    document = _report()
    for usage in _usage_copies(document):
        row = usage["invocations"][0]
        row["delivery"] = {"complete": False}
        row["tool_events"] = []
        row["tool_events_complete"] = False
        row["closure"] = None
        row["closure_complete"] = False
        row["complete"] = False
        usage["telemetry_complete"] = False

    projected = _project(document)

    assert projected["generation_usage_status"] == "valid"
    invocation = projected["generation_usage"]["invocations"][0]
    assert invocation["complete"] is False
    assert invocation["usage_delta_complete"] is True


@pytest.mark.parametrize(
    "reason_code",
    (
        "elapsed_invalid",
        "turn_count_invalid",
        "stream_missing",
        "stream_profile_invalid",
        "usage_accounting_incomplete",
        "observed_invalid",
    ),
)
def test_incomplete_usage_emits_only_fixed_reason_code(reason_code: str) -> None:
    document = _report()
    for usage in _usage_copies(document):
        row = usage["invocations"][0]
        row["usage_delta"] = None
        row["usage_delta_complete"] = False
        row["usage_incomplete_reason_code"] = reason_code
        row["complete"] = False
        usage["codex_turns"] = 0
        usage["telemetry_complete"] = False
        usage["usage"] = {
            "model_elapsed_seconds": 0.0,
            "tool_calls": 0,
            "exec_attempts": 0,
            "total_tokens": 0,
            "uncached_tokens": 0,
        }

    projected = _project(document)

    assert projected["generation_usage_status"] == "valid"
    invocation = projected["generation_usage"]["invocations"][0]
    assert invocation["usage_delta"] is None
    assert invocation["usage_delta_complete"] is False
    assert invocation["usage_incomplete_reason_code"] == reason_code


@pytest.mark.parametrize(
    "mutation",
    ("missing", "unknown", "null", "extra_on_complete", "str_subclass"),
)
def test_usage_incomplete_reason_schema_is_strict(mutation: str) -> None:
    document = _report()
    for usage in _usage_copies(document):
        row = usage["invocations"][0]
        if mutation == "extra_on_complete":
            row["usage_incomplete_reason_code"] = "stream_missing"
            continue
        row["usage_delta"] = None
        row["usage_delta_complete"] = False
        row["complete"] = False
        usage["codex_turns"] = 0
        usage["telemetry_complete"] = False
        usage["usage"] = {
            "model_elapsed_seconds": 0.0,
            "tool_calls": 0,
            "exec_attempts": 0,
            "total_tokens": 0,
            "uncached_tokens": 0,
        }
        if mutation == "unknown":
            row["usage_incomplete_reason_code"] = SECRET_SESSION
        elif mutation == "null":
            row["usage_incomplete_reason_code"] = None
        elif mutation == "str_subclass":
            row["usage_incomplete_reason_code"] = type(
                "StringSpoof",
                (str,),
                {},
            )("stream_missing")

    projected = _project(document)

    assert projected["generation_usage_status"] == "discarded"
    assert "generation_usage" not in projected


def test_refusal_observability_keeps_only_fixed_reason_and_ordinal() -> None:
    document = _report()
    for usage in _usage_copies(document):
        first = usage["invocations"][0]
        refused = deepcopy(first)
        refused.update(
            {
                "ordinal": 2,
                "disposition": "refused",
                "refusal_reason_code": "authoring_agent_refused",
                "last_audited_candidate_invocation_index": 1,
            }
        )
        usage["invocations"].append(refused)
        usage["model_calls"] = 2
        usage["generation_invocations"] = 2
        usage["telemetry_rows"] = 2
        usage["codex_turns"] = 2
        usage["usage"] = {
            "model_elapsed_seconds": 2.0,
            "tool_calls": 4,
            "exec_attempts": 2,
            "total_tokens": 2_000,
            "uncached_tokens": 200,
        }

    projected = _project(document)

    refusal = projected["generation_usage"]["invocations"][1]
    assert refusal["refusal_reason_code"] == "authoring_agent_refused"
    assert refusal["last_audited_candidate_invocation_index"] == 1
    assert SECRET_DIGEST not in json.dumps(refusal, sort_keys=True)


def test_refusal_observability_allows_audit_from_same_invocation() -> None:
    document = _report()
    for usage in _usage_copies(document):
        row = usage["invocations"][0]
        row.update(
            {
                "disposition": "refused",
                "refusal_reason_code": "authoring_agent_refused",
                "last_audited_candidate_invocation_index": 1,
            }
        )

    projected = _project(document)

    refusal = projected["generation_usage"]["invocations"][0]
    assert refusal["disposition"] == "refused"
    assert refusal["last_audited_candidate_invocation_index"] == 1


def _core_profile(document: dict[str, object]) -> None:
    document["profile"] = "unsupported"


def _core_limits_extra(document: dict[str, object]) -> None:
    document["requested_limits"]["tool_budget"] = 1


def _core_status(document: dict[str, object]) -> None:
    document["status"] = SECRET_SESSION


def _core_outcome(document: dict[str, object]) -> None:
    document["candidate_outcome"] = SECRET_SESSION


def _core_workflow_retry_bool(document: dict[str, object]) -> None:
    document["workflow"]["host_validation_retries"] = True


def _core_workflow_status(document: dict[str, object]) -> None:
    document["workflow"]["status"] = "failed"


def _core_cleanup_extra(document: dict[str, object]) -> None:
    document["sections"]["database_cleanup"]["raw"] = SECRET_PROMPT


def _core_cleanup_count_bool(document: dict[str, object]) -> None:
    document["sections"]["database_cleanup"]["verified_role_count"] = True


def _core_elapsed_nonfinite(document: dict[str, object]) -> None:
    document["elapsed_seconds"] = float("inf")


def _core_naive_timestamp(document: dict[str, object]) -> None:
    document["started_at"] = "2026-08-11T10:00:00"


def _core_reversed_timestamps(document: dict[str, object]) -> None:
    document["finished_at"] = "2026-08-11T09:59:59+00:00"


_CORE_MUTATIONS: tuple[tuple[str, Callable[[dict[str, object]], None]], ...] = (
    ("profile", _core_profile),
    ("limits_extra", _core_limits_extra),
    ("status", _core_status),
    ("outcome", _core_outcome),
    ("workflow_retry_bool", _core_workflow_retry_bool),
    ("workflow_status", _core_workflow_status),
    ("cleanup_extra", _core_cleanup_extra),
    ("cleanup_count_bool", _core_cleanup_count_bool),
    ("elapsed_nonfinite", _core_elapsed_nonfinite),
    ("naive_timestamp", _core_naive_timestamp),
    ("reversed_timestamps", _core_reversed_timestamps),
)


@pytest.mark.parametrize(
    ("_name", "mutate"),
    _CORE_MUTATIONS,
    ids=[name for name, _mutate in _CORE_MUTATIONS],
)
def test_malformed_core_report_fails_closed(
    _name: str,
    mutate: Callable[[dict[str, object]], None],
) -> None:
    document = _report()
    mutate(document)

    with pytest.raises(SafeReportProjectionError):
        _project(document)


@pytest.mark.parametrize(
    "expectations",
    (
        {"expected_round": "../round"},
        {"expected_round": "r" + "a" * 64},
        {"expected_model": SECRET_URL},
        {"expected_model": []},
        {"expected_effort": "extreme"},
        {"expected_effort": {}},
        {"expected_timeout_seconds": True},
        {"expected_timeout_seconds": 0},
        {"expected_timeout_seconds": 5_401},
        {"expected_timeout_seconds": 999_999},
    ),
)
def test_invalid_host_expectations_fail_before_projection(
    expectations: dict[str, object],
) -> None:
    arguments: dict[str, object] = {
        "expected_round": ROUND,
        "expected_model": MODEL,
        "expected_effort": EFFORT,
        "expected_timeout_seconds": TIMEOUT,
    }
    arguments.update(expectations)
    with pytest.raises(ValueError):
        project_real_generation_report(_report(), **arguments)


def test_projector_accepts_benchmark_round_contract_with_revision_suffix() -> None:
    document = _report()
    document["round"] = "r117b"

    projected = project_real_generation_report(
        document,
        expected_round="r117b",
        expected_model=MODEL,
        expected_effort=EFFORT,
        expected_timeout_seconds=TIMEOUT,
    )

    assert projected["run"]["round"] == "r117b"


@pytest.mark.parametrize("invalid_round", ("-r117b", "r117b_", "r117b/next"))
def test_projector_keeps_rejecting_rounds_outside_benchmark_contract(
    invalid_round: str,
) -> None:
    with pytest.raises(ValueError):
        project_real_generation_report(
            _report(),
            expected_round=invalid_round,
            expected_model=MODEL,
            expected_effort=EFFORT,
            expected_timeout_seconds=TIMEOUT,
        )


def test_canonical_failed_database_cleanup_is_safe_but_not_complete() -> None:
    document = _failed_report()
    document["error_kind"] = "DatabaseCleanupFailure"
    cleanup = document["sections"]["database_cleanup"]
    cleanup.update(
        {
            "status": "failed",
            "database_absent": False,
            "roles_absent": False,
            "verified_role_count": 0,
        }
    )

    projected = _project(document)

    assert projected["database_cleanup"]["status"] == "failed"

    document["status"] = "complete"
    with pytest.raises(SafeReportProjectionError):
        _project(document)


def test_valid_but_mismatched_run_identity_fails_closed() -> None:
    with pytest.raises(SafeReportProjectionError):
        project_real_generation_report(
            _report(),
            expected_round=ROUND,
            expected_model="gpt-5.6-luna",
            expected_effort=EFFORT,
            expected_timeout_seconds=TIMEOUT,
        )


def test_loader_reads_one_stable_plain_unique_key_json_file(tmp_path: Path) -> None:
    report = _write_report(tmp_path / "report.json", _report())

    loaded = load_and_project_real_generation_report(
        report,
        expected_round=ROUND,
        expected_model=MODEL,
        expected_effort=EFFORT,
        expected_timeout_seconds=TIMEOUT,
    )

    assert loaded == _project(_report())


def test_finalized_loader_projects_pre_admission_failure(tmp_path: Path) -> None:
    report = _write_report(
        tmp_path / "pre-admission-report.json",
        _pre_admission_failure_report(),
    )

    loaded = load_and_project_finalized_real_generation_report(
        report,
        expected_round=ROUND,
        expected_model=MODEL,
        expected_effort=EFFORT,
        expected_timeout_seconds=TIMEOUT,
    )

    assert loaded["profile"] == SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE
    assert loaded["run"]["uses_real_llm"] is False


@pytest.mark.parametrize(
    "payload",
    (
        b'{"profile":"a","profile":"b"}',
        b'{"outer":{"status":"ready","status":"failed"}}',
        b'{"elapsed_seconds":NaN}',
        b'{"elapsed_seconds":Infinity}',
        b"\xff\xfe",
        b"not-json",
    ),
)
def test_loader_rejects_malformed_or_ambiguous_json(
    tmp_path: Path,
    payload: bytes,
) -> None:
    report = tmp_path / "report.json"
    report.write_bytes(payload)

    with pytest.raises(SafeReportProjectionError):
        load_and_project_real_generation_report(
            report,
            expected_round=ROUND,
            expected_model=MODEL,
            expected_effort=EFFORT,
            expected_timeout_seconds=TIMEOUT,
        )


def test_loader_rejects_symlink_fifo_hardlink_and_oversize_file(
    tmp_path: Path,
) -> None:
    target = _write_report(tmp_path / "target.json", _report())
    symlink = tmp_path / "symlink.json"
    symlink.symlink_to(target)
    hardlink = tmp_path / "hardlink.json"
    os.link(target, hardlink)
    fifo = tmp_path / "report.fifo"
    os.mkfifo(fifo)
    oversized = tmp_path / "oversized.json"
    oversized.write_bytes(b" " * (8 * 1024 * 1024 + 1))

    for path in (target, symlink, hardlink, fifo, oversized):
        with pytest.raises(SafeReportProjectionError):
            load_and_project_real_generation_report(
                path,
                expected_round=ROUND,
                expected_model=MODEL,
                expected_effort=EFFORT,
                expected_timeout_seconds=TIMEOUT,
            )


def test_loader_detects_report_mutation_during_descriptor_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = _write_report(tmp_path / "report.json", _report())
    original_read = projection_module.os.read
    mutated = False

    def mutate_after_read(descriptor: int, size: int) -> bytes:
        nonlocal mutated
        payload = original_read(descriptor, size)
        if payload and not mutated:
            mutated = True
            report.write_text("{}", encoding="utf-8")
        return payload

    monkeypatch.setattr(projection_module.os, "read", mutate_after_read)

    with pytest.raises(SafeReportProjectionError):
        load_and_project_real_generation_report(
            report,
            expected_round=ROUND,
            expected_model=MODEL,
            expected_effort=EFFORT,
            expected_timeout_seconds=TIMEOUT,
        )
    assert mutated is True


def _cli_arguments(report: Path) -> list[str]:
    return [
        str(report),
        "--round",
        ROUND,
        "--model",
        MODEL,
        "--effort",
        EFFORT,
        "--timeout-seconds",
        str(TIMEOUT),
    ]


def test_cli_emits_one_canonical_ascii_projection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = _write_report(tmp_path / "report.json", _report())

    def forbidden(*_args: object, **_kwargs: object) -> object:
        pytest.fail("safe report projection used process or network authority")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    output = BytesIO()

    assert project_site_ai_report.main(_cli_arguments(report), output=output) == 0
    payload = output.getvalue()
    assert payload.endswith(b"\n")
    assert payload.count(b"\n") == 1
    assert (
        payload
        == json.dumps(
            json.loads(payload),
            ensure_ascii=True,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
        + b"\n"
    )


def test_cli_emits_one_canonical_pre_admission_failure_projection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = _write_report(
        tmp_path / "pre-admission-report.json",
        _pre_admission_failure_report(),
    )

    def forbidden(*_args: object, **_kwargs: object) -> object:
        pytest.fail("safe pre-admission projection used process or network authority")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    output = BytesIO()

    assert project_site_ai_report.main(_cli_arguments(report), output=output) == 0
    payload = output.getvalue()
    assert payload.endswith(b"\n")
    assert payload.count(b"\n") == 1
    projected = json.loads(payload)
    assert projected["profile"] == SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE
    rendered = payload.decode("ascii")
    for forbidden_value in (
        SECRET_PROMPT,
        SECRET_PATH,
        SECRET_URL,
        SECRET_SESSION,
        SECRET_DIGEST,
    ):
        assert forbidden_value not in rendered


def test_cli_uses_one_fixed_error_without_echoing_arguments_or_report_values(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / SECRET_SESSION
    with pytest.raises(SystemExit) as unavailable:
        project_site_ai_report.main(_cli_arguments(missing), output=BytesIO())
    assert unavailable.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "safe report projection unavailable\n"
    assert SECRET_SESSION not in captured.err

    with pytest.raises(SystemExit) as invalid_arguments:
        project_site_ai_report.main(
            [*_cli_arguments(missing), f"--{SECRET_PROMPT}"],
            output=BytesIO(),
        )
    assert invalid_arguments.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "safe report projection unavailable\n"
    assert SECRET_PROMPT not in captured.err
