from __future__ import annotations

from copy import deepcopy
from io import BytesIO
import json
from pathlib import Path

import pytest

from scripts import inspect_site_ai_report_knowledge as inspect_cli
from webarchiver.site_ai import (
    knowledge_review,
    report_bound_knowledge_inspection as inspection_module,
    review_assets,
)
from webarchiver.site_ai.report_bound_knowledge_inspection import (
    REPORT_BOUND_KNOWLEDGE_INSPECTION_ERROR,
    ReportBoundKnowledgeInspectionError,
    inspect_report_candidate_knowledge,
)
from webarchiver.site_ai.safe_report_projection import (
    REAL_GENERATION_REPORT_PROFILE,
)
from webarchiver.site_ai.resolver_boundary import (
    RESOLVER_CLEANUP_PROFILE,
    RESOLVER_CONFIG_GENERATION_PROFILE,
    RESOLVER_OBSERVATION_PROFILE,
    safe_resolver_config_generation_sha256,
)

ROUND = "r108-synthetic"
MODEL = "gpt-5.6-terra"
EFFORT = "max"
TIMEOUT = 5_400
SCOPE = "job-synthetic-review"
CONTENT = "# Reusable checkpointing\n\nPersist only completed atomic work."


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


def _snapshot_and_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, dict[str, object]]:
    scripts_root = tmp_path / "scripts"
    monkeypatch.setattr(review_assets, "scripts_root", lambda: scripts_root)
    baseline = review_assets.capture_candidate_knowledge_baseline(
        apex_domain_id=11,
        candidate_scope_id=SCOPE,
    )
    candidate_path = "candidate/principles/atomic-checkpoints.md"
    review_assets.write_candidate_knowledge(
        candidate_path,
        CONTENT,
        apex_domain_id=11,
        candidate_scope_id=SCOPE,
    )
    report_dir = tmp_path / "reports" / ROUND
    snapshot_root = report_dir / "candidate-knowledge-review"
    section = knowledge_review.capture_candidate_review_snapshot(
        snapshot_root,
        apex_domain_id=11,
        candidate_scope_id=SCOPE,
        candidate_baseline=baseline,
        captured_at="2026-08-11T00:00:00+00:00",
    )
    section["manifest"] = "candidate-knowledge-review/manifest.json"
    section["review_cli"] = "scripts/review_site_ai_candidate_knowledge.py"
    report = _report(section)
    report_path = report_dir / "report.json"
    _write_report(report_path, report)
    return report_path, snapshot_root, report


def _report(review: dict[str, object]) -> dict[str, object]:
    resolver_config = _resolver_config_generation()
    return {
        "profile": REAL_GENERATION_REPORT_PROFILE,
        "round": ROUND,
        "mode": "run",
          "model": MODEL,
          "reasoning_effort": EFFORT,
          "harness_sha256": "a" * 64,
        "generation_budget_profile": "time_only",
        "requested_limits": {"timeout_seconds": TIMEOUT},
        "started_at": "2026-08-11T00:00:00+00:00",
        "finished_at": "2026-08-11T00:00:01+00:00",
        "elapsed_seconds": 1.0,
        "uses_real_llm": True,
        "status": "complete",
        "candidate_outcome": "awaiting_review",
        "workflow": {
            "status": "awaiting_review",
            "host_validation_retries": 0,
        },
          "sections": {
              "preflight_receipt": {
                  "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
                  "status": "ready",
                  "binding": "verified",
                  "preflight_round": "r107-preflight",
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
            "candidate_knowledge_review": review,
            "candidate_knowledge_cleanup": {
                "status": "ready",
                "removed": True,
            },
        },
    }


def _write_report(path: Path, report: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report, ensure_ascii=False, allow_nan=False, sort_keys=True),
        encoding="utf-8",
    )


def _inspect(report_path: Path) -> dict[str, object]:
    return inspect_report_candidate_knowledge(
        report_path,
        expected_round=ROUND,
        expected_model=MODEL,
        expected_effort=EFFORT,
        expected_timeout_seconds=TIMEOUT,
    )


def test_report_bound_inspection_derives_snapshot_and_returns_review_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_path, _snapshot_root, report = _snapshot_and_report(tmp_path, monkeypatch)

    inspected = _inspect(report_path)

    review = report["sections"]["candidate_knowledge_review"]  # type: ignore[index]
    assert inspected["status"] == "ready"
    assert inspected["snapshot_sha256"] == review["snapshot_sha256"]  # type: ignore[index]
    assert inspected["candidate_baseline"] == review["candidate_baseline"]  # type: ignore[index]
    assert inspected["topics"] == [
        {
            "candidate_path": "candidate/principles/atomic-checkpoints.md",
            "candidate_sha256": review["candidate_topics"][0]["sha256"],  # type: ignore[index]
            "suggested_approved_path": "principles/atomic-checkpoints.md",
            "expected_approved_sha256": "absent",
            "content": CONTENT,
        }
    ]


def test_report_bound_inspection_rejects_pre_admission_before_snapshot_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_path, _snapshot_root, report = _snapshot_and_report(tmp_path, monkeypatch)
    report.update(
        {
            "uses_real_llm": False,
            "status": "failed",
            "candidate_outcome": "failed_no_candidate",
        }
    )
    report.pop("workflow")
    _write_report(report_path, report)

    def forbidden(*_args: object, **_kwargs: object) -> object:
        pytest.fail("pre-admission report reached candidate snapshot authority")

    monkeypatch.setattr(inspection_module.PackageTree, "capture", forbidden)

    with pytest.raises(
        ReportBoundKnowledgeInspectionError,
        match=REPORT_BOUND_KNOWLEDGE_INSPECTION_ERROR,
    ):
        _inspect(report_path)


@pytest.mark.parametrize(
    "mutation",
    (
        "review-extra",
        "review-missing",
        "cleanup-extra",
        "cleanup-not-removed",
        "snapshot-sha",
        "baseline-sha",
        "topic-path",
        "topic-sha",
        "topic-count",
        "topic-bytes",
    ),
)
def test_report_bound_inspection_rejects_unbound_report_summaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    report_path, _snapshot_root, report = _snapshot_and_report(tmp_path, monkeypatch)
    sections = report["sections"]
    assert isinstance(sections, dict)
    review = sections["candidate_knowledge_review"]
    assert isinstance(review, dict)
    cleanup = sections["candidate_knowledge_cleanup"]
    assert isinstance(cleanup, dict)
    if mutation == "review-extra":
        review["private"] = "/private/candidate/path"
    elif mutation == "review-missing":
        review.pop("review_cli")
    elif mutation == "cleanup-extra":
        cleanup["private"] = "secret"
    elif mutation == "cleanup-not-removed":
        cleanup["removed"] = False
    elif mutation == "snapshot-sha":
        review["snapshot_sha256"] = "0" * 64
    elif mutation == "baseline-sha":
        review["candidate_baseline"]["sha256"] = "0" * 64  # type: ignore[index]
    elif mutation == "topic-path":
        review["candidate_topics"][0]["path"] = "candidate/principles/other.md"  # type: ignore[index]
    elif mutation == "topic-sha":
        review["candidate_topics"][0]["sha256"] = "0" * 64  # type: ignore[index]
    elif mutation == "topic-count":
        review["topic_count"] = 0
    else:
        review["bytes"] = int(review["bytes"]) + 1
    _write_report(report_path, report)

    with pytest.raises(
        ReportBoundKnowledgeInspectionError,
        match=f"^{REPORT_BOUND_KNOWLEDGE_INSPECTION_ERROR}$",
    ):
        _inspect(report_path)


def test_report_bound_inspection_never_calls_promotion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_path, _snapshot_root, _report_document = _snapshot_and_report(
        tmp_path, monkeypatch
    )
    monkeypatch.setattr(
        knowledge_review,
        "promote_candidate_review_snapshot",
        lambda *_args, **_kwargs: pytest.fail("promotion must not be called"),
    )

    assert _inspect(report_path)["status"] == "ready"


def test_report_bound_inspection_rejects_report_change_during_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_path, _snapshot_root, report = _snapshot_and_report(tmp_path, monkeypatch)
    inspect_snapshot = knowledge_review.inspect_candidate_review_snapshot

    def changing_report(*args: object, **kwargs: object) -> dict[str, object]:
        result = inspect_snapshot(*args, **kwargs)  # type: ignore[arg-type]
        report["message"] = "PRIVATE_REPORT_CHANGE"
        _write_report(report_path, report)
        return result

    monkeypatch.setattr(
        inspection_module,
        "inspect_candidate_review_snapshot",
        changing_report,
    )

    with pytest.raises(ReportBoundKnowledgeInspectionError):
        _inspect(report_path)


def test_report_bound_inspection_rejects_source_change_during_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_path, snapshot_root, _report_document = _snapshot_and_report(
        tmp_path, monkeypatch
    )
    source_topic = next((snapshot_root / "topics").rglob("*.md"))
    inspect_snapshot = knowledge_review.inspect_candidate_review_snapshot

    def changing_source(*args: object, **kwargs: object) -> dict[str, object]:
        result = inspect_snapshot(*args, **kwargs)  # type: ignore[arg-type]
        source_topic.write_text(CONTENT + "\nchanged\n", encoding="utf-8")
        return result

    monkeypatch.setattr(
        inspection_module,
        "inspect_candidate_review_snapshot",
        changing_source,
    )

    with pytest.raises(ReportBoundKnowledgeInspectionError):
        _inspect(report_path)


@pytest.mark.parametrize("malformation", ("symlink", "extra"))
def test_report_bound_inspection_rejects_unsafe_or_unmanifested_snapshot_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    malformation: str,
) -> None:
    report_path, snapshot_root, _report_document = _snapshot_and_report(
        tmp_path, monkeypatch
    )
    if malformation == "symlink":
        (snapshot_root / "topics" / "unsafe-link").symlink_to(
            snapshot_root / "manifest.json"
        )
    else:
        (snapshot_root / "topics" / "extra.md").write_text(
            "unmanifested",
            encoding="utf-8",
        )

    with pytest.raises(ReportBoundKnowledgeInspectionError):
        _inspect(report_path)


@pytest.mark.parametrize(
    "payload",
    (
        b'{"duplicate":1,"duplicate":2}',
        b'{"number":NaN}',
        b"[" * 1_100 + b"]" * 1_100,
    ),
)
def test_report_bound_inspection_rejects_malformed_report_json(
    tmp_path: Path,
    payload: bytes,
) -> None:
    report_path = tmp_path / "synthetic" / "report.json"
    report_path.parent.mkdir()
    report_path.write_bytes(payload)

    with pytest.raises(ReportBoundKnowledgeInspectionError):
        _inspect(report_path)


def test_report_bound_inspection_rejects_oversized_report(
    tmp_path: Path,
) -> None:
    report_path = tmp_path / "synthetic" / "report.json"
    report_path.parent.mkdir()
    with report_path.open("wb") as handle:
        handle.truncate(8 * 1024 * 1024 + 1)

    with pytest.raises(ReportBoundKnowledgeInspectionError):
        _inspect(report_path)


def test_report_bound_cli_has_only_report_identity_inputs_and_fixed_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = inspect_cli.build_parser()
    assert {action.dest for action in parser._actions} == {
        "help",
        "report",
        "round",
        "model",
        "effort",
        "timeout_seconds",
    }
    help_text = parser.format_help().casefold()
    for forbidden in ("manifest", "digest", "jsonpath", "promote", "network"):
        assert forbidden not in help_text

    private_path = tmp_path / "PRIVATE_REPORT_PATH.json"
    output = BytesIO()
    with pytest.raises(SystemExit) as raised:
        inspect_cli.main(
            [
                str(private_path),
                "--round",
                ROUND,
                "--model",
                MODEL,
                "--effort",
                EFFORT,
                "--timeout-seconds",
                str(TIMEOUT),
                "--manifest",
                "/private/manifest.json",
            ],
            output=output,
        )
    assert raised.value.code == 2
    assert output.getvalue() == b""
    error = capsys.readouterr().err
    assert error == REPORT_BOUND_KNOWLEDGE_INSPECTION_ERROR + "\n"
    assert str(private_path) not in error
    assert "/private/manifest.json" not in error


def test_report_bound_cli_emits_canonical_inspection_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report_path, _snapshot_root, _report_document = _snapshot_and_report(
        tmp_path, monkeypatch
    )
    output = BytesIO()

    assert (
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
            ],
            output=output,
        )
        == 0
    )
    parsed = json.loads(output.getvalue())
    assert parsed["status"] == "ready"
    assert parsed["topics"][0]["content"] == CONTENT
    assert output.getvalue().endswith(b"\n")
    assert b"candidate-knowledge-review/manifest.json" not in output.getvalue()
