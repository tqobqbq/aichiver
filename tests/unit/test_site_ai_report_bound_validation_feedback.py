from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path

import pytest

from scripts import inspect_site_ai_report_validation_feedback as inspect_cli
from webarchiver.site_ai import report_bound_validation_feedback as inspection_module
from webarchiver.site_ai.candidate_visibility import attest_candidate_visibility
from webarchiver.site_ai.package_tree import (
    REGULAR_FILE_MODE,
    PackageTree,
    PackageTreeEntry,
)
from webarchiver.site_ai.report_bound_validation_feedback import (
    REPORT_BOUND_VALIDATION_FEEDBACK_ERROR,
    ReportBoundValidationFeedbackError,
    inspect_report_validation_feedback,
)
from webarchiver.site_ai.resolver_boundary import (
    RESOLVER_CLEANUP_PROFILE,
    RESOLVER_CONFIG_GENERATION_PROFILE,
    RESOLVER_OBSERVATION_PROFILE,
    safe_resolver_config_generation_sha256,
)
from webarchiver.site_ai.validation_feedback_codec import (
    base_summary,
    dumps_summary,
    invocation_diagnostic,
    validation_diagnostic_code,
)

ROUND = "r123-synthetic"
MODEL = "gpt-5.6-luna"
EFFORT = "max"
TIMEOUT = 5_400


def _tree() -> PackageTree:
    return PackageTree.from_entries(
        (
            PackageTreeEntry(
                "lifecycle.py",
                REGULAR_FILE_MODE,
                b"def prepare(ctx):\n    pass\n",
            ),
            PackageTreeEntry(
                "router.py",
                REGULAR_FILE_MODE,
                b"def run(ctx, request):\n    return None\n",
            ),
        )
    )


def _feedback() -> dict[str, object]:
    return base_summary(
        [
            invocation_diagnostic(
                stage="run",
                candidate_error=[
                    {
                        "type": "RuntimeError",
                        "message": "media request requires an additional header",
                    }
                ],
                frames=[
                    {
                        "role": "caller",
                        "path": "lifecycle.py",
                        "line": 17,
                        "function": "refresh",
                    },
                    {
                        "role": "symptom",
                        "path": "router.py",
                        "line": 2,
                        "function": "run",
                    },
                ],
            ),
            validation_diagnostic_code("ValidationTargetEvidenceMissing"),
        ]
    )


def _candidate() -> dict[str, object]:
    tree = _tree()
    return {
        "digest": tree.digest,
        "file_count": len(tree.entries),
        "bytes": sum(len(entry.data) for entry in tree.entries),
        "files": [entry.path for entry in tree.entries],
        "quality_signals": {
            "fetch_time": True,
            "durable_progress": True,
            "deduplication": True,
            "periodic_entrypoint": True,
            "artifact_handling": False,
        },
        "visibility_attestation": attest_candidate_visibility(tree),
    }


def _fingerprint(summary: dict[str, object]) -> str:
    return inspection_module._feedback_fingerprint(summary)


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


def _report() -> dict[str, object]:
    feedback = _feedback()
    candidate = _candidate()
    digest = str(candidate["digest"])
    resolver_config = _resolver_config_generation()
    return {
        "profile": "webarchiver-site-ai-real-generation-v1",
        "round": ROUND,
        "mode": "run",
        "model": MODEL,
        "reasoning_effort": EFFORT,
        "harness_sha256": "a" * 64,
        "generation_budget_profile": "time_only",
        "requested_limits": {"timeout_seconds": TIMEOUT},
        "started_at": "2026-08-13T00:00:00+00:00",
        "finished_at": "2026-08-13T00:00:01+00:00",
        "elapsed_seconds": 1.0,
        "uses_real_llm": True,
        "status": "failed",
        "candidate_outcome": "failed_with_audited_draft",
        "workflow": {
            "status": "failed",
            "host_validation_retries": 0,
            "workflow_failure": {
                "profile": "webarchiver-site-ai-workflow-failure-v1",
                "classification": "validation_no_progress",
            },
            "candidate": candidate,
            "revision_control": {
                "profile": "webarchiver-validation-state-progress-v1",
                "fingerprint": _fingerprint(feedback),
                "candidate_digest": digest,
                "decision": "stop_no_progress",
                "reason": "same_validation_failure_after_candidate_delta",
            },
            "validation_feedback": dumps_summary(feedback),
        },
        "sections": {
            "preflight_receipt": {
                "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
                "status": "ready",
                "binding": "verified",
                "preflight_round": "r123-preflight",
                "report_sha256": "b" * 64,
                "harness_sha256": "a" * 64,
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
        },
    }


def _write_report(path: Path, document: object) -> None:
    path.write_text(
        json.dumps(document, ensure_ascii=False, allow_nan=False, sort_keys=True),
        encoding="utf-8",
    )


def _inspect(path: Path) -> dict[str, object]:
    return inspect_report_validation_feedback(
        path,
        expected_round=ROUND,
        expected_model=MODEL,
        expected_effort=EFFORT,
        expected_timeout_seconds=TIMEOUT,
    )


def test_inspection_returns_only_detached_canonical_feedback(tmp_path: Path) -> None:
    report = _report()
    report["private_prompt"] = "must never be rendered"
    report["rollout"] = {"reasoning": "must never be rendered"}
    path = tmp_path / "report.json"
    _write_report(path, report)

    inspected = _inspect(path)

    assert inspected == _feedback()
    rendered = dumps_summary(inspected)
    assert "private_prompt" not in rendered
    assert "rollout" not in rendered
    assert "reasoning" not in rendered
    assert "r123" not in rendered
    assert "gpt-5.6" not in rendered


def test_cli_stdout_is_exactly_one_canonical_summary(tmp_path: Path) -> None:
    path = tmp_path / "report.json"
    _write_report(path, _report())
    output = BytesIO()

    assert (
        inspect_cli.main(
            [
                str(path),
                "--round",
                ROUND,
                "--model",
                MODEL,
                "--effort",
                EFFORT,
                "--timeout-seconds",
                str(TIMEOUT),
            ],
            output=output,
        )
        == 0
    )

    assert output.getvalue() == dumps_summary(_feedback()).encode("utf-8") + b"\n"


@pytest.mark.parametrize(
    ("path", "value"),
    (
        (("status",), "complete"),
        (("candidate_outcome",), "failed_no_candidate"),
        (("uses_real_llm",), False),
        (("sections", "preflight_receipt", "binding"), "pending"),
        (("sections", "database_cleanup", "status"), "failed"),
        (("sections", "database_cleanup", "database_absent"), False),
        (("workflow", "status"), "awaiting_review"),
        (
            ("workflow", "workflow_failure", "classification"),
            "workflow_infrastructure",
        ),
        (("workflow", "candidate", "digest"), "0" * 64),
        (
            (
                "workflow",
                "candidate",
                "visibility_attestation",
                "candidate_digest",
            ),
            "0" * 64,
        ),
        (("workflow", "revision_control", "candidate_digest"), "0" * 64),
        (("workflow", "revision_control", "fingerprint"), "0" * 64),
        (("workflow", "revision_control", "decision"), "continue"),
        (("workflow", "validation_feedback"), "{}"),
    ),
)
def test_inspection_fails_closed_on_unbound_evidence(
    tmp_path: Path,
    path: tuple[str, ...],
    value: object,
) -> None:
    report = _report()
    cursor: dict[str, object] = report
    for key in path[:-1]:
        nested = cursor[key]
        assert isinstance(nested, dict)
        cursor = nested
    cursor[path[-1]] = value
    report_path = tmp_path / "report.json"
    _write_report(report_path, report)

    with pytest.raises(
        ReportBoundValidationFeedbackError,
        match=REPORT_BOUND_VALIDATION_FEEDBACK_ERROR,
    ):
        _inspect(report_path)


@pytest.mark.parametrize(
    "message",
    (
        "request failed at https://example.test/private",
        "request failed at www.example.test/private",
        "request failed at images.cdn.example.test/private",
        "request failed at 127.0.0.1:20171",
        "proxy=http://example.test:8080",
        "copied from prior-round reasoning history",
    ),
)
def test_inspection_does_not_render_network_or_proxy_coordinates(
    tmp_path: Path,
    message: str,
) -> None:
    report = _report()
    feedback = base_summary(
        [
            invocation_diagnostic(
                candidate_error=[{"type": "RuntimeError", "message": message}]
            )
        ]
    )
    workflow = report["workflow"]
    assert isinstance(workflow, dict)
    workflow["validation_feedback"] = dumps_summary(feedback)
    revision = workflow["revision_control"]
    assert isinstance(revision, dict)
    revision["fingerprint"] = _fingerprint(feedback)
    report_path = tmp_path / "report.json"
    _write_report(report_path, report)

    with pytest.raises(ReportBoundValidationFeedbackError):
        _inspect(report_path)


def test_inspection_accepts_budget_stop_only_with_matching_host_contract(
    tmp_path: Path,
) -> None:
    report = _report()
    workflow = report["workflow"]
    assert isinstance(workflow, dict)
    workflow["workflow_failure"] = {
        "profile": "webarchiver-site-ai-workflow-failure-v1",
        "classification": "validation_revision_stopped",
    }
    revision = workflow["revision_control"]
    assert isinstance(revision, dict)
    revision.update(
        {
            "profile": "webarchiver-validation-revision-admission-v1",
            "decision": "stop_without_model",
            "reason": "minimum_viable_next_turn_unavailable",
        }
    )
    report_path = tmp_path / "report.json"
    _write_report(report_path, report)

    assert _inspect(report_path) == _feedback()


def test_inspection_accepts_visibility_audited_fallback_candidate(
    tmp_path: Path,
) -> None:
    report = _report()
    candidate = report["workflow"]["candidate"]  # type: ignore[index]
    assert isinstance(candidate, dict)
    candidate.pop("quality_signals")
    candidate["source"] = "last_static_and_visibility_audited_draft"
    report_path = tmp_path / "report.json"
    _write_report(report_path, report)

    assert _inspect(report_path) == _feedback()


def test_report_change_during_inspection_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_path = tmp_path / "report.json"
    _write_report(report_path, _report())
    real_check = inspection_module._require_loaded_report_unchanged

    def change_then_check(loaded: object) -> None:
        report_path.write_text("{}", encoding="utf-8")
        real_check(loaded)  # type: ignore[arg-type]

    monkeypatch.setattr(
        inspection_module,
        "_require_loaded_report_unchanged",
        change_then_check,
    )

    with pytest.raises(ReportBoundValidationFeedbackError):
        _inspect(report_path)


def test_cli_failure_is_fixed_and_never_echoes_report_content(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = deepcopy(_report())
    report["workflow"]["validation_feedback"] = "secret://must-not-echo"  # type: ignore[index]
    report_path = tmp_path / "report.json"
    _write_report(report_path, report)

    with pytest.raises(SystemExit) as raised:
        inspect_cli.main(
            [
                str(report_path),
                "--round",
                ROUND,
                "--model",
                MODEL,
                "--effort",
                EFFORT,
                "--timeout-seconds",
                str(TIMEOUT),
            ]
        )

    assert raised.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == REPORT_BOUND_VALIDATION_FEEDBACK_ERROR + "\n"
    assert "secret" not in captured.err
