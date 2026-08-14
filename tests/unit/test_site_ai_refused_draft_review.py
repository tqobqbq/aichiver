from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path
import socket
import subprocess
import sys
from threading import Thread

import pytest

from scripts import (
    review_site_ai_awaiting_candidate,
    review_site_ai_failed_draft,
    review_site_ai_refused_draft,
)
from webarchiver.site_ai.candidate_review_isolation import (
    CandidateReviewCapabilityError,
    execute_isolated_report_candidate,
)
from webarchiver.site_ai.candidate_visibility import attest_candidate_visibility
from webarchiver.site_ai.failed_draft_review import (
    FailedDraftReadCapability,
    FailedDraftReviewError,
    open_failed_report_candidate,
)
from webarchiver.site_ai.package_tree import PackageTree
from webarchiver.site_ai import refused_draft_review as refused_review_module
from webarchiver.site_ai.refused_draft_review import (
    REFUSED_DRAFT_REVIEW_PROFILE,
    REFUSED_DRAFT_READ_MAX_BYTES,
    RefusedDraftCapabilityError,
    RefusedDraftReadCapability,
    RefusedDraftReportChanged,
    RefusedDraftReviewError,
    RefusedDraftSourceChanged,
    list_refused_report_candidate,
    open_refused_report_candidate,
    read_refused_report_candidate,
)
from webarchiver.site_ai.resolver_boundary import (
    RESOLVER_CLEANUP_PROFILE,
    RESOLVER_CONFIG_GENERATION_PROFILE,
    RESOLVER_OBSERVATION_PROFILE,
    safe_resolver_config_generation_sha256,
)

_KNOWN_KNOWLEDGE_FAILURE = {
    "status": "failed",
    "error_kind": "RuntimeError",
    "message": "candidate knowledge invocation baseline is unavailable",
}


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


def _resolver_observation(config: dict[str, object]) -> dict[str, object]:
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


def _complete_refusal_generation_usage() -> dict[str, object]:
    invocation = {
        "profile": "webarchiver-site-ai-time-only-invocation-observability-v2",
        "ordinal": 1,
        "disposition": "refused",
        "usage_delta": {
            "model_elapsed_seconds": 1.0,
            "codex_turns": 1,
            "tool_calls": 1,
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
        "refusal_reason_code": "authoring_agent_refused",
        "last_audited_candidate_invocation_index": 1,
    }
    return {
        "profile": "webarchiver-site-ai-time-only-generation-v3",
        "enforcement": "per_logical_turn_deadline_only",
        "timeout_seconds_per_logical_turn": 5_400.0,
        "retry_resume_share_turn_deadline": True,
        "validation_revision_gets_fresh_deadline": True,
        "model_calls": 1,
        "generation_invocations": 1,
        "codex_turns": 1,
        "telemetry_rows": 1,
        "telemetry_complete": True,
        "usage": {
            "model_elapsed_seconds": 1.0,
            "tool_calls": 1,
            "exec_attempts": 1,
            "total_tokens": 1_000,
            "uncached_tokens": 100,
        },
        "invocations": [invocation],
    }


def _prior_validation_then_refusal_generation_usage() -> dict[str, object]:
    usage = _complete_refusal_generation_usage()
    original = usage["invocations"][0]
    assert isinstance(original, dict)
    validated = deepcopy(original)
    validated["disposition"] = "ready"
    del validated["refusal_reason_code"]
    del validated["last_audited_candidate_invocation_index"]

    refused = deepcopy(original)
    refused.update(
        {
            "ordinal": 2,
            "last_audited_candidate_invocation_index": 1,
            # The final invocation may have changed its mutable workspace.  It
            # did not validate again, so the retained report candidate remains
            # the immutable tree captured by invocation 1.
            "tool_events": [
                {
                    "sequence": 1,
                    "tool_name": "write_draft_files",
                    "operation": "generic",
                    "failed": False,
                    "reason_code": "ok",
                }
            ],
            "closure": {
                "profile": "webarchiver-authoring-closure-audit-v2",
                "lifetime_state": "sealed",
                "state": "open",
                "events": [],
            },
        }
    )
    usage.update(
        {
            "model_calls": 2,
            "generation_invocations": 2,
            "codex_turns": 2,
            "telemetry_rows": 2,
            "usage": {
                "model_elapsed_seconds": 2.0,
                "tool_calls": 2,
                "exec_attempts": 2,
                "total_tokens": 2_000,
                "uncached_tokens": 200,
            },
            "invocations": [validated, refused],
        }
    )
    return usage


def _replace_generation_usage(
    document: dict[str, object],
    usage: dict[str, object],
) -> None:
    document["generation_usage"] = usage
    workflow = _nested(document, ("workflow",))
    workflow["generation_usage"] = deepcopy(usage)


def _candidate_receipt(candidate: Path) -> dict[str, object]:
    tree = PackageTree.capture(candidate)
    return {
        "digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": sum(len(entry.data) for entry in tree.entries),
        "files": [entry.path for entry in tree.entries],
        "source": "last_static_and_visibility_audited_draft",
        "visibility_attestation": attest_candidate_visibility(
            tree,
            forbidden_values={
                "proxy_endpoint": ("http://127.0.0.1:29999",),
                "host_path": ("/private/evaluation/root",),
            },
        ),
    }


def _write_refused_report(
    root: Path,
    *,
    candidate_source: bytes = b"VALUE = 7\n",
    normal_envelope: bool = False,
) -> tuple[Path, Path, dict[str, object]]:
    candidate = root / "candidate"
    candidate.mkdir(parents=True)
    (candidate / "module.py").write_bytes(candidate_source)
    receipt = _candidate_receipt(candidate)
    generation_usage = (
        _complete_refusal_generation_usage()
        if normal_envelope
        else {"profile": "time-only-test", "model_calls": 1}
    )
    resolver_config = _resolver_config_generation()
    sections: dict[str, object] = {
        "preflight_receipt": {
            "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
            "status": "ready",
            "binding": "verified",
            "preflight_round": "r111-preflight",
            "report_sha256": "b" * 64,
            "harness_sha256": "a" * 64,
        },
        "runtime": {"status": "ready"},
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
    }
    if normal_envelope:
        sections["candidate_knowledge_review"] = {
            "status": "ready",
            "topic_count": 0,
        }
        sections["candidate_knowledge_cleanup"] = {
            "status": "ready",
            "removed": True,
        }
    else:
        sections["candidate_knowledge_review"] = dict(_KNOWN_KNOWLEDGE_FAILURE)
    report_document: dict[str, object] = {
        "profile": "webarchiver-site-ai-real-generation-v1",
        "round": "r112-test" if normal_envelope else "r-test",
        "mode": "run",
        "model": "gpt-5.6-luna",
        "reasoning_effort": "max",
        "harness_sha256": "a" * 64,
        "generation_budget_profile": "time_only",
        "requested_limits": {"timeout_seconds": 5400},
        **(
            {
                "started_at": "2026-08-12T10:00:00+00:00",
                "finished_at": "2026-08-12T10:00:02+00:00",
                "elapsed_seconds": 2.0,
            }
            if normal_envelope
            else {}
        ),
        "uses_real_llm": True,
        "status": "complete" if normal_envelope else "failed",
        "apex_id": 3,
        "generation_usage": generation_usage,
        "candidate_outcome": "refused_with_audited_draft",
        "workflow": {
            "status": "refused",
            "job_id": 7,
            "host_validation_retries": 0,
            "candidate": receipt,
            "generation_usage": deepcopy(generation_usage),
        },
        "sections": sections,
    }
    report = root / "report.json"
    _rewrite_report(report, report_document)
    return report, candidate, report_document


def _rewrite_report(report: Path, document: dict[str, object]) -> None:
    report.write_text(json.dumps(document, sort_keys=True), encoding="utf-8")


def _nested(document: dict[str, object], path: tuple[str, ...]) -> dict[str, object]:
    target = document
    for key in path:
        value = target[key]
        assert isinstance(value, dict)
        target = value
    return target


def test_refused_draft_capability_lists_and_reads_exact_bug_bound_envelope(
    tmp_path: Path,
) -> None:
    report, candidate, document = _write_refused_report(tmp_path)
    receipt = _nested(document, ("workflow",))["candidate"]
    assert isinstance(receipt, dict)

    with open_refused_report_candidate(report) as capability:
        assert type(capability) is RefusedDraftReadCapability
        assert repr(capability) == "<RefusedDraftReadCapability>"
        assert not hasattr(capability, "path")
        listing = list_refused_report_candidate(capability)
        assert listing.profile == REFUSED_DRAFT_REVIEW_PROFILE
        assert listing.candidate_digest == receipt["digest"]
        assert listing.file_count == 1
        assert listing.total_bytes == 10
        assert tuple(file.path for file in listing.files) == ("module.py",)
        assert read_refused_report_candidate(capability, "module.py") == b"VALUE = 7\n"
        with pytest.raises(RefusedDraftReviewError, match="file is unavailable"):
            read_refused_report_candidate(capability, "../module.py")

    assert (candidate / "module.py").read_bytes() == b"VALUE = 7\n"
    with pytest.raises(RefusedDraftCapabilityError):
        list_refused_report_candidate(capability)


def test_refused_draft_capability_is_separate_from_other_review_authorities(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _, _ = _write_refused_report(tmp_path, normal_envelope=True)
    executed = False

    def fail_execution(*_args: object, **_kwargs: object) -> int:
        nonlocal executed
        executed = True
        return 0

    monkeypatch.setattr(subprocess, "Popen", fail_execution)
    with pytest.raises(FailedDraftReviewError):
        with open_failed_report_candidate(report):
            pytest.fail("a refusal entered failed-draft review")

    with open_refused_report_candidate(report) as capability:
        with pytest.raises(CandidateReviewCapabilityError):
            execute_isolated_report_candidate(
                capability,  # type: ignore[arg-type]
                [sys.executable, "-c", "pass"],
            )
    assert executed is False


def test_failed_and_refused_draft_capabilities_are_mutually_rejected(
    tmp_path: Path,
) -> None:
    report, _, document = _write_refused_report(tmp_path)
    workflow = _nested(document, ("workflow",))
    workflow["status"] = "failed"
    document["candidate_outcome"] = "failed_with_audited_draft"
    receipt = workflow["candidate"]
    assert isinstance(receipt, dict)
    del receipt["source"]
    receipt["quality_signals"] = {
        "fetch_time": True,
        "durable_progress": True,
        "deduplication": True,
        "periodic_entrypoint": True,
        "artifact_handling": False,
    }
    _rewrite_report(report, document)

    with open_failed_report_candidate(report) as failed_capability:
        assert type(failed_capability) is FailedDraftReadCapability
        with pytest.raises(RefusedDraftCapabilityError):
            list_refused_report_candidate(failed_capability)  # type: ignore[arg-type]

    with pytest.raises(RefusedDraftCapabilityError):
        RefusedDraftReadCapability()


def test_refused_draft_read_boundary_never_creates_process_or_network_socket(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _, _ = _write_refused_report(tmp_path)

    def forbidden(*_args: object, **_kwargs: object) -> object:
        pytest.fail("read-only refused-draft review used process or network authority")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    with open_refused_report_candidate(report) as capability:
        list_refused_report_candidate(capability)
        assert read_refused_report_candidate(capability, "module.py")


@pytest.mark.parametrize(
    ("path", "replacement"),
    (
        (("status",), "ready"),
        (("round",), "R TEST"),
        (("mode",), "preflight"),
        (("uses_real_llm",), False),
        (("model",), ""),
        (("reasoning_effort",), ""),
        (("harness_sha256",), "0"),
        (("generation_budget_profile",), "bounded"),
        (("requested_limits", "timeout_seconds"), 0),
        (("requested_limits", "timeout_seconds"), True),
        (("apex_id",), 0),
        (("apex_id",), True),
        (("apex_id",), 1 << 31),
        (("candidate_outcome",), "failed_with_audited_draft"),
        (("workflow", "status"), "failed"),
        (("workflow", "job_id"), 0),
        (("workflow", "job_id"), True),
        (("workflow", "job_id"), 1 << 31),
        (("workflow", "host_validation_retries"), -1),
        (("workflow", "host_validation_retries"), True),
        (("workflow", "generation_usage"), {"different": True}),
        (("sections", "database_cleanup", "status"), "failed"),
        (("sections", "database_cleanup", "database_absent"), False),
        (("sections", "database_cleanup", "roles_absent"), False),
        (("sections", "database_cleanup", "verified_role_count"), 3),
        (("sections", "database_cleanup", "verified_role_count"), True),
    ),
)
def test_refused_draft_gate_rejects_unbound_report_workflow_or_cleanup(
    tmp_path: Path,
    path: tuple[str, ...],
    replacement: object,
) -> None:
    report, _, document = _write_refused_report(tmp_path)
    target = _nested(document, path[:-1])
    target[path[-1]] = replacement
    _rewrite_report(report, document)

    with pytest.raises(RefusedDraftReviewError, match="not ready"):
        with open_refused_report_candidate(report):
            pytest.fail("an unbound refusal issued a read capability")


def test_refused_draft_gate_rejects_every_other_failed_envelope(
    tmp_path: Path,
) -> None:
    mutations = (
        lambda document: document.__setitem__("error_kind", "OtherFailure"),
        lambda document: _nested(document, ("workflow",)).__setitem__(
            "unexpected", True
        ),
        lambda document: _nested(document, ("requested_limits",)).__setitem__(
            "tool_calls", 1
        ),
        lambda document: _nested(
            document, ("sections", "database_cleanup")
        ).__setitem__("unexpected", True),
        lambda document: _nested(document, ("sections",)).__setitem__(
            "other", {"status": "failed"}
        ),
        lambda document: _nested(document, ("sections",)).__setitem__(
            "candidate_knowledge_cleanup", {"status": "ready", "removed": True}
        ),
        lambda document: _nested(document, ("sections",))[
            "candidate_knowledge_review"
        ].__setitem__("message", "another failure"),
        lambda document: _nested(document, ("sections",))[
            "candidate_knowledge_review"
        ].__setitem__("unexpected", True),
    )
    for index, mutate in enumerate(mutations):
        root = tmp_path / str(index)
        root.mkdir()
        report, _, document = _write_refused_report(root)
        mutate(document)
        _rewrite_report(report, document)
        with pytest.raises(RefusedDraftReviewError, match="not ready"):
            with open_refused_report_candidate(report):
                pytest.fail("an unrecognized top failure issued a capability")


def test_refused_report_gate_fails_before_candidate_tree_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, _, document = _write_refused_report(tmp_path)
    document["candidate_outcome"] = "failed_with_audited_draft"
    _rewrite_report(report, document)

    def forbidden_capture(*_args: object, **_kwargs: object) -> PackageTree:
        pytest.fail("an invalid report reached candidate tree capture")

    monkeypatch.setattr(PackageTree, "capture", forbidden_capture)
    with pytest.raises(RefusedDraftReviewError, match="not ready"):
        with open_refused_report_candidate(report):
            pytest.fail("an invalid report issued a capability")


def test_refused_draft_capability_lists_and_reads_normal_complete_refusal(
    tmp_path: Path,
) -> None:
    report, _, document = _write_refused_report(tmp_path, normal_envelope=True)
    receipt = _nested(document, ("workflow",))["candidate"]
    assert isinstance(receipt, dict)

    with open_refused_report_candidate(report) as capability:
        listing = list_refused_report_candidate(capability)
        assert listing.candidate_digest == receipt["digest"]
        assert tuple(file.path for file in listing.files) == ("module.py",)
        assert read_refused_report_candidate(capability, "module.py") == b"VALUE = 7\n"


@pytest.mark.parametrize(
    ("path", "replacement"),
    (
        (("generation_usage", "invocations", "0", "disposition"), "ready"),
        (
            ("generation_usage", "invocations", "0", "refusal_reason_code"),
            "other_refusal",
        ),
        (
            (
                "generation_usage",
                "invocations",
                "0",
                "last_audited_candidate_invocation_index",
            ),
            None,
        ),
        (
            (
                "generation_usage",
                "invocations",
                "0",
                "last_audited_candidate_invocation_index",
            ),
            0,
        ),
        (("generation_usage", "telemetry_complete"), False),
        (("generation_usage", "invocations", "0", "complete"), False),
        (
            ("generation_usage", "invocations", "0", "usage_delta_complete"),
            False,
        ),
        (
            ("generation_usage", "invocations", "0", "tool_events_complete"),
            False,
        ),
        (
            ("generation_usage", "invocations", "0", "closure_complete"),
            False,
        ),
        (
            (
                "generation_usage",
                "invocations",
                "0",
                "delivery",
                "complete",
            ),
            False,
        ),
        (
            (
                "generation_usage",
                "invocations",
                "0",
                "closure",
                "events",
            ),
            [],
        ),
    ),
)
def test_normal_refusal_requires_complete_same_invocation_validation_proof(
    tmp_path: Path,
    path: tuple[str, ...],
    replacement: object,
) -> None:
    report, _, document = _write_refused_report(tmp_path, normal_envelope=True)
    target: object = document
    for key in path[:-1]:
        if isinstance(target, list):
            target = target[int(key)]
        else:
            assert isinstance(target, dict)
            target = target[key]
    assert isinstance(target, dict)
    target[path[-1]] = replacement
    workflow = _nested(document, ("workflow",))
    workflow["generation_usage"] = deepcopy(document["generation_usage"])
    _rewrite_report(report, document)

    with pytest.raises(RefusedDraftReviewError, match="not ready"):
        with open_refused_report_candidate(report):
            pytest.fail("unsafe normal refusal issued a read capability")


def test_normal_refusal_reads_last_audited_tree_from_previous_invocation(
    tmp_path: Path,
) -> None:
    report, _, document = _write_refused_report(tmp_path, normal_envelope=True)
    _replace_generation_usage(
        document,
        _prior_validation_then_refusal_generation_usage(),
    )
    _rewrite_report(report, document)

    with open_refused_report_candidate(report) as capability:
        assert read_refused_report_candidate(capability, "module.py") == b"VALUE = 7\n"


def test_normal_refusal_rejects_pointer_older_than_last_successful_validation(
    tmp_path: Path,
) -> None:
    report, _, document = _write_refused_report(tmp_path, normal_envelope=True)
    usage = _prior_validation_then_refusal_generation_usage()
    invocations = usage["invocations"]
    assert isinstance(invocations, list)
    second_validation = deepcopy(invocations[0])
    assert isinstance(second_validation, dict)
    second_validation["ordinal"] = 2
    refusal = invocations[1]
    assert isinstance(refusal, dict)
    refusal["ordinal"] = 3
    refusal["last_audited_candidate_invocation_index"] = 1
    usage.update(
        {
            "model_calls": 3,
            "generation_invocations": 3,
            "codex_turns": 3,
            "telemetry_rows": 3,
            "usage": {
                "model_elapsed_seconds": 3.0,
                "tool_calls": 3,
                "exec_attempts": 3,
                "total_tokens": 3_000,
                "uncached_tokens": 300,
            },
            "invocations": [invocations[0], second_validation, refusal],
        }
    )
    _replace_generation_usage(document, usage)
    _rewrite_report(report, document)

    with pytest.raises(RefusedDraftReviewError, match="not ready"):
        with open_refused_report_candidate(report):
            pytest.fail("a stale validation ordinal issued a read capability")


def test_normal_refusal_rejects_pointer_to_invocation_without_validation_proof(
    tmp_path: Path,
) -> None:
    report, _, document = _write_refused_report(tmp_path, normal_envelope=True)
    usage = _prior_validation_then_refusal_generation_usage()
    invocations = usage["invocations"]
    assert isinstance(invocations, list)
    alleged_validation = invocations[0]
    assert isinstance(alleged_validation, dict)
    alleged_validation["tool_events"] = [
        {
            "sequence": 1,
            "tool_name": "write_draft_files",
            "operation": "generic",
            "failed": False,
            "reason_code": "ok",
        }
    ]
    alleged_validation["closure"] = {
        "profile": "webarchiver-authoring-closure-audit-v2",
        "lifetime_state": "sealed",
        "state": "open",
        "events": [],
    }
    _replace_generation_usage(document, usage)
    _rewrite_report(report, document)

    with pytest.raises(RefusedDraftReviewError, match="not ready"):
        with open_refused_report_candidate(report):
            pytest.fail("an unproved validation ordinal issued a read capability")


def test_normal_refusal_rejects_prior_pointer_when_final_invocation_validated(
    tmp_path: Path,
) -> None:
    report, _, document = _write_refused_report(tmp_path, normal_envelope=True)
    usage = _prior_validation_then_refusal_generation_usage()
    invocations = usage["invocations"]
    assert isinstance(invocations, list)
    final = invocations[1]
    original = _complete_refusal_generation_usage()["invocations"][0]
    assert isinstance(final, dict)
    assert isinstance(original, dict)
    final["tool_events"] = deepcopy(original["tool_events"])
    final["closure"] = deepcopy(original["closure"])
    _replace_generation_usage(document, usage)
    _rewrite_report(report, document)

    with pytest.raises(RefusedDraftReviewError, match="not ready"):
        with open_refused_report_candidate(report):
            pytest.fail("a stale pointer hid a later successful validation")


def test_normal_refusal_requires_present_fixed_refusal_reason(
    tmp_path: Path,
) -> None:
    report, _, document = _write_refused_report(tmp_path, normal_envelope=True)
    usage = document["generation_usage"]
    assert isinstance(usage, dict)
    invocations = usage["invocations"]
    assert isinstance(invocations, list)
    refusal = invocations[0]
    assert isinstance(refusal, dict)
    del refusal["refusal_reason_code"]
    workflow = _nested(document, ("workflow",))
    workflow["generation_usage"] = deepcopy(usage)
    _rewrite_report(report, document)

    with pytest.raises(RefusedDraftReviewError, match="not ready"):
        with open_refused_report_candidate(report):
            pytest.fail("reasonless normal refusal issued a read capability")


@pytest.mark.parametrize(
    "mutation",
    (
        "missing_attestation",
        "attestation_digest",
        "sealed_provenance",
        "receipt_extra_key",
        "noncanonical_files",
    ),
)
def test_refused_draft_gate_rejects_unbound_or_nonfallback_receipts(
    tmp_path: Path,
    mutation: str,
) -> None:
    report, _, document = _write_refused_report(tmp_path)
    receipt = _nested(document, ("workflow",))["candidate"]
    assert isinstance(receipt, dict)
    if mutation == "missing_attestation":
        del receipt["visibility_attestation"]
    elif mutation == "attestation_digest":
        attestation = receipt["visibility_attestation"]
        assert isinstance(attestation, dict)
        attestation["candidate_digest"] = "0" * 64
    elif mutation == "sealed_provenance":
        del receipt["source"]
        receipt["quality_signals"] = {
            "fetch_time": True,
            "durable_progress": True,
            "deduplication": True,
            "periodic_entrypoint": True,
            "artifact_handling": False,
        }
    elif mutation == "receipt_extra_key":
        receipt["unexpected"] = True
    elif mutation == "noncanonical_files":
        receipt["file_count"] = 2
        receipt["files"] = ["z.py", "module.py"]
    _rewrite_report(report, document)

    with pytest.raises(RefusedDraftReviewError):
        with open_refused_report_candidate(report):
            pytest.fail("an invalid refusal receipt issued a capability")


def test_refused_draft_gate_rejects_source_not_matching_inventory(
    tmp_path: Path,
) -> None:
    report, candidate, _ = _write_refused_report(tmp_path)
    (candidate / "undeclared.py").write_text("UNDECLARED = 1\n", encoding="utf-8")

    with pytest.raises(RefusedDraftReviewError, match="does not match"):
        with open_refused_report_candidate(report):
            pytest.fail("a changed source issued a capability")


def test_refused_draft_context_rechecks_source_and_report_on_exit(
    tmp_path: Path,
) -> None:
    source_round = tmp_path / "source"
    source_round.mkdir()
    report, candidate, _ = _write_refused_report(source_round)
    with pytest.raises(RefusedDraftSourceChanged, match="changed during"):
        with open_refused_report_candidate(report):
            (candidate / "module.py").write_text("VALUE = 8\n", encoding="utf-8")

    report_round = tmp_path / "report"
    report_round.mkdir()
    report, _, document = _write_refused_report(report_round)
    with pytest.raises(RefusedDraftReportChanged, match="changed during"):
        with open_refused_report_candidate(report):
            document["started_at"] = "changed"
            _rewrite_report(report, document)


def test_refused_draft_read_validates_byte_range_types_and_bounds(
    tmp_path: Path,
) -> None:
    report, _, _ = _write_refused_report(tmp_path)

    with open_refused_report_candidate(report) as capability:
        for offset in (-1, True, 11):
            with pytest.raises(RefusedDraftReviewError, match="byte range"):
                read_refused_report_candidate(
                    capability,
                    "module.py",
                    offset=offset,
                )
        for max_bytes in (
            -1,
            0,
            True,
            REFUSED_DRAFT_READ_MAX_BYTES + 1,
        ):
            with pytest.raises(RefusedDraftReviewError, match="byte range"):
                read_refused_report_candidate(
                    capability,
                    "module.py",
                    max_bytes=max_bytes,
                )
        assert (
            read_refused_report_candidate(
                capability,
                "module.py",
                offset=10,
                max_bytes=1,
            )
            == b""
        )


def test_refused_draft_slice_detects_source_toctou_before_returning_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report, candidate, _ = _write_refused_report(tmp_path)
    original_check = refused_review_module._require_state_unchanged
    checks = 0

    def mutate_after_first_check(state: object) -> None:
        nonlocal checks
        original_check(state)  # type: ignore[arg-type]
        checks += 1
        if checks == 1:
            (candidate / "module.py").write_text("VALUE = 8\n", encoding="utf-8")

    monkeypatch.setattr(
        refused_review_module,
        "_require_state_unchanged",
        mutate_after_first_check,
    )
    with pytest.raises(RefusedDraftSourceChanged, match="changed during"):
        with open_refused_report_candidate(report) as capability:
            read_refused_report_candidate(
                capability,
                "module.py",
                offset=2,
                max_bytes=3,
            )
    assert checks == 1


def test_refused_draft_capability_is_bound_to_issuing_thread(
    tmp_path: Path,
) -> None:
    report, _, _ = _write_refused_report(tmp_path)
    failures: list[BaseException] = []

    with open_refused_report_candidate(report) as capability:

        def cross_thread_read() -> None:
            try:
                list_refused_report_candidate(capability)
            except BaseException as exc:
                failures.append(exc)

        worker = Thread(target=cross_thread_read)
        worker.start()
        worker.join()

    assert len(failures) == 1
    assert isinstance(failures[0], RefusedDraftCapabilityError)


def test_refused_draft_cli_has_fixed_list_and_read_operations_only(
    tmp_path: Path,
) -> None:
    report, _, document = _write_refused_report(tmp_path)
    receipt = _nested(document, ("workflow",))["candidate"]
    assert isinstance(receipt, dict)

    listing_output = BytesIO()
    assert (
        review_site_ai_refused_draft.main(
            [str(report), "list"],
            output=listing_output,
        )
        == 0
    )
    listing = json.loads(listing_output.getvalue())
    assert listing["candidate_digest"] == receipt["digest"]
    assert listing["files"][0]["path"] == "module.py"

    source_output = BytesIO()
    assert (
        review_site_ai_refused_draft.main(
            [str(report), "read", "module.py"],
            output=source_output,
        )
        == 0
    )
    assert source_output.getvalue() == b"VALUE = 7\n"

    with pytest.raises(SystemExit) as network:
        review_site_ai_refused_draft.main(
            [str(report), "--allow-network", "list"],
            output=BytesIO(),
        )
    assert network.value.code == 2
    with pytest.raises(SystemExit) as command:
        review_site_ai_refused_draft.main(
            [str(report), "list", "--", "/usr/bin/true"],
            output=BytesIO(),
        )
    assert command.value.code == 2


def test_refused_draft_cli_chunked_reads_reassemble_exact_immutable_bytes(
    tmp_path: Path,
) -> None:
    source = b"0123456789abcdef" * 3_126
    report, _, _ = _write_refused_report(tmp_path, candidate_source=source)
    chunks: list[bytes] = []
    for offset in range(0, len(source), REFUSED_DRAFT_READ_MAX_BYTES):
        output = BytesIO()
        assert (
            review_site_ai_refused_draft.main(
                [
                    str(report),
                    "read",
                    "module.py",
                    "--offset",
                    str(offset),
                    "--max-bytes",
                    str(REFUSED_DRAFT_READ_MAX_BYTES),
                ],
                output=output,
            )
            == 0
        )
        chunks.append(output.getvalue())
    assert b"".join(chunks) == source
    assert all(0 < len(chunk) <= REFUSED_DRAFT_READ_MAX_BYTES for chunk in chunks)


def test_refused_draft_default_reads_are_hard_limited_to_twenty_thousand_bytes(
    tmp_path: Path,
) -> None:
    source = b"x" * (REFUSED_DRAFT_READ_MAX_BYTES + 137)
    report, _, _ = _write_refused_report(
        tmp_path,
        candidate_source=source,
        normal_envelope=True,
    )

    with open_refused_report_candidate(report) as capability:
        assert (
            read_refused_report_candidate(capability, "module.py")
            == source[:REFUSED_DRAFT_READ_MAX_BYTES]
        )

    output = BytesIO()
    assert (
        review_site_ai_refused_draft.main(
            [str(report), "read", "module.py"],
            output=output,
        )
        == 0
    )
    assert output.getvalue() == source[:REFUSED_DRAFT_READ_MAX_BYTES]


@pytest.mark.parametrize("operation", ("execute", "freeze", "publish", "activate"))
def test_refused_draft_cli_rejects_every_authority_escalating_operation(
    tmp_path: Path,
    operation: str,
) -> None:
    report, _, _ = _write_refused_report(tmp_path, normal_envelope=True)

    with pytest.raises(SystemExit) as rejected:
        review_site_ai_refused_draft.main(
            [str(report), operation],
            output=BytesIO(),
        )
    assert rejected.value.code == 2


@pytest.mark.parametrize(
    "arguments",
    (
        ("--offset", "-1"),
        ("--offset", "true"),
        ("--max-bytes", "0"),
        ("--max-bytes", "-1"),
        ("--max-bytes", str(REFUSED_DRAFT_READ_MAX_BYTES + 1)),
    ),
)
def test_refused_draft_cli_rejects_invalid_chunk_ranges(
    tmp_path: Path,
    arguments: tuple[str, str],
) -> None:
    report, _, _ = _write_refused_report(tmp_path)
    output = BytesIO()
    with pytest.raises(SystemExit) as invalid:
        review_site_ai_refused_draft.main(
            [str(report), "read", "module.py", *arguments],
            output=output,
        )
    assert invalid.value.code == 2
    assert output.getvalue() == b""


def test_refused_draft_cli_rejects_offset_past_end_without_output(
    tmp_path: Path,
) -> None:
    report, _, _ = _write_refused_report(tmp_path)
    output = BytesIO()
    with pytest.raises(SystemExit) as unavailable:
        review_site_ai_refused_draft.main(
            [str(report), "read", "module.py", "--offset", "11"],
            output=output,
        )
    assert unavailable.value.code == 2
    assert output.getvalue() == b""


def test_failed_draft_cli_still_rejects_refusal_and_unattested_failed_draft(
    tmp_path: Path,
) -> None:
    refused_root = tmp_path / "refused"
    refused_root.mkdir()
    refused_report, _, _ = _write_refused_report(refused_root)
    with pytest.raises(SystemExit) as refused:
        review_site_ai_failed_draft.main(
            [str(refused_report), "list"],
            output=BytesIO(),
        )
    assert refused.value.code == 2

    failed_root = tmp_path / "failed"
    failed_root.mkdir()
    failed_report, _, document = _write_refused_report(failed_root)
    workflow = _nested(document, ("workflow",))
    workflow["status"] = "failed"
    document["candidate_outcome"] = "failed_with_audited_draft"
    receipt = workflow["candidate"]
    assert isinstance(receipt, dict)
    del receipt["visibility_attestation"]
    _rewrite_report(failed_report, document)
    with pytest.raises(SystemExit) as unattested:
        review_site_ai_failed_draft.main(
            [str(failed_report), "list"],
            output=BytesIO(),
        )
    assert unattested.value.code == 2


def test_normal_refusal_is_rejected_by_failed_and_awaiting_review_clis(
    tmp_path: Path,
) -> None:
    report, _, _ = _write_refused_report(tmp_path, normal_envelope=True)

    with pytest.raises(SystemExit) as failed_review:
        review_site_ai_failed_draft.main(
            [str(report), "list"],
            output=BytesIO(),
        )
    assert failed_review.value.code == 2

    with pytest.raises(SystemExit) as awaiting_review:
        review_site_ai_awaiting_candidate.main(
            [str(report), "list"],
            output=BytesIO(),
        )
    assert awaiting_review.value.code == 2
