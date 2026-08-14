from __future__ import annotations

import copy
import hashlib
from itertools import permutations
import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import benchmark_site_ai_real_generation as benchmark
from webarchiver.site_ai.agent_reference import REFERENCE_PROFILE
from webarchiver.site_ai.candidate_visibility import (
    CANDIDATE_VISIBILITY_ATTESTATION_KEY,
    CANDIDATE_VISIBILITY_ATTESTATION_PROFILE,
    attest_candidate_visibility,
)
from webarchiver.site_ai.package_tree import (
    REGULAR_FILE_MODE,
    PackageTree,
    PackageTreeEntry,
)
from webarchiver.site_ai.resolver_boundary import (
    resolver_cleanup_receipt,
    resolver_static_receipt,
)


def _preflight_limits(
    *,
    timeout_seconds: int = 5400,
) -> dict[str, int]:
    return {"timeout_seconds": timeout_seconds}


def _ready_candidate_reset_receipt(
    *,
    removed_previous_candidate: bool = False,
) -> dict[str, object]:
    return {
        "status": "ready",
        "removed_previous_candidate": removed_previous_candidate,
        "candidate_absent": True,
    }


def _valid_preflight_report(
    *,
    round_name: str = "receipt-preflight",
    model: str = "gpt-5.6-luna",
    effort: str = "max",
    requested_limits: dict[str, int] | None = None,
) -> dict[str, object]:
    resolver_config = resolver_static_receipt()
    resolver_config_sha256 = __import__(
        "webarchiver.site_ai.resolver_boundary",
        fromlist=["safe_resolver_config_generation_sha256"],
    ).safe_resolver_config_generation_sha256(resolver_config)
    assert resolver_config_sha256 is not None
    resolver_observation = {
        "status": "ready",
        "profile": "webarchiver-site-ai-resolver-observation-v1",
        "config_generation_sha256": resolver_config_sha256,
        "activation_id_sha256": "c" * 64,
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
    return {
        "profile": benchmark.PROFILE,
        "round": round_name,
        "mode": "preflight",
        "status": "ready",
        "uses_real_llm": False,
        "model": model,
        "reasoning_effort": effort,
        "harness_sha256": "e" * 64,
        "generation_budget_profile": "time_only",
        "requested_limits": requested_limits or _preflight_limits(),
        "apex_id": 7,
        "database_before": {"tables": {}},
        "started_at": "2026-08-10T00:00:00+00:00",
        "finished_at": "2026-08-10T00:00:01+00:00",
        "elapsed_seconds": 1.0,
        "sections": {
            "agent_preflight": {"status": "ready"},
            "reference": {
                "status": "ready",
                "profile": REFERENCE_PROFILE,
                "file_count": 325,
                "bytes": 4_390_895,
                "aggregate_sha256": "a" * 64,
                "model_binding": "not_invoked",
            },
            "approved_knowledge": {
                "status": "ready",
                "files": 7,
                "bytes": 12_345,
                "forbidden_hits": [],
                "aggregate_sha256": "b" * 64,
                "runtime_binding": "verified",
            },
            "database_cleanup": {
                "profile": "webarchiver-site-ai-database-cleanup-v1",
                "status": "ready",
                "database_absent": True,
                "roles_absent": True,
                "verified_role_count": 4,
            },
            "candidate_reset": _ready_candidate_reset_receipt(),
            "cgroup": {"status": "ready"},
            "migration": {"status": "ready"},
            "network": {"status": "ready"},
            "resolver_config_generation": resolver_config,
            "resolver_observation": resolver_observation,
            "resolver_cleanup": resolver_cleanup_receipt(ready=True),
            "runtime": {"status": "ready"},
        },
    }


def _write_preflight_report(
    root: Path,
    report: dict[str, object],
    *,
    round_name: str = "receipt-preflight",
) -> bytes:
    encoded = (json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n").encode()
    directory = root / ".artifacts" / "site-ai-real-generation" / round_name
    directory.mkdir(parents=True)
    (directory / "report.json").write_bytes(encoded)
    return encoded


def test_benchmark_import_defers_runtime_settings_until_environment_binding() -> None:
    source = r"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy.engine import make_url

from scripts import benchmark_site_ai_real_generation as benchmark

from webarchiver.settings import get_settings

assert "webarchiver.db.session" not in sys.modules
assert get_settings.cache_info().currsize == 0

app_url = "postgresql+psycopg://benchmark_app:pw@localhost/benchmark"
data_url = "postgresql+psycopg://benchmark_data:pw@localhost/benchmark"
control_url = "postgresql+psycopg://benchmark_control:pw@localhost/benchmark"
fixture = SimpleNamespace(
    app_url=app_url,
    owner="benchmark_owner",
    data_url=data_url,
    control_url=control_url,
)
root = Path("/tmp/webarchiver-benchmark-import-boundary")
paths = SimpleNamespace(
    package_store=root / "packages",
    agent_runs=root / "agent-runs",
    invocation_state=root / "invocations",
    artifacts=root / "artifacts",
)
benchmark._configure_environment(
    fixture,
    paths,
    model="gpt-test",
    effort="high",
    timeout_seconds=60,
)

from webarchiver.site_ai import runtime_dependencies

settings = get_settings()
assert settings.database_url == app_url
assert settings.database_owner_role == fixture.owner
assert settings.site_ai_data_database_url == data_url
assert settings.site_ai_backend_control_database_url == control_url
assert runtime_dependencies.engine.url == make_url(app_url)
assert runtime_dependencies.SessionLocal.kw["bind"] is runtime_dependencies.engine
assert tuple(
    runtime_dependencies._database_role(value)
    for value in (app_url, control_url, data_url)
) == ("benchmark_app", "benchmark_control", "benchmark_data")
assert os.environ["PYTHONDONTWRITEBYTECODE"] == "1"
assert "PYTHONPYCACHEPREFIX" not in os.environ
runtime_dependencies._require_distinct_execution_roles(
    settings.database_url,
    settings.site_ai_backend_control_database_url,
    settings.site_ai_data_database_url,
)
runtime_dependencies._require_same_database_target(
    application_url=settings.database_url,
    control_url=settings.site_ai_backend_control_database_url,
    data_url=settings.site_ai_data_database_url,
)
runtime_dependencies.engine.dispose()
"""
    environment = os.environ.copy()
    environment.update(
        {
            "WEBARCHIVER_DATABASE_URL": (
                "postgresql+psycopg://stale_app:pw@localhost/stale"
            ),
            "WEBARCHIVER_DATABASE_OWNER_ROLE": "stale_owner",
            "WEBARCHIVER_SITE_AI_DATA_DATABASE_URL": (
                "postgresql+psycopg://stale_data:pw@localhost/stale"
            ),
            "WEBARCHIVER_SITE_AI_BACKEND_CONTROL_DATABASE_URL": (
                "postgresql+psycopg://stale_control:pw@localhost/stale"
            ),
        }
    )
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONPYCACHEPREFIX"] = "/tmp/site-ai-import-boundary-sentinel"

    completed = subprocess.run(
        [sys.executable, "-B", "-c", source],
        cwd=benchmark.REPO_ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_time_only_environment_clears_all_non_time_generation_budgets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "environ", os.environ.copy())
    for name in (
        "WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE",
        "WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS",
        "WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS",
    ):
        monkeypatch.setenv(name, "pre-test-sentinel")
    inherited = (
        "WEBARCHIVER_SITE_AI_CODEX_INCOMPLETE_RESUME_LIMIT",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_TOOL_CALLS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_EXEC_ATTEMPTS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_CUMULATIVE_TOTAL_TOKENS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_MAX_UNCACHED_INPUT_OUTPUT_TOKENS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_PROGRESS_TIMEOUT_SECONDS",
        "WEBARCHIVER_SITE_AI_CODEX_STREAM_IDLE_AFTER_PROGRESS_TIMEOUT_SECONDS",
    )
    for name in inherited:
        monkeypatch.setenv(name, "inherited-must-not-apply")
    fixture = SimpleNamespace(
        app_url="postgresql://app@localhost/archive",
        owner="owner",
        data_url="postgresql://data@localhost/archive",
        control_url="postgresql://control@localhost/archive",
    )
    paths = SimpleNamespace(
        package_store=tmp_path / "packages",
        agent_runs=tmp_path / "runs",
        invocation_state=tmp_path / "invocations",
        artifacts=tmp_path / "artifacts",
    )

    benchmark._configure_environment(
        fixture,
        paths,
        model="gpt-5.6-luna",
        effort="max",
        timeout_seconds=5400,
    )

    assert os.environ["WEBARCHIVER_SITE_AI_GENERATION_BUDGET_PROFILE"] == "time_only"
    assert os.environ["WEBARCHIVER_LLM_CLI_TIMEOUT_SECONDS"] == "5400"
    assert (
        os.environ["WEBARCHIVER_SITE_AI_AUTONOMOUS_SESSION_TIMEOUT_SECONDS"] == "5400"
    )
    assert all(name not in os.environ for name in inherited)


def test_configure_environment_scrubs_retired_matrix_receipt_authority(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "environ", os.environ.copy())
    retired_name = "WEBARCHIVER_SITE_AI_MATRIX_UNLOCK_RECEIPT"
    monkeypatch.setenv(retired_name, "/PRIVATE/forged-receipt.json")
    fixture = SimpleNamespace(
        app_url="postgresql://app@localhost/archive",
        owner="owner",
        data_url="postgresql://data@localhost/archive",
        control_url="postgresql://control@localhost/archive",
    )
    paths = SimpleNamespace(
        package_store=tmp_path / "packages",
        agent_runs=tmp_path / "runs",
        invocation_state=tmp_path / "invocations",
        artifacts=tmp_path / "artifacts",
    )

    benchmark._configure_environment(
        fixture,
        paths,
        model="gpt-5.6-luna",
        effort="max",
        timeout_seconds=5400,
    )

    assert retired_name not in os.environ


def test_direct_benchmark_entrypoint_disables_bytecode_without_dash_b(
    tmp_path: Path,
) -> None:
    isolated = tmp_path / "isolated"
    shutil.copytree(
        benchmark.SOURCE_ROOT,
        isolated / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    (isolated / "scripts").mkdir()
    shutil.copy2(
        benchmark.REPO_ROOT / "scripts" / "benchmark_site_ai_real_generation.py",
        isolated / "scripts" / "benchmark_site_ai_real_generation.py",
    )
    environment = os.environ.copy()
    environment.pop("PYTHONDONTWRITEBYTECODE", None)
    environment.pop("PYTHONPYCACHEPREFIX", None)

    assert list((isolated / "src").rglob("*.py[co]")) == []
    assert list((isolated / "src").rglob("__pycache__")) == []
    assert list((isolated / "scripts").rglob("*.py[co]")) == []
    assert list((isolated / "scripts").rglob("__pycache__")) == []

    completed = subprocess.run(
        [
            sys.executable,
            str(isolated / "scripts" / "benchmark_site_ai_real_generation.py"),
            "--help",
        ],
        cwd=isolated,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert list((isolated / "src").rglob("*.py[co]")) == []
    assert list((isolated / "src").rglob("__pycache__")) == []
    assert list((isolated / "scripts").rglob("*.py[co]")) == []
    assert list((isolated / "scripts").rglob("__pycache__")) == []


def _nested_mapping_keys(value: object) -> set[str]:
    keys: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                keys.add(key)
            keys.update(_nested_mapping_keys(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            keys.update(_nested_mapping_keys(item))
    return keys


def _database_fixture() -> benchmark.DatabaseFixture:
    return benchmark.DatabaseFixture(
        name="wa_eval_abcdef123456",
        owner="wa_owner_abcdef123456",
        app="wa_app_abcdef123456",
        data="wa_data_abcdef123456",
        control="wa_control_abcdef123456",
        app_password="app-secret",
        data_password="data-secret",
        control_password="control-secret",
    )


def _ready_cleanup_receipt() -> dict[str, object]:
    return {
        "profile": "webarchiver-site-ai-database-cleanup-v1",
        "status": "ready",
        "database_absent": True,
        "roles_absent": True,
        "verified_role_count": 4,
    }


def test_database_cleanup_receipt_validator_accepts_exact_receipt() -> None:
    receipt = _ready_cleanup_receipt()

    assert benchmark._validated_database_cleanup_receipt(receipt) == receipt


@pytest.mark.parametrize(
    "case",
    (
        "database_absent_int",
        "roles_absent_int",
        "verified_role_count_float",
        "extra_key",
        "missing_key",
    ),
)
def test_database_cleanup_receipt_validator_rejects_type_and_shape_masquerades(
    case: str,
) -> None:
    receipt = _ready_cleanup_receipt()
    if case == "database_absent_int":
        receipt["database_absent"] = 1
    elif case == "roles_absent_int":
        receipt["roles_absent"] = 1
    elif case == "verified_role_count_float":
        receipt["verified_role_count"] = 4.0
    elif case == "extra_key":
        receipt["unexpected"] = "ignored-by-dict-equality"
    else:
        del receipt["roles_absent"]

    with pytest.raises(ValueError, match="cleanup receipt"):
        benchmark._validated_database_cleanup_receipt(receipt)


def _finalization_test_paths(tmp_path: Path) -> benchmark.RoundPaths:
    root = tmp_path / "round-root"
    report_dir = tmp_path / "report"
    root.mkdir()
    report_dir.mkdir()
    return benchmark.RoundPaths(
        root=root,
        package_store=root / "packages",
        agent_runs=root / "agent-runs",
        invocation_state=root / "invocations",
        artifacts=root / "artifacts",
        report_dir=report_dir,
    )


def test_database_fixture_cleanup_verifies_database_and_roles_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []
    responses = iter(("", "0|0\n"))

    def run_psql(sql: str, *, database: str = "postgres") -> str:
        calls.append((sql, database))
        return next(responses)

    monkeypatch.setattr(benchmark, "_run_psql", run_psql)
    fixture = _database_fixture()

    receipt = fixture.cleanup()

    assert receipt == {
        "profile": "webarchiver-site-ai-database-cleanup-v1",
        "status": "ready",
        "database_absent": True,
        "roles_absent": True,
        "verified_role_count": 4,
    }
    assert len(calls) == 2
    assert "DROP DATABASE IF EXISTS" in calls[0][0]
    assert "DROP ROLE IF EXISTS" in calls[0][0]
    assert "pg_database" in calls[1][0]
    assert "pg_roles" in calls[1][0]
    assert all(
        secret not in "".join(sql for sql, _database in calls)
        for secret in (
            fixture.app_password,
            fixture.data_password,
            fixture.control_password,
        )
    )
    assert fixture.name not in json.dumps(receipt, sort_keys=True)


def test_database_fixture_cleanup_fails_closed_when_absence_is_unverified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = iter(("", "0|1\n"))
    monkeypatch.setattr(
        benchmark,
        "_run_psql",
        lambda _sql, *, database="postgres": next(responses),
    )

    with pytest.raises(RuntimeError, match="cleanup verification failed"):
        _database_fixture().cleanup()


def _sealed_candidate_receipt() -> dict[str, object]:
    digest = "a" * 64
    return {
        "digest": digest,
        "file_count": 2,
        "bytes": 2,
        "files": ["lifecycle.py", "router.py"],
        CANDIDATE_VISIBILITY_ATTESTATION_KEY: {
            "profile": CANDIDATE_VISIBILITY_ATTESTATION_PROFILE,
            "candidate_digest": digest,
            "file_count": 2,
            "bytes": 2,
            "audit": {
                "profile": "webarchiver-model-visibility-audit-v2",
                "passed": True,
                "violation_count": 0,
                "category_counts": {},
                "detector_counts": {},
                "source_class_counts": {"model_authored_source": 2},
                "checked_sources": 2,
                "checked_chars": 2,
            },
        },
        "quality_signals": {
            "fetch_time": True,
            "durable_progress": False,
            "deduplication": True,
            "periodic_entrypoint": False,
            "artifact_handling": False,
        },
    }


def _audited_draft_receipt() -> dict[str, object]:
    receipt = {
        key: value
        for key, value in _sealed_candidate_receipt().items()
        if key != "quality_signals"
    }
    receipt["source"] = "last_static_and_visibility_audited_draft"
    return receipt


def _awaiting_review_workflow() -> dict[str, object]:
    candidate = _sealed_candidate_receipt()
    return {
        "status": "awaiting_review",
        "job_id": 11,
        "job": {
            "job_id": 11,
            "state": "awaiting_review",
            "claim_epoch": 3,
            "candidate_digest": candidate["digest"],
            "review": {
                "matches_candidate": True,
                "candidate_digest": candidate["digest"],
                "reviewed_epoch": 3,
            },
        },
        "candidate": candidate,
    }


@pytest.mark.parametrize(
    ("workflow", "expected"),
    [
        (
            _awaiting_review_workflow(),
            "awaiting_review",
        ),
        (
            {"status": "awaiting_review", "candidate": {}},
            "failed_no_candidate",
        ),
        ({"status": "refused"}, "refused_no_candidate"),
        (
            {"status": "refused", "candidate": _audited_draft_receipt()},
            "refused_with_audited_draft",
        ),
        ({"status": "failed"}, "failed_no_candidate"),
        (
            {"status": "failed", "candidate": _sealed_candidate_receipt()},
            "failed_with_audited_draft",
        ),
        (
            {
                "status": "refused",
                "candidate": {
                    **_audited_draft_receipt(),
                    "files": ["../router.py", "lifecycle.py"],
                },
            },
            "failed_no_candidate",
        ),
        (
            {
                **_awaiting_review_workflow(),
                "job_id": 12,
            },
            "failed_with_audited_draft",
        ),
        (
            {
                **_awaiting_review_workflow(),
                "job": {
                    **_awaiting_review_workflow()["job"],
                    "candidate_digest": "b" * 64,
                },
            },
            "failed_with_audited_draft",
        ),
        (
            {
                **_awaiting_review_workflow(),
                "job_id": 1,
                "job": {
                    **_awaiting_review_workflow()["job"],
                    "job_id": True,
                },
            },
            "failed_with_audited_draft",
        ),
        (
            {
                **_awaiting_review_workflow(),
                "job": {
                    **_awaiting_review_workflow()["job"],
                    "claim_epoch": 1,
                    "review": {
                        **_awaiting_review_workflow()["job"]["review"],
                        "reviewed_epoch": True,
                    },
                },
            },
            "failed_with_audited_draft",
        ),
    ],
)
def test_candidate_outcome_distinguishes_harness_completion_from_candidate(
    workflow: dict[str, object],
    expected: str,
) -> None:
    assert benchmark._candidate_outcome(workflow) == expected


def test_workflow_failure_projection_uses_only_exact_host_exception_types() -> None:
    from webarchiver.site_ai.workflow_runner import (
        ValidationRevisionBudgetStop,
        ValidationStateNoProgress,
    )

    no_progress = ValidationStateNoProgress(
        candidate_digest="a" * 64,
        validation_fingerprint="b" * 64,
        validation_feedback="opaque dynamic feedback",
        failure_types=("SecretCandidateFailure",),
        reason="same_validation_failure_after_candidate_delta",
    )
    budget_stop = ValidationRevisionBudgetStop(
        candidate_digest="a" * 64,
        validation_fingerprint="b" * 64,
        validation_feedback="opaque dynamic feedback",
        failure_types=("SecretCandidateFailure",),
    )

    assert benchmark._trusted_workflow_failure_projection(no_progress) == {
        "profile": "webarchiver-site-ai-workflow-failure-v1",
        "classification": "validation_no_progress",
    }
    assert benchmark._trusted_workflow_failure_projection(budget_stop) == {
        "profile": "webarchiver-site-ai-workflow-failure-v1",
        "classification": "validation_revision_stopped",
    }

    class ForgedValidationStateNoProgress(ValidationStateNoProgress):
        pass

    forged = ForgedValidationStateNoProgress(
        candidate_digest="a" * 64,
        validation_fingerprint="b" * 64,
        validation_feedback="opaque dynamic feedback",
        failure_types=(),
        reason="exact_candidate_validation_state_cycle",
    )
    assert benchmark._trusted_workflow_failure_projection(forged) == {
        "profile": "webarchiver-site-ai-workflow-failure-v1",
        "classification": "unknown",
    }


def test_finalization_failure_priority_keeps_database_cleanup_authoritative() -> None:
    failure_kinds = (
        "ReportFinalizationFailure",
        "AgentRunExportFailure",
        "ResolverCleanupFailure",
        "DatabaseCleanupFailure",
    )
    for ordering in permutations(failure_kinds):
        report: dict[str, object] = {}
        for error_kind in ordering:
            benchmark._mark_finalization_failure(report, error_kind)
        assert report == {
            "status": "failed",
            "error_kind": "DatabaseCleanupFailure",
            "message": "evaluation finalization failed",
        }


def test_resolver_cleanup_failure_does_not_mask_primary_body_failure() -> None:
    report: dict[str, object] = {
        "status": "failed",
        "error_kind": "ResolverBoundaryError",
        "message": "resolver namespace entry failed",
    }

    benchmark._mark_finalization_failure(report, "ResolverCleanupFailure")

    assert report == {
        "status": "failed",
        "error_kind": "ResolverBoundaryError",
        "message": "resolver namespace entry failed",
    }


def test_final_fixture_cleanup_rejects_equality_masquerading_receipt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _finalization_test_paths(tmp_path)
    receipt = _ready_cleanup_receipt()
    receipt["database_absent"] = 1
    receipt["verified_role_count"] = 4.0
    fixture = SimpleNamespace(cleanup=lambda: receipt)
    written: list[dict[str, object]] = []
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        staticmethod(lambda: fixture),
    )
    monkeypatch.setattr(
        benchmark.RoundPaths,
        "allocate",
        staticmethod(lambda _round_name: paths),
    )
    monkeypatch.setattr(
        benchmark,
        "_prepare_cgroup_root",
        lambda: (_ for _ in ()).throw(RuntimeError("body failed")),
    )
    monkeypatch.setattr(
        benchmark,
        "_finalize_candidate_knowledge_review",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(benchmark.gc, "collect", lambda: 0)
    monkeypatch.setattr(
        benchmark,
        "_write_json",
        lambda _path, report: written.append(copy.deepcopy(report)),
    )

    report = benchmark.run_round(
        round_name="cleanup-masquerade",
        mode="preflight",
        model="gpt-5.6-luna",
        effort="max",
        timeout_seconds=5400,
    )

    assert report["error_kind"] == "DatabaseCleanupFailure"
    assert written[-1]["sections"]["database_cleanup"] == {
        "profile": "webarchiver-site-ai-database-cleanup-v1",
        "status": "failed",
        "database_absent": False,
        "roles_absent": False,
        "verified_role_count": 0,
    }


def test_body_base_exception_remains_primary_when_cleanup_raises_base_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _finalization_test_paths(tmp_path)
    cleanup_calls: list[str] = []

    def cleanup() -> dict[str, object]:
        cleanup_calls.append("cleanup")
        raise SystemExit("cleanup interrupted")

    fixture = SimpleNamespace(cleanup=cleanup)
    written: list[dict[str, object]] = []
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        staticmethod(lambda: fixture),
    )
    monkeypatch.setattr(
        benchmark.RoundPaths,
        "allocate",
        staticmethod(lambda _round_name: paths),
    )
    monkeypatch.setattr(
        benchmark,
        "_prepare_cgroup_root",
        lambda: (_ for _ in ()).throw(KeyboardInterrupt("body interrupted")),
    )
    monkeypatch.setattr(
        benchmark,
        "_finalize_candidate_knowledge_review",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(benchmark.gc, "collect", lambda: 0)
    monkeypatch.setattr(
        benchmark,
        "_write_json",
        lambda _path, report: written.append(copy.deepcopy(report)),
    )

    with pytest.raises(KeyboardInterrupt, match="body interrupted"):
        benchmark.run_round(
            round_name="base-primary",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="max",
            timeout_seconds=5400,
        )

    assert cleanup_calls == ["cleanup"]
    assert written[-1]["error_kind"] == "DatabaseCleanupFailure"
    assert written[-1]["sections"]["database_cleanup"]["status"] == "failed"
    assert not paths.root.exists()


def test_report_write_failure_does_not_replace_body_base_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _finalization_test_paths(tmp_path)
    cleanup_calls: list[str] = []

    def cleanup() -> dict[str, object]:
        cleanup_calls.append("cleanup")
        return _ready_cleanup_receipt()

    fixture = SimpleNamespace(cleanup=cleanup)
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        staticmethod(lambda: fixture),
    )
    monkeypatch.setattr(
        benchmark.RoundPaths,
        "allocate",
        staticmethod(lambda _round_name: paths),
    )
    monkeypatch.setattr(
        benchmark,
        "_prepare_cgroup_root",
        lambda: (_ for _ in ()).throw(KeyboardInterrupt("body interrupted")),
    )
    monkeypatch.setattr(
        benchmark,
        "_finalize_candidate_knowledge_review",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(benchmark.gc, "collect", lambda: 0)
    monkeypatch.setattr(
        benchmark,
        "_write_json",
        lambda *_args: (_ for _ in ()).throw(OSError("report write failed")),
    )

    with pytest.raises(KeyboardInterrupt, match="body interrupted"):
        benchmark.run_round(
            round_name="write-primary",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="max",
            timeout_seconds=5400,
        )

    assert cleanup_calls == ["cleanup"]
    assert not paths.root.exists()


def test_failure_report_base_exception_remains_primary_during_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _finalization_test_paths(tmp_path)
    cleanup_calls: list[str] = []

    def cleanup() -> dict[str, object]:
        cleanup_calls.append("cleanup")
        raise SystemExit("cleanup interrupted")

    fixture = SimpleNamespace(cleanup=cleanup)
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        staticmethod(lambda: fixture),
    )
    monkeypatch.setattr(
        benchmark.RoundPaths,
        "allocate",
        staticmethod(lambda _round_name: paths),
    )
    monkeypatch.setattr(
        benchmark,
        "_prepare_cgroup_root",
        lambda: (_ for _ in ()).throw(RuntimeError("body failed")),
    )
    monkeypatch.setattr(
        benchmark,
        "_update_report_from_failure",
        lambda *_args: (_ for _ in ()).throw(
            KeyboardInterrupt("failure report interrupted")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_finalize_candidate_knowledge_review",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(benchmark.gc, "collect", lambda: 0)
    monkeypatch.setattr(benchmark, "_write_json", lambda *_args: None)

    with pytest.raises(KeyboardInterrupt, match="failure report interrupted"):
        benchmark.run_round(
            round_name="failure-report-primary",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="max",
            timeout_seconds=5400,
        )

    assert cleanup_calls == ["cleanup"]
    assert not paths.root.exists()


def test_failure_report_surfaces_incomplete_candidate_copy_cleanup() -> None:
    error = OSError("candidate copy failed")
    setattr(error, "_site_ai_candidate_copy_cleanup_incomplete", True)
    report: dict[str, object] = {}

    benchmark._update_report_from_failure(report, error)

    assert report["candidate_copy_cleanup"] == "incomplete"


def test_finalizer_base_exception_is_rethrown_when_body_has_no_base_exception(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _finalization_test_paths(tmp_path)
    cleanup_calls: list[str] = []

    def cleanup() -> dict[str, object]:
        cleanup_calls.append("cleanup")
        raise SystemExit("cleanup interrupted")

    fixture = SimpleNamespace(cleanup=cleanup)
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        staticmethod(lambda: fixture),
    )
    monkeypatch.setattr(
        benchmark.RoundPaths,
        "allocate",
        staticmethod(lambda _round_name: paths),
    )
    monkeypatch.setattr(
        benchmark,
        "_prepare_cgroup_root",
        lambda: (_ for _ in ()).throw(RuntimeError("body failed")),
    )
    monkeypatch.setattr(
        benchmark,
        "_finalize_candidate_knowledge_review",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(benchmark.gc, "collect", lambda: 0)
    monkeypatch.setattr(benchmark, "_write_json", lambda *_args: None)

    with pytest.raises(SystemExit, match="cleanup interrupted"):
        benchmark.run_round(
            round_name="finalizer-base",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="max",
            timeout_seconds=5400,
        )

    assert cleanup_calls == ["cleanup"]
    assert not paths.root.exists()


def test_temporary_root_cleanup_failure_is_recorded_before_report_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _finalization_test_paths(tmp_path)
    fixture = SimpleNamespace(cleanup=_ready_cleanup_receipt)
    written: list[dict[str, object]] = []
    remove_tree = shutil.rmtree

    def fail_round_root(path: object, *args: object, **kwargs: object) -> None:
        if Path(path) == paths.root:
            raise OSError("synthetic root cleanup failure")
        remove_tree(path, *args, **kwargs)

    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        staticmethod(lambda: fixture),
    )
    monkeypatch.setattr(
        benchmark.RoundPaths,
        "allocate",
        staticmethod(lambda _round_name: paths),
    )
    monkeypatch.setattr(
        benchmark,
        "_prepare_cgroup_root",
        lambda: (_ for _ in ()).throw(RuntimeError("body failed")),
    )
    monkeypatch.setattr(
        benchmark,
        "_finalize_candidate_knowledge_review",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(benchmark.gc, "collect", lambda: 0)
    monkeypatch.setattr(benchmark.shutil, "rmtree", fail_round_root)
    monkeypatch.setattr(
        benchmark,
        "_write_json",
        lambda _path, report: written.append(copy.deepcopy(report)),
    )

    report = benchmark.run_round(
        round_name="root-cleanup-failure",
        mode="preflight",
        model="gpt-5.6-luna",
        effort="max",
        timeout_seconds=5400,
    )

    assert report["status"] == "failed"
    assert report["error_kind"] == "ReportFinalizationFailure"
    assert written[-1]["error_kind"] == "ReportFinalizationFailure"
    assert paths.root.exists()


def test_benchmark_reference_binding_is_digest_exact_and_fail_closed(
    tmp_path: Path,
) -> None:
    digest = "a" * 64
    section: dict[str, object] = {"model_binding": "not_attested"}
    prepared = benchmark.PreparedReferenceSnapshot(
        root=tmp_path,
        sha256=digest,
        section=section,
    )
    generator = SimpleNamespace(
        last_reference_snapshot={
            "status": "ok",
            "profile": "reference-v1",
            "sha256": digest,
            "manifest_sha256": "b" * 64,
        }
    )

    benchmark._bind_reference_snapshot_use(prepared, generator)

    assert section["model_binding"] == "verified"
    assert section["model_snapshot"] == {
        "profile": "reference-v1",
        "sha256": digest,
        "manifest_sha256": "b" * 64,
    }

    for reported in (None, {"sha256": "c" * 64}):
        with pytest.raises(RuntimeError, match="reference snapshot"):
            benchmark._bind_reference_snapshot_use(
                prepared,
                SimpleNamespace(last_reference_snapshot=reported),
            )


def test_reference_attestation_verifies_match_after_workflow_failure(
    tmp_path: Path,
) -> None:
    digest = "a" * 64
    section: dict[str, object] = {"model_binding": "not_attested"}
    prepared = benchmark.PreparedReferenceSnapshot(
        root=tmp_path,
        sha256=digest,
        section=section,
    )
    report: dict[str, object] = {
        "status": "failed",
        "uses_real_llm": True,
        "error_kind": "WorkflowFailure",
        "message": "original business failure",
    }

    benchmark._attest_reference_snapshot_use_for_report(
        report,
        prepared,
        SimpleNamespace(
            last_reference_snapshot={
                "profile": "reference-v1",
                "sha256": digest,
                "manifest_sha256": "b" * 64,
            }
        ),
    )

    assert report == {
        "status": "failed",
        "uses_real_llm": True,
        "error_kind": "WorkflowFailure",
        "message": "original business failure",
    }
    assert section == {
        "model_binding": "verified",
        "model_snapshot": {
            "profile": "reference-v1",
            "sha256": digest,
            "manifest_sha256": "b" * 64,
        },
    }


def test_reference_attestation_mismatch_does_not_mask_workflow_failure(
    tmp_path: Path,
) -> None:
    section: dict[str, object] = {
        "model_binding": "not_attested",
        "model_snapshot": {"sha256": "stale"},
    }
    prepared = benchmark.PreparedReferenceSnapshot(
        root=tmp_path,
        sha256="a" * 64,
        section=section,
    )
    report: dict[str, object] = {
        "status": "failed",
        "uses_real_llm": True,
        "error_kind": "WorkflowFailure",
        "message": "original business failure",
        "failure_type": "InvocationFailed",
    }

    benchmark._attest_reference_snapshot_use_for_report(
        report,
        prepared,
        SimpleNamespace(last_reference_snapshot={"sha256": "c" * 64}),
    )

    assert report == {
        "status": "failed",
        "uses_real_llm": True,
        "error_kind": "WorkflowFailure",
        "message": "original business failure",
        "failure_type": "InvocationFailed",
    }
    assert section == {
        "model_binding": "failed",
        "model_binding_error_kind": "ReferenceSnapshotAttestationFailed",
    }


def test_reference_attestation_mismatch_fails_successful_report(
    tmp_path: Path,
) -> None:
    section: dict[str, object] = {"model_binding": "not_attested"}
    prepared = benchmark.PreparedReferenceSnapshot(
        root=tmp_path,
        sha256="a" * 64,
        section=section,
    )
    report: dict[str, object] = {
        "status": "complete",
        "uses_real_llm": True,
    }

    benchmark._attest_reference_snapshot_use_for_report(
        report,
        prepared,
        SimpleNamespace(last_reference_snapshot={"sha256": "c" * 64}),
    )

    assert report == {
        "status": "failed",
        "uses_real_llm": True,
        "error_kind": "ReferenceSnapshotAttestationFailed",
        "message": "model generation reference snapshot attestation failed",
    }
    assert section == {
        "model_binding": "failed",
        "model_binding_error_kind": "ReferenceSnapshotAttestationFailed",
    }


def test_reference_attestation_hostile_snapshot_access_cannot_mask_workflow_failure(
    tmp_path: Path,
) -> None:
    class HostileGenerator:
        def __getattribute__(self, name: str) -> object:
            if name == "last_reference_snapshot":
                raise KeyboardInterrupt("hostile-attestation-secret")
            return super().__getattribute__(name)

    section: dict[str, object] = {"model_binding": "not_attested"}
    prepared = benchmark.PreparedReferenceSnapshot(
        root=tmp_path,
        sha256="a" * 64,
        section=section,
    )
    report: dict[str, object] = {
        "status": "failed",
        "uses_real_llm": True,
        "error_kind": "WorkflowFailure",
        "message": "original business failure",
    }

    benchmark._attest_reference_snapshot_use_for_report(
        report,
        prepared,
        HostileGenerator(),
    )

    assert report == {
        "status": "failed",
        "uses_real_llm": True,
        "error_kind": "WorkflowFailure",
        "message": "original business failure",
    }
    assert section == {
        "model_binding": "failed",
        "model_binding_error_kind": "ReferenceSnapshotAttestationFailed",
    }
    assert "hostile-attestation-secret" not in json.dumps(
        {"report": report, "section": section},
        sort_keys=True,
    )


def test_benchmark_agent_preflight_binds_the_prepared_runtime_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from webarchiver.site_ai import preflight

    prepared = benchmark.PreparedReferenceSnapshot(
        root=tmp_path / "reference",
        sha256="a" * 64,
        section={},
    )
    captured: dict[str, object] = {}

    def build(data_database_url, **kwargs):
        captured.update(
            {
                "data_database_url": data_database_url,
                **kwargs,
            }
        )
        return {"status": "ready"}

    monkeypatch.setattr(preflight, "build_site_ai_agent_preflight", build)

    assert benchmark._agent_preflight("postgresql://data", prepared) == {
        "status": "ready"
    }
    assert captured == {
        "data_database_url": "postgresql://data",
        "agent_reference_root": prepared.root,
        "agent_reference_sha256": prepared.sha256,
    }


def test_benchmark_extracts_host_only_invocation_trace_from_failure_cause() -> None:
    cause = RuntimeError("timeout: HTTP helper timed out")
    cause.site_ai_invocation_trace = (  # type: ignore[attr-defined]
        {
            "phase": "trial",
            "call_index": 4,
            "method": "http.get",
            "target_sha256": "b" * 64,
            "result": "timeout",
        },
    )
    failure = RuntimeError("validation repair stopped")
    failure.__cause__ = cause

    assert benchmark._failure_invocation_trace(failure) == [
        {
            "phase": "trial",
            "call_index": 4,
            "method": "http.get",
            "target_sha256": "b" * 64,
            "target_class": None,
            "route_id": None,
            "requested_timeout_seconds": None,
            "effective_timeout_seconds": None,
            "started_ms": None,
            "finished_ms": None,
            "elapsed_ms": None,
            "result": "timeout",
            "error_kind": None,
            "http_status": None,
            "content_type": None,
            "body_bytes": None,
        }
    ]


def test_copy_package_tree_preserves_digest_modes_and_inventory(
    tmp_path: Path,
) -> None:
    from webarchiver.site_ai.package_tree import (
        EXECUTABLE_FILE_MODE,
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (
            PackageTreeEntry("lifecycle.py", REGULAR_FILE_MODE, b"LIMITS = {}\n"),
            PackageTreeEntry("tools/probe", EXECUTABLE_FILE_MODE, b"#!/bin/sh\n"),
        )
    )
    destination = tmp_path / "candidate"

    result = benchmark._copy_package_tree(tree, destination)

    assert result == {
        "digest": tree.digest,
        "file_count": 2,
        "bytes": 22,
        "files": ["lifecycle.py", "tools/probe"],
    }
    assert PackageTree.capture(destination).digest == tree.digest
    assert (destination / "lifecycle.py").stat().st_mode & 0o777 == 0o600
    assert (destination / "tools/probe").stat().st_mode & 0o777 == 0o700


def test_copy_package_tree_clears_partial_tree_before_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.package_tree import (
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (
            PackageTreeEntry("lifecycle.py", REGULAR_FILE_MODE, b"LIMITS = {}\n"),
            PackageTreeEntry("router.py", REGULAR_FILE_MODE, b"def run():\n    pass\n"),
        )
    )
    destination = tmp_path / "candidate"
    write_entry = benchmark._write_candidate_copy_entry_fd

    def fail_second_write(directory_fd: int, entry: object) -> None:
        if getattr(entry, "path") == "router.py":
            raise OSError("synthetic copy failure")
        write_entry(directory_fd, entry)

    monkeypatch.setattr(
        benchmark,
        "_write_candidate_copy_entry_fd",
        fail_second_write,
    )

    with pytest.raises(OSError, match="synthetic copy failure") as raised:
        benchmark._copy_package_tree(tree, destination)

    assert not destination.exists()
    staging = next(tmp_path.glob(".candidate.tmp-*"))
    assert list(staging.iterdir()) == []
    assert (
        getattr(
            raised.value,
            "_site_ai_candidate_copy_cleanup_incomplete",
            False,
        )
        is True
    )


def test_copy_package_tree_clears_published_tree_if_interrupted_after_rename(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.package_tree import (
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (PackageTreeEntry("router.py", REGULAR_FILE_MODE, b"VALUE = 1\n"),)
    )
    destination = tmp_path / "candidate"
    rename = os.rename

    def interrupt_after_rename(source: object, target: object) -> None:
        rename(source, target)
        raise KeyboardInterrupt("synthetic post-rename interruption")

    monkeypatch.setattr(benchmark.os, "rename", interrupt_after_rename)

    with pytest.raises(
        KeyboardInterrupt,
        match="post-rename interruption",
    ) as raised:
        benchmark._copy_package_tree(tree, destination)

    assert destination.exists()
    assert list(destination.iterdir()) == []
    assert list(tmp_path.glob(".candidate.tmp-*")) == []
    assert (
        getattr(
            raised.value,
            "_site_ai_candidate_copy_cleanup_incomplete",
            False,
        )
        is True
    )


def test_copy_package_tree_does_not_remove_foreign_destination_after_rename_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.package_tree import (
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (PackageTreeEntry("router.py", REGULAR_FILE_MODE, b"VALUE = 1\n"),)
    )
    destination = tmp_path / "candidate"
    remove_tree = shutil.rmtree

    def replace_before_rename_failure(source: object, target: object) -> None:
        remove_tree(source)
        Path(target).mkdir()
        (Path(target) / "foreign.txt").write_text("foreign", encoding="utf-8")
        raise OSError("synthetic rename failure")

    monkeypatch.setattr(
        benchmark.os,
        "rename",
        replace_before_rename_failure,
    )

    with pytest.raises(OSError, match="synthetic rename failure"):
        benchmark._copy_package_tree(tree, destination)

    assert (destination / "foreign.txt").read_text(encoding="utf-8") == "foreign"


def test_copy_package_tree_fd_staging_does_not_write_through_replaced_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.package_tree import (
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (
            PackageTreeEntry("lifecycle.py", REGULAR_FILE_MODE, b"LIMITS = {}\n"),
            PackageTreeEntry("router.py", REGULAR_FILE_MODE, b"VALUE = 1\n"),
        )
    )
    destination = tmp_path / "candidate"
    moved = tmp_path / "owned-moved"
    write_entry = benchmark._write_candidate_copy_entry_fd
    calls = 0

    def replace_visible_staging_path(directory_fd: int, entry: object) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            visible = next(tmp_path.glob(".candidate.tmp-*"))
            os.rename(visible, moved)
            visible.mkdir()
            (visible / "foreign.txt").write_text("foreign", encoding="utf-8")
        write_entry(directory_fd, entry)

    monkeypatch.setattr(
        benchmark,
        "_write_candidate_copy_entry_fd",
        replace_visible_staging_path,
    )

    with pytest.raises(
        RuntimeError,
        match="staging identity changed",
    ) as raised:
        benchmark._copy_package_tree(tree, destination)

    visible = next(tmp_path.glob(".candidate.tmp-*"))
    assert (visible / "foreign.txt").read_text(encoding="utf-8") == "foreign"
    assert list(moved.iterdir()) == []
    assert (
        getattr(
            raised.value,
            "_site_ai_candidate_copy_cleanup_incomplete",
            False,
        )
        is True
    )


def test_copy_package_tree_root_open_does_not_follow_replaced_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.package_tree import (
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (PackageTreeEntry("router.py", REGULAR_FILE_MODE, b"VALUE = 1\n"),)
    )
    destination = tmp_path / "candidate"
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    (foreign / "sentinel.txt").write_text("foreign", encoding="utf-8")
    make_temp = benchmark.tempfile.mkdtemp

    def replace_created_root(**kwargs: object) -> str:
        created = Path(make_temp(**kwargs))
        created.rmdir()
        created.symlink_to(foreign, target_is_directory=True)
        return os.fspath(created)

    monkeypatch.setattr(benchmark.tempfile, "mkdtemp", replace_created_root)

    with pytest.raises(OSError) as raised:
        benchmark._copy_package_tree(tree, destination)

    assert (foreign / "sentinel.txt").read_text(encoding="utf-8") == "foreign"
    assert not (foreign / "router.py").exists()
    assert (
        getattr(
            raised.value,
            "_site_ai_candidate_copy_cleanup_incomplete",
            False,
        )
        is True
    )


def test_copy_package_tree_cleanup_base_exception_preserves_copy_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.package_tree import (
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (
            PackageTreeEntry("lifecycle.py", REGULAR_FILE_MODE, b"LIMITS = {}\n"),
            PackageTreeEntry("router.py", REGULAR_FILE_MODE, b"VALUE = 1\n"),
        )
    )
    destination = tmp_path / "candidate"
    write_entry = benchmark._write_candidate_copy_entry_fd
    clear_directory = benchmark._clear_candidate_copy_directory_fd
    clear_calls = 0

    def fail_second_write(directory_fd: int, entry: object) -> None:
        if getattr(entry, "path") == "router.py":
            raise OSError("synthetic copy failure")
        write_entry(directory_fd, entry)

    def interrupt_first_clear(directory_fd: int) -> None:
        nonlocal clear_calls
        clear_calls += 1
        if clear_calls == 1:
            raise SystemExit("cleanup interrupted")
        clear_directory(directory_fd)

    monkeypatch.setattr(
        benchmark,
        "_write_candidate_copy_entry_fd",
        fail_second_write,
    )
    monkeypatch.setattr(
        benchmark,
        "_clear_candidate_copy_directory_fd",
        interrupt_first_clear,
    )

    with pytest.raises(OSError, match="synthetic copy failure") as raised:
        benchmark._copy_package_tree(tree, destination)

    assert not destination.exists()
    staging = next(tmp_path.glob(".candidate.tmp-*"))
    assert list(staging.iterdir()) == []
    assert clear_calls == 2
    assert (
        getattr(
            raised.value,
            "_site_ai_candidate_copy_cleanup_incomplete",
            False,
        )
        is True
    )


def test_copy_package_tree_selection_failure_is_marked_and_clears_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.package_tree import (
        REGULAR_FILE_MODE,
        PackageTree,
        PackageTreeEntry,
    )

    tree = PackageTree.from_entries(
        (
            PackageTreeEntry("lifecycle.py", REGULAR_FILE_MODE, b"LIMITS = {}\n"),
            PackageTreeEntry("router.py", REGULAR_FILE_MODE, b"VALUE = 1\n"),
        )
    )
    destination = tmp_path / "candidate"
    write_entry = benchmark._write_candidate_copy_entry_fd
    lstat = Path.lstat

    def fail_second_write(directory_fd: int, entry: object) -> None:
        if getattr(entry, "path") == "router.py":
            raise OSError("synthetic copy failure")
        write_entry(directory_fd, entry)

    def interrupt_staging_lstat(path: Path) -> os.stat_result:
        if path.name.startswith(".candidate.tmp-"):
            raise KeyboardInterrupt("selection interrupted")
        return lstat(path)

    monkeypatch.setattr(
        benchmark,
        "_write_candidate_copy_entry_fd",
        fail_second_write,
    )
    monkeypatch.setattr(Path, "lstat", interrupt_staging_lstat)

    with pytest.raises(OSError, match="synthetic copy failure") as raised:
        benchmark._copy_package_tree(tree, destination)

    staging = next(tmp_path.glob(".candidate.tmp-*"))
    with os.scandir(staging) as entries:
        assert list(entries) == []
    assert (
        getattr(
            raised.value,
            "_site_ai_candidate_copy_cleanup_incomplete",
            False,
        )
        is True
    )


def test_copy_candidate_binds_requested_job_and_digest_before_writing(
    tmp_path: Path,
) -> None:
    requested_digest = "a" * 64
    candidates = SimpleNamespace(
        find=lambda _job_id, _digest: SimpleNamespace(
            job_id=12,
            digest=requested_digest,
        ),
        tree=lambda _seal: pytest.fail("mismatched seal reached tree lookup"),
    )
    destination = tmp_path / "candidate"

    with pytest.raises(RuntimeError, match="seal identity mismatch"):
        benchmark._copy_candidate(
            SimpleNamespace(candidates=candidates),
            11,
            requested_digest,
            destination,
        )

    assert not destination.exists()


def test_copy_candidate_persists_only_digest_bound_visibility_attestation(
    tmp_path: Path,
) -> None:
    tree = PackageTree.from_entries(
        (
            PackageTreeEntry(
                "router.py",
                REGULAR_FILE_MODE,
                b"def run(ctx, request):\n    return {}\n",
            ),
        )
    )
    seal = SimpleNamespace(job_id=11, digest=tree.digest)
    generator = SimpleNamespace(
        last_candidate_visibility_attestation=attest_candidate_visibility(tree),
    )
    runtime = SimpleNamespace(
        candidates=SimpleNamespace(
            find=lambda _job_id, _digest: seal,
            tree=lambda _seal: tree,
        ),
        runner=SimpleNamespace(generator=generator),
    )

    copied = benchmark._copy_candidate(
        runtime,
        11,
        tree.digest,
        tmp_path / "candidate",
    )

    assert copied[CANDIDATE_VISIBILITY_ATTESTATION_KEY] == (
        generator.last_candidate_visibility_attestation
    )
    assert benchmark._valid_candidate_receipt(copied, sealed=True) is True


def test_copy_candidate_fails_closed_without_matching_visibility_attestation(
    tmp_path: Path,
) -> None:
    tree = PackageTree.from_entries(
        (
            PackageTreeEntry(
                "router.py",
                REGULAR_FILE_MODE,
                b"def run(ctx, request):\n    return {}\n",
            ),
        )
    )
    seal = SimpleNamespace(job_id=11, digest=tree.digest)
    runtime = SimpleNamespace(
        candidates=SimpleNamespace(
            find=lambda _job_id, _digest: seal,
            tree=lambda _seal: tree,
        ),
        runner=SimpleNamespace(
            generator=SimpleNamespace(
                last_candidate_visibility_attestation=None,
            )
        ),
    )
    destination = tmp_path / "candidate"

    with pytest.raises(RuntimeError, match="visibility attestation is unavailable"):
        benchmark._copy_candidate(runtime, 11, tree.digest, destination)

    assert not destination.exists()


def test_candidate_reset_removes_only_candidate_and_preserves_approved_knowledge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    knowledge = tmp_path / "scripts" / "site_packages" / "knowledge"
    candidate = knowledge / "candidate"
    candidate.mkdir(parents=True)
    (candidate / "notes.md").write_text("unapproved candidate", encoding="utf-8")
    (candidate / "nested").mkdir()
    (candidate / "nested" / "state.json").write_text("{}", encoding="utf-8")
    approved = knowledge / "index.md"
    approved_payload = b"approved global knowledge\n"
    approved.write_bytes(approved_payload)

    receipt = benchmark._reset_candidate_notes()

    assert receipt == {
        "status": "ready",
        "removed_previous_candidate": True,
        "candidate_absent": True,
    }
    assert not candidate.exists()
    assert not candidate.is_symlink()
    assert approved.read_bytes() == approved_payload


def test_candidate_reset_attests_absence_when_candidate_does_not_exist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    knowledge = tmp_path / "scripts" / "site_packages" / "knowledge"
    knowledge.mkdir(parents=True)
    approved = knowledge / "index.md"
    approved.write_bytes(b"approved\n")

    receipt = benchmark._reset_candidate_notes()

    assert receipt == {
        "status": "ready",
        "removed_previous_candidate": False,
        "candidate_absent": True,
    }
    assert approved.read_bytes() == b"approved\n"


@pytest.mark.parametrize(
    "symlink_level",
    ("leaf", "scripts", "site_packages", "knowledge"),
)
def test_candidate_reset_rejects_symlink_paths_without_touching_external_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    symlink_level: str,
) -> None:
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path / "repo")
    external = tmp_path / "external"
    external.mkdir()

    if symlink_level == "leaf":
        link = (
            benchmark.REPO_ROOT
            / "scripts"
            / "site_packages"
            / "knowledge"
            / "candidate"
        )
        external_target = external / "candidate"
        sentinel_parent = external_target
    else:
        components_after_link = {
            "scripts": ("site_packages", "knowledge", "candidate"),
            "site_packages": ("knowledge", "candidate"),
            "knowledge": ("candidate",),
        }[symlink_level]
        prefix_before_link = {
            "scripts": (),
            "site_packages": ("scripts",),
            "knowledge": ("scripts", "site_packages"),
        }[symlink_level]
        link = benchmark.REPO_ROOT.joinpath(*prefix_before_link, symlink_level)
        external_target = external / symlink_level
        sentinel_parent = external_target.joinpath(*components_after_link)
    link.parent.mkdir(parents=True)
    sentinel_parent.mkdir(parents=True)
    sentinel = sentinel_parent / "sentinel.txt"
    sentinel_payload = b"must remain outside the reset boundary"
    sentinel.write_bytes(sentinel_payload)
    link.symlink_to(external_target, target_is_directory=True)

    with pytest.raises(RuntimeError, match="symlink"):
        benchmark._reset_candidate_notes()

    assert link.is_symlink()
    assert sentinel.read_bytes() == sentinel_payload


def test_candidate_reset_receipt_validator_accepts_only_the_exact_receipt() -> None:
    receipt = {
        "status": "ready",
        "removed_previous_candidate": False,
        "candidate_absent": True,
    }

    validated = benchmark._validated_candidate_reset_receipt(receipt)

    assert type(validated) is dict
    assert validated == receipt


def test_candidate_reset_receipt_validator_rejects_shape_type_and_truthy_masquerades() -> (
    None
):
    class MasqueradingDict(dict[str, object]):
        pass

    class MasqueradingString(str):
        pass

    valid = {
        "status": "ready",
        "removed_previous_candidate": False,
        "candidate_absent": True,
    }
    invalid_receipts: tuple[object, ...] = (
        None,
        SimpleNamespace(**valid),
        MasqueradingDict(valid),
        {key: value for key, value in valid.items() if key != "candidate_absent"},
        {**valid, "unexpected": "field"},
        {**valid, "status": "failed"},
        {**valid, "status": MasqueradingString("ready")},
        {**valid, "removed_previous_candidate": 0},
        {**valid, "removed_previous_candidate": "false"},
        {**valid, "candidate_absent": 1},
        {**valid, "candidate_absent": False},
        {**valid, "candidate_absent": "true"},
    )

    for receipt in invalid_receipts:
        with pytest.raises(ValueError, match="candidate reset receipt is invalid"):
            benchmark._validated_candidate_reset_receipt(receipt)


def test_exclusive_round_lock_serializes_independent_processes(
    tmp_path: Path,
) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    coordination = tmp_path / "coordination"
    coordination.mkdir()
    source = r"""
import os
import time
from pathlib import Path

from scripts import benchmark_site_ai_real_generation as benchmark

benchmark.REPO_ROOT = Path(os.environ["SITE_AI_TEST_REPO_ROOT"])
coordination = Path(os.environ["SITE_AI_TEST_COORDINATION"])
role = os.environ["SITE_AI_TEST_ROLE"]
(coordination / f"{role}-attempting").write_text("attempting", encoding="utf-8")
with benchmark._exclusive_round_lock():
    (coordination / f"{role}-entered").write_text("entered", encoding="utf-8")
    if role == "holder":
        deadline = time.monotonic() + 10.0
        while not (coordination / "release-holder").exists():
            if time.monotonic() >= deadline:
                raise RuntimeError("timed out waiting to release test round lock")
            time.sleep(0.01)
"""
    base_environment = os.environ.copy()
    base_environment.update(
        {
            "PYTHONDONTWRITEBYTECODE": "1",
            "SITE_AI_TEST_REPO_ROOT": os.fspath(repository),
            "SITE_AI_TEST_COORDINATION": os.fspath(coordination),
        }
    )
    actual_repo_root = benchmark.HARNESS_PATH.parents[1]

    def start(role: str) -> subprocess.Popen[str]:
        environment = base_environment.copy()
        environment["SITE_AI_TEST_ROLE"] = role
        return subprocess.Popen(
            [sys.executable, "-B", "-c", source],
            cwd=actual_repo_root,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def wait_for(path: Path, process: subprocess.Popen[str]) -> None:
        deadline = time.monotonic() + 10.0
        while not path.exists():
            returncode = process.poll()
            if returncode is not None:
                stdout, stderr = process.communicate()
                raise AssertionError(
                    f"process exited with {returncode} before {path.name}: "
                    f"{stderr or stdout}"
                )
            if time.monotonic() >= deadline:
                raise AssertionError(f"timed out waiting for {path.name}")
            time.sleep(0.01)

    holder = start("holder")
    waiter: subprocess.Popen[str] | None = None
    try:
        wait_for(coordination / "holder-entered", holder)
        waiter = start("waiter")
        wait_for(coordination / "waiter-attempting", waiter)
        time.sleep(0.2)
        assert not (coordination / "waiter-entered").exists()

        (coordination / "release-holder").write_text("release", encoding="utf-8")
        holder_stdout, holder_stderr = holder.communicate(timeout=10)
        waiter_stdout, waiter_stderr = waiter.communicate(timeout=10)
    finally:
        for process in (holder, waiter):
            if process is not None and process.poll() is None:
                process.kill()
                process.communicate()

    assert holder.returncode == 0, holder_stderr or holder_stdout
    assert waiter.returncode == 0, waiter_stderr or waiter_stdout
    assert (coordination / "waiter-entered").is_file()


def test_run_round_holds_exclusive_lock_around_the_locked_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []
    expected = {"status": "ready"}

    @contextmanager
    def exclusive_round_lock():
        events.append("lock-enter")
        try:
            yield
        finally:
            events.append("lock-exit")

    def run_round_locked(**kwargs: object) -> dict[str, object]:
        events.append(("round", kwargs))
        assert events[0] == "lock-enter"
        assert "lock-exit" not in events
        return expected

    monkeypatch.setattr(benchmark, "_exclusive_round_lock", exclusive_round_lock)
    monkeypatch.setattr(benchmark, "_run_round_locked", run_round_locked)

    result = benchmark.run_round(
        round_name="lock-wiring",
        mode="preflight",
        model="gpt-5.6-luna",
        effort="max",
        timeout_seconds=5400,
    )

    assert result is expected
    assert events == [
        "lock-enter",
        (
            "round",
            {
                "round_name": "lock-wiring",
                "mode": "preflight",
                "model": "gpt-5.6-luna",
                "effort": "max",
                "timeout_seconds": 5400,
                "preflight_round": None,
            },
        ),
        "lock-exit",
    ]


def test_round_paths_keep_maximum_round_name_out_of_temp_ipc_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    round_name = "x" * 32
    paths = benchmark.RoundPaths.allocate(round_name)
    try:
        helper_socket = (
            paths.invocation_state / ("0" * 32) / "ipc" / "helper" / "helper.sock"
        )
        assert len(os.fsencode(helper_socket)) < benchmark._UNIX_SOCKET_SAFE_PATH_BYTES
        assert round_name not in os.fspath(paths.root)
        assert paths.report_dir == (
            tmp_path / ".artifacts" / "site-ai-real-generation" / round_name
        )
    finally:
        shutil.rmtree(paths.root, ignore_errors=True)
        shutil.rmtree(paths.report_dir, ignore_errors=True)


def test_round_paths_refuse_to_overwrite_a_prior_durable_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    report_dir = tmp_path / ".artifacts" / "site-ai-real-generation" / "r77"
    report_dir.mkdir(parents=True)
    marker = report_dir / "candidate-knowledge-review" / "manifest.json"
    marker.parent.mkdir()
    marker.write_text("prior durable snapshot", encoding="utf-8")

    with pytest.raises(FileExistsError, match="choose a new --round"):
        benchmark.RoundPaths.allocate("r77")

    assert marker.read_text(encoding="utf-8") == "prior durable snapshot"


@pytest.mark.parametrize(
    ("reason", "recovers", "expected_attempts"),
    (
        ("dns_resolution_failed", True, 2),
        ("dns_resolution_failed", False, 2),
        ("non_public_target", False, 1),
    ),
)
def test_runtime_preflight_retries_only_incomplete_dns_observation_once(
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    recovers: bool,
    expected_attempts: int,
) -> None:
    from webarchiver.route_packages import execution_context
    from webarchiver.site_ai import tool_live_fetch, tools

    @contextmanager
    def session_scope():
        yield object()

    runtime = SimpleNamespace(session_scope=session_scope)
    monkeypatch.setattr(
        execution_context,
        "current_execution_scope",
        lambda: object(),
    )
    monkeypatch.setattr(
        tools,
        "SiteAiToolContext",
        lambda **kwargs: SimpleNamespace(**kwargs),
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "list_fetch_routes",
        lambda _context: {"status": "ok", "routes": []},
    )
    blocked = {
        "status": "error",
        "error": "network_target_blocked",
        "reason": reason,
    }
    succeeded = {
        "status": "ok",
        "transport": "http",
        "route_id": "pool:auto",
        "http_status": 200,
        "content_type": "text/html",
        "fetched_at": "now",
        "body_bytes": 12,
    }
    responses = [blocked]
    if expected_attempts == 2:
        responses.append(succeeded if recovers else dict(blocked))
    calls: list[dict[str, object]] = []

    def fake_fetch(_context, arguments):
        calls.append(dict(arguments))
        return responses.pop(0)

    monkeypatch.setattr(tool_live_fetch, "fetch_live_url", fake_fetch)
    result = benchmark._runtime_preflight(runtime, 1)

    assert result["status"] == ("ready" if recovers else "failed")
    assert result["fetch"]["attempt_count"] == expected_attempts
    assert len(calls) == expected_attempts
    if expected_attempts == 2:
        assert calls[0] == calls[1]
    if recovers:
        assert "error" not in result["fetch"]
        assert "reason" not in result["fetch"]
    else:
        assert result["fetch"]["error"] == "network_target_blocked"
        assert result["fetch"]["reason"] == reason


def test_runtime_preflight_reports_only_allowlisted_failure_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.route_packages import execution_context
    from webarchiver.site_ai import tool_live_fetch, tools

    @contextmanager
    def session_scope():
        yield object()

    runtime = SimpleNamespace(session_scope=session_scope)
    monkeypatch.setattr(execution_context, "current_execution_scope", lambda: object())
    monkeypatch.setattr(
        tools, "SiteAiToolContext", lambda **kwargs: SimpleNamespace(**kwargs)
    )
    monkeypatch.setattr(
        tool_live_fetch,
        "list_fetch_routes",
        lambda _context: {"status": "ok", "routes": []},
    )
    calls = 0

    def fake_fetch(_context, _arguments):
        nonlocal calls
        calls += 1
        return {
            "status": "error",
            "error": "untrusted-secret-bearing-error",
            "reason": "untrusted-secret-bearing-reason",
        }

    monkeypatch.setattr(tool_live_fetch, "fetch_live_url", fake_fetch)
    result = benchmark._runtime_preflight(runtime, 1)

    assert result["status"] == "failed"
    assert result["fetch"]["attempt_count"] == 1
    assert calls == 1
    assert "error" not in result["fetch"]
    assert "reason" not in result["fetch"]


def test_round_resolver_start_and_entry_keep_cleanup_host_owned(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import resolver_boundary

    boundary = object()
    events: list[object] = []
    monkeypatch.setattr(
        resolver_boundary,
        "start_resolver_boundary",
        lambda **kwargs: events.append(("start", kwargs)) or boundary,
    )
    monkeypatch.setattr(
        resolver_boundary,
        "stop_resolver_boundary",
        lambda current: events.append(("stop", current))
        or resolver_cleanup_receipt(ready=True),
    )

    paths = SimpleNamespace(root=tmp_path / "round")
    current = benchmark._start_round_resolver(paths)
    assert current is boundary
    assert events == [
        (
            "start",
            {
                "proxy_url": benchmark.PROXY_URL,
                "runtime_root": paths.root / "resolver",
            },
        ),
    ]

    events.clear()
    monkeypatch.setattr(resolver_boundary, "ResolverBoundary", object)
    assert benchmark._stop_round_resolver(current) == resolver_cleanup_receipt(
        ready=True
    )
    assert events == [("stop", boundary)]


def test_round_resolver_worker_keeps_body_and_namespace_in_direct_child(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import resolver_boundary

    runtime = tmp_path / "resolver"
    runtime.mkdir(mode=0o700)
    resolv = runtime / "resolv.conf"
    resolv.write_text("nameserver 127.88.47.29\n", encoding="ascii")
    resolv.chmod(0o600)
    service = resolver_boundary._ServiceIdentity(
        main_pid=os.getpid(),
        main_pid_start_time="123",
        control_group="/system.slice/example.service",
    )
    boundary = resolver_boundary.ResolverBoundary(
        unit="webarchiver-site-ai-resolver-1-0123456789abcdef.service",
        address="127.88.47.29",
        runtime_root=runtime,
        resolv_file=resolv,
        environment_file=runtime / "proxy.env",
        config_generation=resolver_static_receipt(),
        activation_id_sha256="a" * 64,
        owner_pid=os.getpid(),
        owner_mount_namespace=(1, 2),
        service=service,
        runtime_lease=resolver_boundary._open_runtime_root_lease(runtime),
    )
    observation = _valid_preflight_report()["sections"]["resolver_observation"]
    assert isinstance(observation, dict)

    def worker(
        current: object,
        *,
        ready: Callable[[dict[str, object]], None],
        entry_failed: Callable[[BaseException], None] | None = None,
        namespace_entered: Callable[[], None] | None = None,
    ) -> None:
        assert current is boundary
        if namespace_entered is not None:
            namespace_entered()
        ready(copy.deepcopy(observation))
        os._exit(0)

    monkeypatch.setattr(resolver_boundary, "run_resolver_namespace_worker", worker)
    parent_pid = os.getpid()
    result = benchmark._run_round_resolver_worker(
        boundary,
        initial_report={"status": "failed", "sections": {}},
        body=lambda observed: {
            "status": "ready",
            "worker_pid": os.getpid(),
            "activation": observed["activation_id_sha256"],
        },
    )

    assert result["status"] == "ready"
    assert result["worker_pid"] != parent_pid
    assert result["activation"] == observation["activation_id_sha256"]
    resolver_boundary._close_runtime_root_lease(boundary.runtime_lease)


def test_resolver_worker_heartbeats_extend_only_the_ipc_idle_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent, child = __import__("socket").socketpair()
    ticks = iter((0.0, 0.0, 50.0, 50.0, 100.0, 100.0, 150.0, 150.0))
    waits: list[float] = []
    monkeypatch.setattr(benchmark.time, "monotonic", lambda: next(ticks))

    def readable(_read: object, _write: object, _error: object, timeout: float):
        waits.append(timeout)
        return ([parent], [], [])

    monkeypatch.setattr(benchmark.select, "select", readable)
    for _ in range(2):
        benchmark._write_resolver_worker_frame(child, {"kind": "heartbeat"})
    benchmark._write_resolver_worker_frame(
        child,
        {"kind": "result", "report": {"status": "ready"}},
    )
    child.close()

    assert benchmark._read_resolver_worker_message(parent) == {
        "kind": "result",
        "report": {"status": "ready"},
    }
    parent.close()
    assert waits
    assert all(
        0 < wait <= benchmark._RESOLVER_WORKER_IDLE_TIMEOUT_SECONDS for wait in waits
    )
    assert benchmark._LOGICAL_TURN_TIMEOUT_MAX_SECONDS == 5400


def test_resolver_worker_heartbeat_timeout_kills_and_reaps_direct_child(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, object]] = []
    monkeypatch.setattr(
        benchmark.os,
        "kill",
        lambda pid, sig: events.append(("kill", (pid, sig))),
    )
    monkeypatch.setattr(
        benchmark.os,
        "waitpid",
        lambda pid, options: (events.append(("waitpid", (pid, options))) or (pid, 9)),
    )

    assert benchmark._terminate_resolver_worker(43210) == 9
    assert events == [
        ("kill", (43210, benchmark.signal.SIGKILL)),
        ("waitpid", (43210, 0)),
    ]


def test_resolver_worker_rejects_report_followed_by_body_failure_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import resolver_boundary

    boundary = SimpleNamespace()
    monkeypatch.setattr(resolver_boundary, "ResolverBoundary", object)
    monkeypatch.setattr(benchmark.os, "fork", lambda: 43210)
    monkeypatch.setattr(
        benchmark,
        "_read_resolver_worker_message",
        lambda _sock: {"kind": "result", "report": {"status": "ready"}},
    )
    monkeypatch.setattr(
        benchmark,
        "_wait_resolver_worker_after_message",
        lambda _pid: resolver_boundary.RESOLVER_NAMESPACE_BODY_EXIT << 8,
    )

    with pytest.raises(benchmark._ResolverWorkerError, match="body failed"):
        benchmark._run_round_resolver_worker(
            boundary,
            initial_report={"status": "failed", "sections": {}},
            body=lambda _observation: pytest.fail("child body should be bypassed"),
        )


def test_pre_body_validation_failure_preserves_full_report_for_safe_projection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import resolver_boundary
    from webarchiver.site_ai.safe_report_projection import (
        SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE,
        project_finalized_real_generation_report,
    )

    runtime = tmp_path / "resolver"
    runtime.mkdir(mode=0o700)
    resolv = runtime / "resolv.conf"
    resolv.write_text("nameserver 127.88.47.29\n", encoding="ascii")
    resolv.chmod(0o600)
    boundary = resolver_boundary.ResolverBoundary(
        unit="webarchiver-site-ai-resolver-1-0123456789abcdef.service",
        address="127.88.47.29",
        runtime_root=runtime,
        resolv_file=resolv,
        environment_file=runtime / "proxy.env",
        config_generation=resolver_static_receipt(),
        activation_id_sha256="a" * 64,
        owner_pid=os.getpid(),
        owner_mount_namespace=(1, 2),
        service=resolver_boundary._ServiceIdentity(
            main_pid=os.getpid(),
            main_pid_start_time="123",
            control_group="/system.slice/example.service",
        ),
        runtime_lease=resolver_boundary._open_runtime_root_lease(runtime),
    )
    observation = _valid_preflight_report()["sections"]["resolver_observation"]
    assert isinstance(observation, dict)

    def worker(
        _boundary: object,
        *,
        ready: Callable[[dict[str, object]], None],
        entry_failed: Callable[[BaseException], None] | None = None,
        namespace_entered: Callable[[], None] | None = None,
    ) -> None:
        if namespace_entered is not None:
            namespace_entered()
        ready(copy.deepcopy(observation))
        os._exit(0)

    monkeypatch.setattr(resolver_boundary, "run_resolver_namespace_worker", worker)
    initial_report: dict[str, object] = {
        "profile": benchmark.PROFILE,
        "round": "prebody-run",
        "mode": "run",
        "model": "gpt-5.6-luna",
        "reasoning_effort": "max",
        "harness_sha256": "e" * 64,
        "generation_budget_profile": "time_only",
        "requested_limits": {"timeout_seconds": 5400},
        "started_at": "2026-08-13T00:00:00+00:00",
        "uses_real_llm": False,
        "status": "failed",
        "sections": {
            "preflight_receipt": {
                "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
                "status": "pending",
                "binding": "pending",
                "preflight_round": "prebody-preflight",
                "report_sha256": "b" * 64,
                "harness_sha256": "e" * 64,
            },
            "resolver_cleanup": resolver_cleanup_receipt(ready=False),
        },
    }

    failed = benchmark._run_round_resolver_worker(
        boundary,
        initial_report=initial_report,
        body=lambda _observation: (_ for _ in ()).throw(
            ValueError("pre-body resolver validation failed")
        ),
    )
    resolver_boundary._close_runtime_root_lease(boundary.runtime_lease)

    assert failed["profile"] == benchmark.PROFILE
    assert failed["round"] == "prebody-run"
    assert failed["candidate_outcome"] == "failed_no_candidate"
    assert failed["uses_real_llm"] is False
    assert failed["error_kind"] == "ValueError"
    sections = failed["sections"]
    assert isinstance(sections, dict)
    assert sections["resolver_cleanup"]["status"] == "failed"
    sections["resolver_cleanup"] = resolver_cleanup_receipt(ready=True)
    sections["database_cleanup"] = _ready_cleanup_receipt()
    failed["finished_at"] = "2026-08-13T00:00:01+00:00"
    failed["elapsed_seconds"] = 1.0

    projected = project_finalized_real_generation_report(
        failed,
        expected_round="prebody-run",
        expected_model="gpt-5.6-luna",
        expected_effort="max",
        expected_timeout_seconds=5400,
    )
    assert projected["profile"] == SAFE_PRE_ADMISSION_FAILURE_PROJECTION_PROFILE
    assert projected["failure"] == {
        "phase": "pre_admission",
        "classification": "host_failure",
    }


def test_preflight_receipt_loader_binds_exact_report_bytes_without_a_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = _valid_preflight_report()
    encoded = _write_preflight_report(tmp_path, report)
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    receipt = benchmark._load_preflight_receipt(
        round_name="receipt-preflight",
        model="gpt-5.6-luna",
        effort="max",
        harness_sha256="e" * 64,
        requested_limits=_preflight_limits(),
    )

    assert receipt.report_sha256 == hashlib.sha256(encoded).hexdigest()
    assert receipt.requested_limits == _preflight_limits()
    assert receipt.reference == report["sections"]["reference"]
    assert receipt.approved_knowledge == report["sections"]["approved_knowledge"]
    assert (
        receipt.resolver_config_generation
        == report["sections"]["resolver_config_generation"]
    )
    assert receipt.resolver_observation == report["sections"]["resolver_observation"]
    assert receipt.report_section() == {
        "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
        "status": "pending",
        "binding": "pending",
        "preflight_round": "receipt-preflight",
        "report_sha256": hashlib.sha256(encoded).hexdigest(),
        "harness_sha256": "e" * 64,
    }
    assert str(tmp_path) not in json.dumps(receipt.report_section())


def test_preflight_receipt_loader_rejects_minimal_unfinalized_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = _valid_preflight_report()
    sections = full["sections"]
    assert isinstance(sections, dict)
    minimal = {
        key: full[key]
        for key in (
            "profile",
            "round",
            "mode",
            "status",
            "uses_real_llm",
            "model",
            "reasoning_effort",
            "harness_sha256",
            "requested_limits",
        )
    }
    minimal["sections"] = {
        key: sections[key]
        for key in ("reference", "approved_knowledge", "database_cleanup")
    }
    _write_preflight_report(tmp_path, minimal)
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(ValueError, match="preflight receipt"):
        benchmark._load_preflight_receipt(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            requested_limits=_preflight_limits(),
        )


@pytest.mark.parametrize("location", ("top", "sections"))
def test_preflight_receipt_loader_rejects_extra_report_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    location: str,
) -> None:
    report = _valid_preflight_report()
    target = report if location == "top" else report["sections"]
    assert isinstance(target, dict)
    target["unexpected"] = {"status": "ready"}
    _write_preflight_report(tmp_path, report)
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(ValueError, match="preflight receipt"):
        benchmark._load_preflight_receipt(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            requested_limits=_preflight_limits(),
        )


@pytest.mark.parametrize("shape_error", ("cleanup_extra", "cleanup_missing"))
def test_preflight_receipt_loader_rejects_cleanup_receipt_shape_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shape_error: str,
) -> None:
    report = _valid_preflight_report()
    sections = report["sections"]
    assert isinstance(sections, dict)
    cleanup = sections["database_cleanup"]
    assert isinstance(cleanup, dict)
    if shape_error == "cleanup_extra":
        cleanup["unexpected"] = True
    else:
        del cleanup["roles_absent"]
    _write_preflight_report(tmp_path, report)
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(ValueError, match="preflight receipt database cleanup"):
        benchmark._load_preflight_receipt(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            requested_limits=_preflight_limits(),
        )


@pytest.mark.parametrize(
    "malformation",
    ("duplicate_key", "invalid_utf8", "nan", "infinity", "overflow_float"),
)
def test_preflight_receipt_loader_rejects_malformed_raw_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    malformation: str,
) -> None:
    encoded = json.dumps(
        _valid_preflight_report(),
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    if malformation == "duplicate_key":
        encoded = b'{"profile":"duplicate",' + encoded[1:]
    elif malformation == "invalid_utf8":
        encoded = b"\xff" + encoded
    else:
        replacement = {
            "nan": b'"elapsed_seconds": NaN',
            "infinity": b'"elapsed_seconds": Infinity',
            "overflow_float": b'"elapsed_seconds": 1e400',
        }[malformation]
        encoded = encoded.replace(b'"elapsed_seconds": 1.0', replacement, 1)
    directory = (
        tmp_path / ".artifacts" / "site-ai-real-generation" / "receipt-preflight"
    )
    directory.mkdir(parents=True)
    (directory / "report.json").write_bytes(encoded)
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(ValueError, match="preflight receipt JSON"):
        benchmark._load_preflight_receipt(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            requested_limits=_preflight_limits(),
        )


@pytest.mark.parametrize(
    ("path", "replacement"),
    (
        (("apex_id",), True),
        (("database_before",), []),
        (("started_at",), ""),
        (("finished_at",), ""),
        (("elapsed_seconds",), -1.0),
        (("profile",), "wrong-profile"),
        (("mode",), "run"),
        (("status",), "complete"),
        (("uses_real_llm",), True),
        (("model",), "gpt-other"),
        (("reasoning_effort",), "high"),
        (("harness_sha256",), "f" * 64),
        (("requested_limits", "tool_budget"), 159),
        (("sections", "reference", "profile"), "reference-v0"),
        (("sections", "reference", "aggregate_sha256"), "invalid"),
        (("sections", "reference", "file_count"), True),
        (("sections", "reference", "bytes"), -1),
        (("sections", "reference", "model_binding"), "verified"),
        (("sections", "resolver_config_generation", "implementation_sha256"), "f" * 64),
        (
            ("sections", "resolver_config_generation", "connection_level_ssrf_closed"),
            True,
        ),
        (("sections", "resolver_observation", "getaddrinfo_observed"), False),
        (("sections", "resolver_cleanup", "unit_absent"), False),
        (("sections", "approved_knowledge", "aggregate_sha256"), "invalid"),
        (("sections", "approved_knowledge", "files"), True),
        (("sections", "approved_knowledge", "bytes"), -1),
        (("sections", "approved_knowledge", "runtime_binding"), "not_constructed"),
        (("sections", "cgroup", "status"), "ok"),
        (("sections", "network"), []),
        (("sections", "candidate_reset", "removed_previous_candidate"), 0),
        (("sections", "candidate_reset", "candidate_absent"), False),
        (("sections", "database_cleanup", "status"), "failed"),
        (("sections", "database_cleanup", "database_absent"), 1),
        (("sections", "database_cleanup", "roles_absent"), 1),
        (("sections", "database_cleanup", "verified_role_count"), 4.0),
    ),
)
def test_preflight_receipt_loader_rejects_every_bound_field_mismatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: tuple[str, ...],
    replacement: object,
) -> None:
    report = _valid_preflight_report()
    target: dict[str, object] = report
    for component in path[:-1]:
        child = target[component]
        assert isinstance(child, dict)
        target = child
    target[path[-1]] = replacement
    _write_preflight_report(tmp_path, report)
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(ValueError, match="preflight receipt"):
        benchmark._load_preflight_receipt(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            requested_limits=_preflight_limits(),
        )


@pytest.mark.parametrize("link_kind", ("report", "round"))
def test_preflight_receipt_loader_rejects_symlinks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    link_kind: str,
) -> None:
    report = _valid_preflight_report()
    external = tmp_path / "external"
    external.mkdir()
    (external / "report.json").write_text(json.dumps(report), encoding="utf-8")
    rounds = tmp_path / ".artifacts" / "site-ai-real-generation"
    rounds.mkdir(parents=True)
    if link_kind == "round":
        (rounds / "receipt-preflight").symlink_to(external, target_is_directory=True)
    else:
        receipt_dir = rounds / "receipt-preflight"
        receipt_dir.mkdir()
        (receipt_dir / "report.json").symlink_to(external / "report.json")
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(ValueError, match="preflight receipt") as raised:
        benchmark._load_preflight_receipt(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            requested_limits=_preflight_limits(),
        )

    assert str(tmp_path) not in str(raised.value)


@pytest.mark.parametrize("target", ("preflight_report", "harness"))
def test_secure_receipt_inputs_reject_fifo_without_blocking(
    tmp_path: Path,
    target: str,
) -> None:
    if target == "preflight_report":
        directory = (
            tmp_path / ".artifacts" / "site-ai-real-generation" / "receipt-preflight"
        )
        directory.mkdir(parents=True)
        fifo = directory / "report.json"
        os.mkfifo(fifo)
        program = (
            "import sys\n"
            "from pathlib import Path\n"
            "from scripts import benchmark_site_ai_real_generation as benchmark\n"
            "benchmark.REPO_ROOT = Path(sys.argv[1])\n"
            "try:\n"
            "    benchmark._read_preflight_report_bytes('receipt-preflight')\n"
            "except ValueError:\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(2)\n"
        )
        argument = tmp_path
    else:
        fifo = tmp_path / "benchmark.py"
        os.mkfifo(fifo)
        program = (
            "import sys\n"
            "from pathlib import Path\n"
            "from scripts import benchmark_site_ai_real_generation as benchmark\n"
            "benchmark.HARNESS_PATH = Path(sys.argv[1])\n"
            "try:\n"
            "    benchmark._stable_harness_sha256()\n"
            "except ValueError:\n"
            "    raise SystemExit(0)\n"
            "raise SystemExit(2)\n"
        )
        argument = fifo

    completed = subprocess.run(
        [sys.executable, "-B", "-c", program, str(argument)],
        cwd=benchmark.REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=3,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


@pytest.mark.parametrize("target", ("preflight_report", "harness"))
def test_secure_receipt_inputs_reject_non_regular_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
) -> None:
    if target == "preflight_report":
        report_path = (
            tmp_path
            / ".artifacts"
            / "site-ai-real-generation"
            / "receipt-preflight"
            / "report.json"
        )
        report_path.mkdir(parents=True)
        monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
        with pytest.raises(ValueError, match="unavailable|invalid"):
            benchmark._read_preflight_report_bytes("receipt-preflight")
    else:
        harness_path = tmp_path / "benchmark.py"
        harness_path.mkdir()
        monkeypatch.setattr(benchmark, "HARNESS_PATH", harness_path)
        with pytest.raises(ValueError, match="unavailable|unstable"):
            benchmark._stable_harness_sha256()


def test_preflight_receipt_loader_rejects_oversized_regular_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = (
        tmp_path / ".artifacts" / "site-ai-real-generation" / "receipt-preflight"
    )
    directory.mkdir(parents=True)
    (directory / "report.json").write_bytes(
        b"x" * (benchmark._PREFLIGHT_RECEIPT_MAX_BYTES + 1)
    )
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(ValueError, match="preflight receipt"):
        benchmark._load_preflight_receipt(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            requested_limits=_preflight_limits(),
        )


@pytest.mark.parametrize(
    "timeout_seconds",
    (True, 0, -1, 5401),
)
def test_requested_limits_reject_invalid_timeout_values(
    timeout_seconds: object,
) -> None:
    with pytest.raises(ValueError, match="timeout limit"):
        benchmark._requested_limits(timeout_seconds=timeout_seconds)


def test_real_generation_limits_expose_no_legacy_budget_arguments() -> None:
    import inspect

    assert set(inspect.signature(benchmark._requested_limits).parameters) == {
        "timeout_seconds"
    }
    assert set(inspect.signature(benchmark.run_round).parameters) == {
        "round_name",
        "mode",
        "model",
        "effort",
        "timeout_seconds",
        "preflight_round",
    }
    assert (
        "_matrix_round_capability"
        not in inspect.signature(benchmark.run_round).parameters
    )
    assert "matrix" not in inspect.signature(benchmark.build_parser).parameters
    assert set(inspect.signature(benchmark._configure_environment).parameters) == {
        "fixture",
        "paths",
        "model",
        "effort",
        "timeout_seconds",
    }

    with pytest.raises(ValueError, match="preflight receipt requested limits"):
        benchmark._validated_receipt_requested_limits(
            {
                "timeout_seconds": 2400,
                "tool_budget": 160,
                "total_token_budget": 12_000_000,
                "uncached_token_budget": 1_000_000,
            }
        )


def test_logical_turn_timeout_is_exactly_ninety_minutes_before_unlock() -> None:
    assert benchmark._requested_limits(timeout_seconds=5400) == {
        "timeout_seconds": 5400
    }

    with pytest.raises(ValueError, match="exactly 5400 seconds"):
        benchmark._requested_limits(timeout_seconds=1)
    with pytest.raises(ValueError, match="exactly 5400 seconds"):
        benchmark._requested_limits(timeout_seconds=5401)
    with pytest.raises(ValueError, match="preflight receipt requested limits"):
        benchmark._validated_receipt_requested_limits({"timeout_seconds": 5401})

    with pytest.raises(SystemExit) as raised:
        benchmark.build_parser().parse_args(["--timeout-seconds", "1"])
    assert raised.value.code == 2


@pytest.mark.parametrize(
    ("model", "effort"),
    (
        ("gpt-5.6-terra", "max"),
        ("gpt-5.6-sol", "ultra"),
        ("gpt-5.6-luna", "xhigh"),
    ),
)
def test_matrix_remains_fail_closed_for_parser_and_direct_entrypoints(
    model: str,
    effort: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A same-UID process can forge any serialized receipt, so even a path that
    # claims to be an unlock authority must have no effect.
    receipt_path = tmp_path / "qualified.json"
    receipt_path.write_text(
        json.dumps(
            {
                "profile": "webarchiver-site-ai-disposable-acceptance-v1",
                "status": "complete",
                "verdict": "qualified",
                "formal_acceptance_performed": False,
                "publication_exercised": False,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv(
        "WEBARCHIVER_SITE_AI_MATRIX_UNLOCK_RECEIPT",
        str(receipt_path),
    )
    with pytest.raises(ValueError, match="in-process host-issued"):
        benchmark._require_initial_experiment_contract(
            model=model,
            effort=effort,
            timeout_seconds=5400,
        )
    with pytest.raises(SystemExit) as raised:
        benchmark.build_parser().parse_args(["--model", model, "--effort", effort])
    assert raised.value.code == 2
    allocations: list[str] = []
    locked_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        classmethod(lambda _cls: allocations.append("database")),
    )
    monkeypatch.setattr(
        benchmark,
        "_run_round_locked",
        lambda **kwargs: locked_calls.append(dict(kwargs)),
    )
    with pytest.raises(ValueError, match="in-process host-issued"):
        benchmark.run_round(
            round_name="matrix-direct",
            mode="preflight",
            model=model,
            effort=effort,
            timeout_seconds=5400,
        )
    assert allocations == []
    assert locked_calls == []


@pytest.mark.parametrize(
    ("model", "effort"),
    tuple(
        (model, effort)
        for model in ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol")
        for effort in ("low", "medium", "high", "xhigh", "max", "ultra")
        if (model, effort) != ("gpt-5.6-luna", "max")
    ),
)
def test_every_public_matrix_pair_fails_before_allocation(
    model: str,
    effort: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allocations: list[str] = []
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        classmethod(lambda _cls: allocations.append("database")),
    )

    with pytest.raises(ValueError, match="host-issued"):
        benchmark.run_round(
            round_name="public-matrix-blocked",
            mode="preflight",
            model=model,
            effort=effort,
            timeout_seconds=5400,
        )

    assert allocations == []


def test_matrix_gate_is_not_exposed_as_a_serialized_receipt_loader() -> None:
    import inspect

    source = inspect.getsource(benchmark._require_initial_experiment_contract)
    assert "os.environ" not in source
    assert "receipt" not in source.casefold()
    assert not hasattr(benchmark, "_qualified_matrix_unlock_receipt")
    assert set(
        inspect.signature(benchmark._require_initial_experiment_contract).parameters
    ) == {"model", "effort", "timeout_seconds"}
    with pytest.raises(SystemExit) as raised:
        benchmark.build_parser().parse_args(["--timeout-seconds", "5401"])
    assert raised.value.code == 2


_MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256 = "f" * 64


def _matrix_test_fingerprint(
    *,
    reference_sha256: str = "1" * 64,
) -> benchmark._MatrixInputFingerprint:
    return benchmark._MatrixInputFingerprint(
        reference_aggregate_sha256=reference_sha256,
        reference_file_count=325,
        reference_bytes=4_390_895,
        approved_knowledge_aggregate_sha256="2" * 64,
        approved_knowledge_file_count=7,
        approved_knowledge_bytes=12_345,
        codex_inheritance_hmac_sha256="3" * 64,
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )


def test_matrix_codex_inheritance_hmac_seals_transport_auth_env_and_native_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import agent_codex

    state: dict[str, object] = {
        "config": 'model_provider = "example"\n',
        "auth": b'{"token":"alpha"}',
        "native": ["a" * 64, "b" * 64, "c" * 64],
    }
    temporary_roots: list[Path] = []

    def prepare(home: object) -> dict[str, object]:
        target = Path(home)
        temporary_roots.append(target.parent)
        target.mkdir(parents=True)
        (target / "config.toml").write_text(str(state["config"]), encoding="utf-8")
        (target / "auth.json").write_bytes(bytes(state["auth"]))
        return {
            "isolated_codex_home": True,
            "provider_selected": True,
            "provider_table_copied": True,
            "auth_copied": True,
        }

    monkeypatch.setattr(agent_codex, "prepare_site_ai_codex_home", prepare)
    monkeypatch.setattr(
        agent_codex,
        "_selected_codex_provider_env_names",
        lambda _home: ("MATRIX_TEST_PROVIDER_TOKEN",),
    )
    monkeypatch.setattr(
        agent_codex,
        "_resolve_native_codex_helper",
        lambda: Path("/test/native/codex"),
    )
    native_sources = (
        Path("/test/native/codex"),
        Path("/test/native/codex-code-mode-host"),
        Path("/test/codex-resources/zsh/bin/zsh"),
    )
    monkeypatch.setattr(
        agent_codex,
        "_native_codex_runtime_sources",
        lambda _helper: native_sources,
    )
    monkeypatch.setattr(
        agent_codex,
        "_executable_elf_sha256",
        lambda path: state["native"][native_sources.index(path)],
    )
    monkeypatch.setenv("LANG", "matrix-lang-alpha")
    monkeypatch.setenv("HTTP_PROXY", "http://matrix-proxy-alpha.invalid")
    monkeypatch.setenv("PATH", "/matrix/path-alpha")
    monkeypatch.setenv("MATRIX_TEST_PROVIDER_TOKEN", "env-alpha")
    key = b"k" * 32

    baseline = benchmark._capture_current_codex_inheritance_hmac_sha256(seal_key=key)
    assert baseline == benchmark._capture_current_codex_inheritance_hmac_sha256(
        seal_key=key
    )
    assert baseline != benchmark._capture_current_codex_inheritance_hmac_sha256(
        seal_key=b"z" * 32
    )

    observed: list[str] = []
    for field, changed in (
        ("config", 'model_provider = "changed"\n'),
        ("auth", b'{"token":"changed"}'),
    ):
        previous = state[field]
        state[field] = changed
        observed.append(
            benchmark._capture_current_codex_inheritance_hmac_sha256(seal_key=key)
        )
        state[field] = previous
    for index in range(3):
        previous = state["native"][index]
        state["native"][index] = str(index + 4) * 64
        observed.append(
            benchmark._capture_current_codex_inheritance_hmac_sha256(seal_key=key)
        )
        state["native"][index] = previous
    for name, changed in (
        ("MATRIX_TEST_PROVIDER_TOKEN", "env-changed"),
        ("LANG", "matrix-lang-changed"),
        ("HTTP_PROXY", "http://matrix-proxy-changed.invalid"),
        ("PATH", "/matrix/path-changed"),
    ):
        with monkeypatch.context() as changed_environment:
            changed_environment.setenv(name, changed)
            observed.append(
                benchmark._capture_current_codex_inheritance_hmac_sha256(
                    seal_key=key
                )
            )

    assert all(value != baseline for value in observed)
    assert len(set(observed)) == len(observed)
    with monkeypatch.context() as excluded_environment:
        excluded_environment.setenv("HOME", "/random/anonymous-home")
        excluded_environment.setenv("CODEX_HOME", "/random/anonymous-codex-home")
        excluded_environment.setenv(
            "WEBARCHIVER_SITE_AI_RANDOM_MCP_CAPABILITY",
            "random-capability",
        )
        assert (
            benchmark._capture_current_codex_inheritance_hmac_sha256(seal_key=key)
            == baseline
        )
    assert temporary_roots
    assert all(not root.exists() for root in temporary_roots)


def test_matrix_codex_inheritance_hmac_domain_separates_presence_and_empty_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import agent_codex

    state: dict[str, bytes | None] = {"auth": None}
    temporary_roots: list[Path] = []

    def prepare(home: object) -> dict[str, object]:
        target = Path(home)
        temporary_roots.append(target.parent)
        target.mkdir(parents=True)
        (target / "config.toml").write_text(
            'model_provider = "example"\n', encoding="utf-8"
        )
        auth_payload = state["auth"]
        if auth_payload is not None:
            (target / "auth.json").write_bytes(auth_payload)
        return {
            "isolated_codex_home": True,
            "provider_selected": True,
            "provider_table_copied": True,
            "auth_copied": auth_payload is not None,
        }

    native_sources = (
        Path("/test/native/codex"),
        Path("/test/native/codex-code-mode-host"),
        Path("/test/codex-resources/zsh/bin/zsh"),
    )
    monkeypatch.setattr(agent_codex, "prepare_site_ai_codex_home", prepare)
    monkeypatch.setattr(
        agent_codex,
        "_selected_codex_provider_env_names",
        lambda _home: ("MATRIX_TEST_PROVIDER_TOKEN",),
    )
    monkeypatch.setattr(
        agent_codex,
        "_resolve_native_codex_helper",
        lambda: native_sources[0],
    )
    monkeypatch.setattr(
        agent_codex,
        "_native_codex_runtime_sources",
        lambda _helper: native_sources,
    )
    monkeypatch.setattr(
        agent_codex,
        "_executable_elf_sha256",
        lambda path: ("abc"[native_sources.index(path)] * 64),
    )
    monkeypatch.delenv("MATRIX_TEST_PROVIDER_TOKEN", raising=False)
    key = b"k" * 32

    auth_absent = benchmark._capture_current_codex_inheritance_hmac_sha256(
        seal_key=key
    )
    state["auth"] = b"absent"
    auth_literal_absent = (
        benchmark._capture_current_codex_inheritance_hmac_sha256(seal_key=key)
    )
    assert auth_absent != auth_literal_absent

    state["auth"] = b""
    with pytest.raises(RuntimeError, match="inheritance seal is unavailable"):
        benchmark._capture_current_codex_inheritance_hmac_sha256(seal_key=key)

    state["auth"] = None
    monkeypatch.delenv("MATRIX_TEST_PROVIDER_TOKEN", raising=False)
    env_absent = benchmark._capture_current_codex_inheritance_hmac_sha256(
        seal_key=key
    )
    monkeypatch.setenv("MATRIX_TEST_PROVIDER_TOKEN", "absent")
    env_literal_absent = (
        benchmark._capture_current_codex_inheritance_hmac_sha256(seal_key=key)
    )
    monkeypatch.setenv("MATRIX_TEST_PROVIDER_TOKEN", "")
    env_empty = benchmark._capture_current_codex_inheritance_hmac_sha256(
        seal_key=key
    )
    assert len({env_absent, env_literal_absent, env_empty}) == 3
    assert temporary_roots
    assert all(not root.exists() for root in temporary_roots)


def test_matrix_codex_inheritance_hmac_cleans_temporary_home_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import agent_codex

    temporary_roots: list[Path] = []

    def prepare(home: object) -> dict[str, object]:
        target = Path(home)
        temporary_roots.append(target.parent)
        target.mkdir(parents=True)
        (target / "config.toml").write_text('service_tier = "priority"\n')
        raise RuntimeError("sentinel")

    monkeypatch.setattr(agent_codex, "prepare_site_ai_codex_home", prepare)

    with pytest.raises(RuntimeError, match="inheritance seal is unavailable"):
        benchmark._capture_current_codex_inheritance_hmac_sha256(seal_key=b"k" * 32)

    assert temporary_roots
    assert all(not root.exists() for root in temporary_roots)


def test_matrix_codex_inheritance_hmac_excludes_model_and_effort() -> None:
    import inspect

    parameters = inspect.signature(
        benchmark._capture_current_codex_inheritance_hmac_sha256
    ).parameters
    assert set(parameters) == {"seal_key"}
    document = benchmark._matrix_baseline_document(_matrix_test_fingerprint())
    seal = document["codex_inheritance"]
    assert seal == {
        "profile": "webarchiver-matrix-codex-inheritance-v2",
        "opaque_hmac_sha256": "3" * 64,
        "hmac_key_persisted": False,
        "model_and_effort_excluded": True,
        "provider_transport_included": True,
        "authentication_inputs_included": True,
        "native_runtime_identity_included": True,
        "native_runtime_elf_count": 3,
    }


def _matrix_test_generation(
    *,
    run_status: str = "complete",
    candidate_outcome: str = "refused_no_candidate",
    failure_phase: str | None = None,
    failure_classification: str | None = None,
    workflow_status: str | None = "refused",
) -> benchmark._MatrixGenerationScalars:
    return benchmark._MatrixGenerationScalars(
        run_status=run_status,
        candidate_outcome=candidate_outcome,
        failure_phase=failure_phase,
        failure_classification=failure_classification,
        workflow_status=workflow_status,
        host_validation_retries=0,
        wall_elapsed_seconds=12.5,
        usage_complete=True,
        telemetry_complete=True,
        model_calls=1,
        codex_turns=1,
        model_elapsed_seconds=10.0,
        tool_calls=3,
        exec_attempts=2,
        total_tokens=1_000,
        uncached_tokens=250,
    )


def _matrix_test_results(
    *,
    round_prefix: str = "mx",
) -> tuple[benchmark._MatrixCombinationResult, ...]:
    combinations = tuple(
        (model, effort)
        for model in benchmark._MATRIX_MODEL_ORDER
        for effort in benchmark._MATRIX_EFFORT_ORDER
    )
    results: list[benchmark._MatrixCombinationResult] = []
    for index, (model, effort) in enumerate(combinations, start=1):
        slug = benchmark._matrix_round_slug(model, effort)
        base = benchmark._unsupported_matrix_combination_result(
            index=index,
            model=model,
            effort=effort,
            preflight_round=f"{round_prefix}-{index:02d}-{slug}-p",
            run_round=f"{round_prefix}-{index:02d}-{slug}-r",
            acceptance_source_set_sha256=(
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
        )
        if (model, effort) == ("gpt-5.6-luna", "ultra"):
            results.append(base)
            continue
        results.append(
            replace(
                base,
                support_status="supported",
                preflight_status="ready",
                run_status="complete",
                candidate_outcome="refused_no_candidate",
                workflow_status="refused",
                host_validation_retries=0,
                wall_elapsed_seconds=12.5,
                usage_complete=True,
                telemetry_complete=True,
                model_calls=1,
                codex_turns=1,
                model_elapsed_seconds=10.0,
                tool_calls=3,
                exec_attempts=2,
                total_tokens=1_000,
                uncached_tokens=250,
                quality_verdict="not_qualified",
                samples_per_combination=1,
                input_consistency="verified",
            )
        )
    completed = tuple(results)
    for result in completed:
        benchmark._matrix_result_document(result)
    return completed


def _matrix_test_acceptance_receipt() -> dict[str, object]:
    from webarchiver.site_ai.disposable_acceptance import (
        ACCEPTANCE_WALL_SECONDS,
        CLEANUP_SECONDS,
        DISPOSABLE_ACCEPTANCE_PROFILE,
        DISPOSABLE_CLEANUP_PROFILE,
        GENERATION_TIMEOUT_SECONDS,
        QUALIFICATION_PLAN_PROBE_ATTEMPTS,
        QUALIFICATION_PLAN_PROBES_PER_ENTRY,
        SLICE_WALL_SECONDS,
    )

    return {
        "profile": DISPOSABLE_ACCEPTANCE_PROFILE,
        "status": "complete",
        "verdict": "qualified",
        "outcome_classification": "qualified",
        "binding": {
            "generation_report_sha256": "a" * 64,
            "generation_round": "mx-01-luna-low-r",
            "model": "gpt-5.6-luna",
            "reasoning_effort": "low",
            "generation_timeout_seconds": GENERATION_TIMEOUT_SECONDS,
            "candidate_digest": "c" * 64,
            "candidate_file_count": 2,
            "candidate_bytes": 100,
            "harness_sha256": "b" * 64,
            "target_spec_sha256": benchmark._target_spec_sha256(),
            "acceptance_source_set_sha256": (
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
        },
        "limits": {
            "qualification_plan_probe_attempts": (QUALIFICATION_PLAN_PROBE_ATTEMPTS),
            "qualification_plan_probes_per_entry": (
                QUALIFICATION_PLAN_PROBES_PER_ENTRY
            ),
            "max_seconds": ACCEPTANCE_WALL_SECONDS,
            "max_seconds_per_slice": SLICE_WALL_SECONDS,
            "cleanup_seconds": CLEANUP_SECONDS,
        },
        "execution": {
            "started_at": "2026-08-14T00:00:00+00:00",
            "finished_at": "2026-08-14T00:00:30+00:00",
            "elapsed_seconds": 30.0,
            "invocations": 1,
            "qualification_plan_probe_attempts": (QUALIFICATION_PLAN_PROBE_ATTEMPTS),
            "successful_qualification_plan_probe_attempts": (
                QUALIFICATION_PLAN_PROBE_ATTEMPTS
            ),
            "budget_exhausted": False,
            "budget_exhausted_reason": None,
        },
        "checks": [
            {"name": name, "status": "pass"}
            for name in benchmark._MATRIX_ACCEPTANCE_CHECK_NAMES
        ],
        "observations": {
            "target_count": 3,
            "targets_exercised": 3,
            "new_table_count": 2,
            "saved_row_count": 9,
            "artifact_count": 1,
            "capture_count": 3,
            "crawl_plan_count": 1,
        },
        "cleanup": {
            "profile": DISPOSABLE_CLEANUP_PROFILE,
            "status": "ready",
            "elapsed_seconds": 5.0,
            "database_absent": True,
            "roles_absent": True,
            "verified_role_count": 4,
            "candidate_absent": True,
            "release_absent": True,
            "runtime_root_absent": True,
            "invocation_root_absent": True,
            "artifact_root_absent": True,
            "cgroup_empty": True,
            "processes_absent": True,
            "sockets_absent": True,
            "accepted_ref_unchanged": True,
            "runtime_pointer_unchanged": True,
        },
        "production_attestation": "verified",
        "formal_acceptance_performed": False,
        "publication_exercised": False,
    }


def _matrix_test_safe_projection(
    *,
    run_status: str,
    candidate_outcome: str,
    workflow_status: str,
    failure_classification: str | None = None,
) -> dict[str, object]:
    from webarchiver.site_ai.safe_report_projection import (
        SAFE_REPORT_PROJECTION_PROFILE,
    )

    projection: dict[str, object] = {
        "profile": SAFE_REPORT_PROJECTION_PROFILE,
        "run": {
            "round": "mx-01-luna-low-r",
            "mode": "run",
            "status": run_status,
            "candidate_outcome": candidate_outcome,
            "model": "gpt-5.6-luna",
            "reasoning_effort": "low",
            "generation_budget_profile": "time_only",
            "uses_real_llm": True,
            "requested_limits": {"timeout_seconds": 5400},
            "elapsed_seconds": 12.5,
        },
        "workflow": {
            "status": workflow_status,
            "host_validation_retries": 0,
        },
        "generation_usage_status": "valid",
        "generation_usage": {
            "model_calls": 1,
            "codex_turns": 1,
            "telemetry_complete": True,
            "invocations": [
                {
                    "usage_delta_complete": True,
                    "complete": True,
                }
            ],
            "usage": {
                "model_elapsed_seconds": 10.0,
                "tool_calls": 3,
                "exec_attempts": 2,
                "total_tokens": 1_000,
                "uncached_tokens": 250,
            },
        },
    }
    if failure_classification is not None:
        projection["failure"] = {
            "phase": "generation",
            "classification": failure_classification,
        }
    return projection


def _matrix_test_unlock(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[object, benchmark._MatrixUnlockState]:
    binding = benchmark._MatrixBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256="e" * 64,
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )
    matrix = benchmark._MatrixUnlockState(
        owner_pid=os.getpid(),
        owner_thread=threading.current_thread(),
        nonce=b"n" * 32,
        binding=binding,
    )
    capability = object()
    monkeypatch.setattr(
        benchmark,
        "_consume_matrix_unlock_capability",
        lambda value: (
            matrix
            if value is capability
            else pytest.fail("different matrix capability was consumed")
        ),
    )
    monkeypatch.setattr(benchmark, "_stable_harness_sha256", lambda: "b" * 64)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    return capability, matrix


def test_matrix_safe_scalar_projection_keeps_normal_outcomes_and_stops_on_infra() -> (
    None
):
    refusal = benchmark._project_matrix_generation_scalars(
        _matrix_test_safe_projection(
            run_status="complete",
            candidate_outcome="refused_no_candidate",
            workflow_status="refused",
        ),
        round_name="mx-01-luna-low-r",
        model="gpt-5.6-luna",
        effort="low",
    )
    timeout = benchmark._project_matrix_generation_scalars(
        _matrix_test_safe_projection(
            run_status="failed",
            candidate_outcome="failed_no_candidate",
            workflow_status="failed",
            failure_classification="timeout",
        ),
        round_name="mx-01-luna-low-r",
        model="gpt-5.6-luna",
        effort="low",
    )

    assert refusal.run_status == "complete"
    assert refusal.candidate_outcome == "refused_no_candidate"
    assert timeout.run_status == "failed"
    assert timeout.failure_classification == "timeout"
    assert timeout.usage_complete is True
    assert timeout.telemetry_complete is True

    for classification in ("transport_error", "budget_exhausted"):
        with pytest.raises(
            RuntimeError,
            match=f"infrastructure failure: {classification}",
        ):
            benchmark._project_matrix_generation_scalars(
                _matrix_test_safe_projection(
                    run_status="failed",
                    candidate_outcome="failed_no_candidate",
                    workflow_status="failed",
                    failure_classification=classification,
                ),
                round_name="mx-01-luna-low-r",
                model="gpt-5.6-luna",
                effort="low",
            )


@pytest.mark.parametrize("drift_phase", ("before", "after"))
def test_matrix_preflight_report_loader_rechecks_acceptance_source_set(
    monkeypatch: pytest.MonkeyPatch,
    drift_phase: str,
) -> None:
    report = _valid_preflight_report()
    encoded = (json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    captures = (
        ["e" * 64]
        if drift_phase == "before"
        else [_MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256, "e" * 64]
    )
    reads: list[str] = []
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: captures.pop(0),
    )
    monkeypatch.setattr(
        benchmark,
        "_read_preflight_report_bytes",
        lambda round_name: (reads.append(round_name) or encoded),
    )
    monkeypatch.setattr(
        benchmark,
        "_capture_current_codex_inheritance_hmac_sha256",
        lambda *, seal_key: "3" * 64,
    )

    with pytest.raises(RuntimeError, match="source set changed"):
        benchmark._load_matrix_preflight_input_fingerprint(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            codex_inheritance_seal_key=b"k" * 32,
            acceptance_source_set_sha256=(
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
        )

    assert captures == []
    assert reads == ([] if drift_phase == "before" else ["receipt-preflight"])


@pytest.mark.parametrize("drift_phase", ("before", "after"))
def test_matrix_generation_report_loader_rechecks_acceptance_source_set(
    monkeypatch: pytest.MonkeyPatch,
    drift_phase: str,
) -> None:
    from webarchiver.site_ai import safe_report_projection

    captures = (
        ["e" * 64]
        if drift_phase == "before"
        else [_MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256, "e" * 64]
    )
    reads: list[object] = []
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: captures.pop(0),
    )
    monkeypatch.setattr(
        safe_report_projection,
        "load_and_project_finalized_real_generation_report",
        lambda path, **kwargs: (
            reads.append((path, dict(kwargs)))
            or _matrix_test_safe_projection(
                run_status="complete",
                candidate_outcome="refused_no_candidate",
                workflow_status="refused",
            )
        ),
    )

    with pytest.raises(RuntimeError, match="source set changed"):
        benchmark._load_matrix_generation_scalars(
            round_name="mx-01-luna-low-r",
            model="gpt-5.6-luna",
            effort="low",
            acceptance_source_set_sha256=(
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
        )

    assert captures == []
    assert len(reads) == (0 if drift_phase == "before" else 1)


def test_matrix_run_preflight_receipt_loader_rechecks_source_set_after_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = _valid_preflight_report()
    encoded = (json.dumps(report, ensure_ascii=False, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    captures = [_MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256, "e" * 64]
    binding = benchmark._MatrixBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="e" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256="e" * 64,
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )
    state = benchmark._MatrixRoundState(
        owner_pid=os.getpid(),
        owner_thread=threading.current_thread(),
        nonce=b"n" * 32,
        binding=binding,
        round_name="mx-01-luna-max-r",
        mode="run",
        model="gpt-5.6-luna",
        effort="max",
        timeout_seconds=5400,
        preflight_round="receipt-preflight",
    )
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: captures.pop(0),
    )
    monkeypatch.setattr(
        benchmark,
        "_read_preflight_report_bytes",
        lambda _round_name: encoded,
    )

    with pytest.raises(ValueError, match="authority is invalid"):
        benchmark._load_preflight_receipt(
            round_name="receipt-preflight",
            model="gpt-5.6-luna",
            effort="max",
            harness_sha256="e" * 64,
            requested_limits={"timeout_seconds": 5400},
            matrix_round_state=state,
        )

    assert captures == []


def _write_matrix_reader_payload(
    root: Path,
    *,
    round_name: str,
    filename: str,
    payload: bytes,
) -> Path:
    path = (
        root
        / ".artifacts"
        / "site-ai-real-generation"
        / round_name
        / filename
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    path.chmod(0o600)
    return path


def test_matrix_receipt_reader_accepts_only_exact_canonical_writer_bytes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.disposable_acceptance import canonical_receipt_json

    round_name = "matrix-reader"
    filename = "matrix-result.json"
    expected = {"enabled": True, "items": [1, 2], "profile": "reader-test-v1"}
    payload = (canonical_receipt_json(expected, pretty=True) + "\n").encode("ascii")
    _write_matrix_reader_payload(
        tmp_path,
        round_name=round_name,
        filename=filename,
        payload=payload,
    )
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    document, digest = benchmark._read_exact_persisted_matrix_document(
        round_name=round_name,
        filename=filename,
        expected_document=expected,
        max_bytes=len(payload),
    )

    assert document == expected
    assert digest == hashlib.sha256(payload).hexdigest()


@pytest.mark.parametrize(
    ("case", "payload"),
    (
        ("duplicate_key", b'{\n  "value": 1,\n  "value": 1\n}\n'),
        ("nan", b'{\n  "value": NaN\n}\n'),
        ("infinity", b'{\n  "value": Infinity\n}\n'),
        ("overflow_float", b'{\n  "value": 1e309\n}\n'),
        ("projection_mismatch", b'{\n  "value": 2\n}\n'),
        ("noncanonical_whitespace", b'{"value":1}\n'),
        ("non_ascii_encoding", b'{\n  "value": "\xc3\xa9"\n}\n'),
        ("bool_integer_equality", b'{\n  "value": true\n}\n'),
    ),
)
def test_matrix_receipt_reader_rejects_noncanonical_or_ambiguous_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    payload: bytes,
) -> None:
    del case
    round_name = "matrix-reader-invalid"
    filename = "matrix-result.json"
    _write_matrix_reader_payload(
        tmp_path,
        round_name=round_name,
        filename=filename,
        payload=payload,
    )
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(RuntimeError, match="unavailable or invalid"):
        benchmark._read_exact_persisted_matrix_document(
            round_name=round_name,
            filename=filename,
            expected_document={"value": 1},
            max_bytes=4_096,
        )


@pytest.mark.parametrize("link_level", ("file", "round"))
def test_matrix_receipt_reader_rejects_symlinks_at_any_receipt_level(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    link_level: str,
) -> None:
    from webarchiver.site_ai.disposable_acceptance import canonical_receipt_json

    round_name = "matrix-reader-link"
    filename = "matrix-result.json"
    expected = {"value": 1}
    payload = (canonical_receipt_json(expected, pretty=True) + "\n").encode("ascii")
    receipt_parent = (
        tmp_path / ".artifacts" / "site-ai-real-generation" / round_name
    )
    if link_level == "file":
        receipt_parent.mkdir(parents=True)
        target = tmp_path / "outside-matrix-result.json"
        target.write_bytes(payload)
        target.chmod(0o600)
        (receipt_parent / filename).symlink_to(target)
    else:
        receipt_parent.parent.mkdir(parents=True)
        target = tmp_path / "outside-matrix-round"
        target.mkdir()
        target_receipt = target / filename
        target_receipt.write_bytes(payload)
        target_receipt.chmod(0o600)
        receipt_parent.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(RuntimeError, match="unavailable or invalid"):
        benchmark._read_exact_persisted_matrix_document(
            round_name=round_name,
            filename=filename,
            expected_document=expected,
            max_bytes=4_096,
        )


@pytest.mark.parametrize("file_kind", ("directory", "fifo"))
def test_matrix_receipt_reader_rejects_nonregular_files_without_blocking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_kind: str,
) -> None:
    round_name = "matrix-reader-special"
    filename = "matrix-result.json"
    path = (
        tmp_path
        / ".artifacts"
        / "site-ai-real-generation"
        / round_name
        / filename
    )
    path.parent.mkdir(parents=True)
    if file_kind == "directory":
        path.mkdir()
    else:
        os.mkfifo(path, 0o600)
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(RuntimeError, match="unavailable or invalid"):
        benchmark._read_exact_persisted_matrix_document(
            round_name=round_name,
            filename=filename,
            expected_document={"value": 1},
            max_bytes=4_096,
        )


@pytest.mark.parametrize("tamper", ("mode", "hardlink"))
def test_matrix_receipt_reader_rejects_nonexclusive_writer_invariants(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tamper: str,
) -> None:
    from webarchiver.site_ai.disposable_acceptance import canonical_receipt_json

    round_name = "matrix-reader-tamper"
    filename = "matrix-result.json"
    expected = {"value": 1}
    payload = (canonical_receipt_json(expected, pretty=True) + "\n").encode("ascii")
    path = _write_matrix_reader_payload(
        tmp_path,
        round_name=round_name,
        filename=filename,
        payload=payload,
    )
    if tamper == "mode":
        path.chmod(0o640)
    else:
        os.link(path, tmp_path / "matrix-result-hardlink.json")
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(RuntimeError, match="unavailable or invalid"):
        benchmark._read_exact_persisted_matrix_document(
            round_name=round_name,
            filename=filename,
            expected_document=expected,
            max_bytes=4_096,
        )


def test_matrix_receipt_reader_rejects_oversize_before_parsing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai.disposable_acceptance import canonical_receipt_json

    round_name = "matrix-reader-oversize"
    filename = "matrix-result.json"
    expected = {"value": 1}
    expected_payload = (
        canonical_receipt_json(expected, pretty=True) + "\n"
    ).encode("ascii")
    _write_matrix_reader_payload(
        tmp_path,
        round_name=round_name,
        filename=filename,
        payload=expected_payload + b" ",
    )
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)

    with pytest.raises(RuntimeError, match="unavailable or invalid"):
        benchmark._read_exact_persisted_matrix_document(
            round_name=round_name,
            filename=filename,
            expected_document=expected,
            max_bytes=len(expected_payload),
        )


@pytest.mark.parametrize("tampered_receipt", ("baseline", "row"))
def test_matrix_persisted_receipts_bind_exact_acceptance_source_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tampered_receipt: str,
) -> None:
    from webarchiver.site_ai.disposable_acceptance import canonical_receipt_json

    fingerprint = _matrix_test_fingerprint()
    results = _matrix_test_results()
    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    anchor = results[0].preflight_round
    baseline_directory = (
        tmp_path / ".artifacts" / "site-ai-real-generation" / anchor
    )
    baseline_directory.mkdir(parents=True)
    benchmark._persist_matrix_input_baseline(
        first_preflight_round=anchor,
        fingerprint=fingerprint,
    )
    if tampered_receipt == "baseline":
        path = benchmark._matrix_receipt_path(
            anchor,
            "matrix-input-baseline.json",
        )
        document = benchmark._matrix_baseline_document(fingerprint)
    else:
        receipt_round, receipt_name = benchmark._matrix_result_receipt_location(
            results[0],
            matrix_anchor_round=anchor,
        )
        (
            tmp_path
            / ".artifacts"
            / "site-ai-real-generation"
            / receipt_round
        ).mkdir(parents=True)
        benchmark._persist_matrix_combination_result(
            results[0],
            matrix_anchor_round=anchor,
        )
        path = benchmark._matrix_receipt_path(receipt_round, receipt_name)
        document = benchmark._matrix_result_document(results[0])
    tampered = dict(document)
    tampered["acceptance_source_set_sha256"] = "e" * 64
    path.write_bytes(
        (canonical_receipt_json(tampered, pretty=True) + "\n").encode("ascii")
    )
    path.chmod(0o600)

    with pytest.raises(RuntimeError, match="unavailable or invalid"):
        benchmark._load_persisted_matrix_summary_inputs(
            first_preflight_round=anchor,
            fingerprint=fingerprint,
            results=results,
        )


def test_matrix_result_receipt_location_is_anchored_not_result_controlled() -> None:
    results = _matrix_test_results()
    tampered = replace(
        results[1],
        preflight_round="other-02-luna-medium-p",
        run_round="other-02-luna-medium-r",
    )

    with pytest.raises(RuntimeError, match="identity is invalid"):
        benchmark._matrix_result_receipt_location(
            tampered,
            matrix_anchor_round=results[0].preflight_round,
        )


@pytest.mark.parametrize("invalid_digest", ("f" * 63, "F" * 64, "g" * 64))
def test_matrix_receipts_require_lowercase_acceptance_source_sha256(
    invalid_digest: str,
) -> None:
    with pytest.raises(RuntimeError, match="baseline is invalid"):
        benchmark._matrix_baseline_document(
            replace(
                _matrix_test_fingerprint(),
                acceptance_source_set_sha256=invalid_digest,
            )
        )
    with pytest.raises(TypeError, match="result is invalid"):
        benchmark._matrix_result_document(
            replace(
                _matrix_test_results()[0],
                acceptance_source_set_sha256=invalid_digest,
            )
        )


def test_matrix_summary_rechecks_all_inputs_immediately_before_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    results = _matrix_test_results()
    fingerprint = _matrix_test_fingerprint()
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    baseline = benchmark._matrix_baseline_document(fingerprint)
    rows = tuple(benchmark._matrix_result_document(result) for result in results)
    bindings = tuple(
        {
            "index": result.index,
            "model": result.model,
            "effort": result.effort,
            "row_sha256": format(result.index, "x")[-1] * 64,
        }
        for result in results
    )
    changed_bindings = (dict(bindings[0]), *bindings[1:])
    changed_bindings[0]["row_sha256"] = "f" * 64
    loads = [
        (baseline, "a" * 64, rows, bindings),
        (baseline, "a" * 64, rows, tuple(changed_bindings)),
    ]
    writes: list[object] = []
    monkeypatch.setattr(
        benchmark,
        "_load_persisted_matrix_summary_inputs",
        lambda **_kwargs: loads.pop(0),
    )
    monkeypatch.setattr(
        disposable_acceptance,
        "write_receipt_exclusive",
        lambda *_args, **_kwargs: writes.append(object()),
    )

    with pytest.raises(
        RuntimeError, match="persisted matrix inputs changed before summary"
    ):
        benchmark._persist_completed_matrix_summary(
            first_preflight_round=results[0].preflight_round,
            fingerprint=fingerprint,
            results=results,
        )

    assert loads == []
    assert writes == []


def test_matrix_summary_rechecks_current_source_set_before_exclusive_create(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    results = _matrix_test_results()
    fingerprint = _matrix_test_fingerprint()
    baseline = benchmark._matrix_baseline_document(fingerprint)
    rows = tuple(benchmark._matrix_result_document(result) for result in results)
    bindings = tuple(
        {
            "index": result.index,
            "model": result.model,
            "effort": result.effort,
            "row_sha256": format(result.index, "x")[-1] * 64,
        }
        for result in results
    )
    persisted = (baseline, "a" * 64, rows, bindings)
    captures = [_MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256, "e" * 64]
    loads: list[None] = []
    writes: list[object] = []
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: captures.pop(0),
    )
    monkeypatch.setattr(
        benchmark,
        "_load_persisted_matrix_summary_inputs",
        lambda **_kwargs: (loads.append(None) or persisted),
    )
    monkeypatch.setattr(
        disposable_acceptance,
        "write_receipt_exclusive",
        lambda *_args, **_kwargs: writes.append(object()),
    )

    with pytest.raises(RuntimeError, match="source set changed"):
        benchmark._persist_completed_matrix_summary(
            first_preflight_round=results[0].preflight_round,
            fingerprint=fingerprint,
            results=results,
        )

    assert captures == []
    assert loads == [None, None]
    assert writes == []


def test_matrix_contract_is_fixed_ordered_and_each_turn_is_ninety_minutes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    real_persist_baseline = benchmark._persist_matrix_input_baseline
    real_persist_result = benchmark._persist_matrix_combination_result
    real_persist_summary = benchmark._persist_completed_matrix_summary
    calls: list[dict[str, object]] = []
    capability, matrix = _matrix_test_unlock(monkeypatch)
    fingerprint = _matrix_test_fingerprint()
    preflight_loads: list[dict[str, object]] = []
    generation_loads: list[dict[str, object]] = []
    current_input_captures: list[None] = []
    baseline_writes: list[dict[str, object]] = []
    result_writes: list[tuple[benchmark._MatrixCombinationResult, str]] = []
    summary_writes: list[dict[str, object]] = []

    def run_round_locked(**kwargs: object) -> object:
        calls.append(dict(kwargs))
        cap = kwargs.get("_matrix_round_capability")
        assert type(cap) is benchmark._MatrixRoundCapability
        state = benchmark._MATRIX_ROUND_CAPABILITIES.get(cap)
        assert state is not None
        assert state.binding is matrix.binding
        assert kwargs["timeout_seconds"] == 5400
        if kwargs["mode"] == "preflight":
            assert kwargs.get("preflight_round") is None
        else:
            assert kwargs["preflight_round"] == calls[-2]["round_name"]
        # Deliberately contradict both expected statuses.  Raw in-process
        # returns are not authority; finalized loaders below are.
        return {"status": "not_ready", "uses_real_llm": False}

    monkeypatch.setattr(benchmark, "_run_round_locked", run_round_locked)
    monkeypatch.setattr(
        benchmark,
        "_load_matrix_preflight_input_fingerprint",
        lambda **kwargs: (preflight_loads.append(dict(kwargs)) or fingerprint),
    )
    monkeypatch.setattr(
        benchmark,
        "_load_matrix_generation_scalars",
        lambda **kwargs: (
            generation_loads.append(dict(kwargs)) or _matrix_test_generation()
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_capture_current_matrix_input_fingerprint",
        lambda **_kwargs: (current_input_captures.append(None) or fingerprint),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_input_baseline",
        lambda **kwargs: baseline_writes.append(dict(kwargs)),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_combination_result",
        lambda result, *, matrix_anchor_round: result_writes.append(
            (result, matrix_anchor_round)
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_completed_matrix_summary",
        lambda **kwargs: summary_writes.append(dict(kwargs)),
    )
    monkeypatch.setattr(
        benchmark,
        "_evaluate_matrix_combination_acceptance",
        lambda **_kwargs: pytest.fail("refused result reached acceptance"),
    )

    results = benchmark._run_matrix_locked(capability, round_prefix="mx")  # type: ignore[arg-type]

    combinations = [
        (model, effort)
        for model in (
            "gpt-5.6-luna",
            "gpt-5.6-terra",
            "gpt-5.6-sol",
        )
        for effort in ("low", "medium", "high", "xhigh", "max", "ultra")
    ]
    supported_combinations = [
        pair for pair in combinations if pair != ("gpt-5.6-luna", "ultra")
    ]
    assert len(results) == 18
    assert [(item.model, item.effort) for item in results] == combinations
    assert len(calls) == 34
    assert [
        (calls[index]["model"], calls[index]["effort"]) for index in range(0, 34, 2)
    ] == supported_combinations
    assert [calls[index]["mode"] for index in range(34)] == [
        mode for _ in supported_combinations for mode in ("preflight", "run")
    ]
    assert all(
        calls[index]["mode"] == "preflight" and calls[index + 1]["mode"] == "run"
        for index in range(0, 34, 2)
    )
    assert all(call["timeout_seconds"] == 5400 for call in calls)
    assert all(
        result.preflight_status == "ready" and result.run_status == "complete"
        for result in results
        if result.support_status == "supported"
    )
    unsupported = results[5]
    assert (unsupported.model, unsupported.effort) == (
        "gpt-5.6-luna",
        "ultra",
    )
    assert unsupported.support_status == "unsupported"
    assert unsupported.preflight_status == "unsupported_not_run"
    assert unsupported.run_status == "unsupported_not_run"
    assert unsupported.samples_per_combination == 0
    assert unsupported.model_calls == 0
    assert unsupported.total_tokens == 0
    assert unsupported.acceptance_verdict == "not_run"
    assert len(preflight_loads) == 17
    assert len(generation_loads) == 17
    assert [item["round_name"] for item in preflight_loads] == [
        result.preflight_round
        for result in results
        if result.support_status == "supported"
    ]
    assert [item["round_name"] for item in generation_loads] == [
        result.run_round for result in results if result.support_status == "supported"
    ]
    assert all(item["harness_sha256"] == "b" * 64 for item in preflight_loads)
    assert all(
        item["acceptance_source_set_sha256"]
        == _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        for item in (*preflight_loads, *generation_loads)
    )
    assert current_input_captures == [None] * 17
    assert baseline_writes == [
        {
            "first_preflight_round": results[0].preflight_round,
            "fingerprint": fingerprint,
        }
    ]
    assert [result for result, _anchor in result_writes] == list(results)
    assert {anchor for _result, anchor in result_writes} == {results[0].preflight_round}
    assert all(
        result.comparison_scope == "one_shot_descriptive"
        and result.cost_scope == "token_time_tool_proxies_only"
        and result.transport_scope == "inherited_local_codex_provider_transport"
        and result.acceptance_verdict == "not_run"
        for result in results
    )
    assert sum(result.samples_per_combination for result in results) == 17
    assert all(
        result.input_consistency == "verified"
        for result in results
        if result.support_status == "supported"
    )
    baseline_document = benchmark._matrix_baseline_document(fingerprint)
    assert baseline_document["comparison_scope"] == "one_shot_descriptive"
    assert baseline_document["cost_scope"] == "token_time_tool_proxies_only"
    assert baseline_document["transport_scope"] == (
        "inherited_local_codex_provider_transport"
    )
    assert baseline_document["samples_per_supported_combination"] == 1
    assert baseline_document["combination_order"] == "fixed"
    assert baseline_document["randomized"] is False
    assert baseline_document["replicated"] is False
    forbidden_inference_fields = {
        "winner",
        "best_model",
        "rank",
        "ranking",
        "p_value",
        "confidence",
        "confidence_interval",
        "significance",
        "statistical_significance",
    }
    documents = [
        baseline_document,
        *(benchmark._matrix_result_document(result) for result in results),
    ]
    assert all(
        forbidden_inference_fields.isdisjoint(_nested_mapping_keys(document))
        for document in documents
    )
    assert summary_writes == [
        {
            "first_preflight_round": results[0].preflight_round,
            "fingerprint": fingerprint,
            "results": results,
        }
    ]
    from webarchiver.site_ai import disposable_acceptance

    monkeypatch.setattr(benchmark, "REPO_ROOT", tmp_path)
    receipt_locations = {
        (results[0].preflight_round, "matrix-input-baseline.json"),
        *(
            benchmark._matrix_result_receipt_location(
                result,
                matrix_anchor_round=results[0].preflight_round,
            )
            for result in results
        ),
    }
    for receipt_round, _receipt_name in receipt_locations:
        (
            tmp_path
            / ".artifacts"
            / "site-ai-real-generation"
            / receipt_round
        ).mkdir(parents=True, exist_ok=True)
    real_persist_baseline(
        first_preflight_round=results[0].preflight_round,
        fingerprint=fingerprint,
    )
    for result in results:
        real_persist_result(
            result,
            matrix_anchor_round=results[0].preflight_round,
        )
    baseline_path = benchmark._matrix_receipt_path(
        results[0].preflight_round,
        "matrix-input-baseline.json",
    )
    baseline_payload = baseline_path.read_bytes()

    written_summaries: list[dict[str, object]] = []
    monkeypatch.setattr(
        disposable_acceptance,
        "write_receipt_exclusive",
        lambda _path, document, *, pretty: (
            written_summaries.append(dict(document))
            if pretty is True
            else pytest.fail("matrix summary was not pretty")
        ),
    )
    real_persist_summary(
        first_preflight_round=results[0].preflight_round,
        fingerprint=fingerprint,
        results=results,
    )
    assert len(written_summaries) == 1
    summary = written_summaries[0]
    assert summary["profile"] == "webarchiver-site-ai-matrix-summary-v3"
    assert summary["receipt_digest_encoding"] == (
        "canonical_pretty_json_ascii_lf_v1"
    )
    assert summary["baseline"]["profile"] == (
        "webarchiver-site-ai-matrix-input-baseline-v3"
    )
    assert summary["acceptance_source_set_sha256"] == (
        _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
    )
    assert summary["baseline"]["acceptance_source_set_sha256"] == (
        _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
    )
    assert summary["baseline_sha256"] == hashlib.sha256(
        baseline_payload
    ).hexdigest()
    assert summary["combination_count"] == 18
    assert summary["executed_sample_count"] == 17
    assert summary["unsupported_count"] == 1
    assert summary["samples_per_supported_combination"] == 1
    result_receipts = summary["result_receipts"]
    assert type(result_receipts) is list
    assert [
        (item["index"], item["model"], item["effort"])
        for item in result_receipts
    ] == [
        (result.index, result.model, result.effort) for result in results
    ]
    for result, binding in zip(results, result_receipts, strict=True):
        receipt_round, receipt_name = benchmark._matrix_result_receipt_location(
            result,
            matrix_anchor_round=results[0].preflight_round,
        )
        payload = benchmark._matrix_receipt_path(
            receipt_round,
            receipt_name,
        ).read_bytes()
        assert binding["row_sha256"] == hashlib.sha256(payload).hexdigest()
    assert all(
        row["profile"] == "webarchiver-site-ai-matrix-result-v2"
        and row["acceptance_source_set_sha256"]
        == _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        for row in summary["results"]
    )
    assert forbidden_inference_fields.isdisjoint(_nested_mapping_keys(summary))
    assert benchmark._MATRIX_ROUND_CAPABILITIES == {}
    assert id(matrix) not in benchmark._ACTIVE_MATRIX_STATES


def test_matrix_locked_fails_closed_before_any_round_without_live_capability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        benchmark,
        "_run_round_locked",
        lambda **kwargs: calls.append(dict(kwargs)),
    )

    with pytest.raises(RuntimeError, match="capability"):
        benchmark._run_matrix_locked(object(), round_prefix="mx")  # type: ignore[arg-type]

    assert calls == []


def test_direct_locked_round_rejects_matrix_pair_before_resource_allocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allocations: list[str] = []
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        classmethod(lambda _cls: allocations.append("database")),
    )

    with pytest.raises(ValueError, match="live host capability"):
        benchmark._run_round_locked(
            round_name="matrix-direct-locked",
            mode="preflight",
            model="gpt-5.6-terra",
            effort="low",
            timeout_seconds=5400,
            _matrix_round_capability=object(),
        )
    with pytest.raises(ValueError, match="host-issued"):
        benchmark._run_round_locked(
            round_name="matrix-direct-locked",
            mode="preflight",
            model="gpt-5.6-terra",
            effort="low",
            timeout_seconds=5400,
        )

    assert allocations == []


def test_locked_matrix_round_capability_is_exact_bound_and_one_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "_stable_harness_sha256", lambda: "b" * 64)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    binding = benchmark._MatrixBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256="e" * 64,
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )
    matrix = benchmark._MatrixUnlockState(
        owner_pid=os.getpid(),
        owner_thread=threading.current_thread(),
        nonce=b"n" * 32,
        binding=binding,
    )
    benchmark._ACTIVE_MATRIX_STATES.add(id(matrix))
    try:
        capability = benchmark._issue_matrix_round_capability(
            matrix,
            round_name="mx-01-luna-low-p",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="low",
            timeout_seconds=5400,
            preflight_round=None,
        )
        with pytest.raises(ValueError, match="live host capability"):
            benchmark._admit_locked_round_contract(
                round_name="mx-01-luna-medium-p",
                mode="preflight",
                model="gpt-5.6-luna",
                effort="medium",
                timeout_seconds=5400,
                preflight_round=None,
                matrix_round_capability=capability,
            )
        with pytest.raises(ValueError, match="live host capability"):
            benchmark._admit_locked_round_contract(
                round_name="mx-01-luna-low-p",
                mode="preflight",
                model="gpt-5.6-luna",
                effort="low",
                timeout_seconds=5400,
                preflight_round=None,
                matrix_round_capability=capability,
            )

        capability = benchmark._issue_matrix_round_capability(
            matrix,
            round_name="mx-01-luna-low-p",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="low",
            timeout_seconds=5400,
            preflight_round=None,
        )
        state = benchmark._admit_locked_round_contract(
            round_name="mx-01-luna-low-p",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="low",
            timeout_seconds=5400,
            preflight_round=None,
            matrix_round_capability=capability,
        )
        assert state is not None
        assert state.binding is binding
        with pytest.raises(ValueError, match="live host capability"):
            benchmark._admit_locked_round_contract(
                round_name="mx-01-luna-low-p",
                mode="preflight",
                model="gpt-5.6-luna",
                effort="low",
                timeout_seconds=5400,
                preflight_round=None,
                matrix_round_capability=capability,
            )
    finally:
        benchmark._ACTIVE_MATRIX_STATES.discard(id(matrix))
        benchmark._MATRIX_ROUND_CAPABILITIES.clear()


def test_matrix_round_capability_rejects_other_thread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(benchmark, "_stable_harness_sha256", lambda: "b" * 64)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    binding = benchmark._MatrixBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256="e" * 64,
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )
    matrix = benchmark._MatrixUnlockState(
        owner_pid=os.getpid(),
        owner_thread=threading.current_thread(),
        nonce=b"n" * 32,
        binding=binding,
    )
    benchmark._ACTIVE_MATRIX_STATES.add(id(matrix))
    capability = benchmark._issue_matrix_round_capability(
        matrix,
        round_name="mx-01-luna-low-p",
        mode="preflight",
        model="gpt-5.6-luna",
        effort="low",
        timeout_seconds=5400,
        preflight_round=None,
    )
    failures: list[BaseException] = []

    def consume() -> None:
        try:
            benchmark._consume_matrix_round_capability(
                capability,
                round_name="mx-01-luna-low-p",
                mode="preflight",
                model="gpt-5.6-luna",
                effort="low",
                timeout_seconds=5400,
                preflight_round=None,
            )
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=consume)
    thread.start()
    thread.join()
    benchmark._ACTIVE_MATRIX_STATES.discard(id(matrix))

    assert len(failures) == 1
    assert isinstance(failures[0], ValueError)
    assert capability not in benchmark._MATRIX_ROUND_CAPABILITIES


def test_matrix_binding_projects_and_rechecks_acceptance_source_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    current = {"sha256": _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256}
    monkeypatch.setattr(benchmark, "_stable_harness_sha256", lambda: "b" * 64)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: current["sha256"],
    )
    qualification_binding = disposable_acceptance._ProductionQualificationBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256=benchmark._target_spec_sha256(),
        acceptance_contract_sha256=(
            disposable_acceptance._PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ),
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )

    projected = benchmark._binding_from_production_qualification(
        qualification_binding
    )
    assert projected.acceptance_source_set_sha256 == (
        _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
    )

    current["sha256"] = "e" * 64
    with pytest.raises(RuntimeError, match="does not match"):
        benchmark._binding_from_production_qualification(qualification_binding)


def test_matrix_unlock_and_round_admission_reject_source_set_drift_destructively(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = {"sha256": _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256}
    monkeypatch.setattr(benchmark, "_stable_harness_sha256", lambda: "b" * 64)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: current["sha256"],
    )
    binding = benchmark._MatrixBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256="e" * 64,
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )
    unlock = benchmark._MatrixUnlockCapability(
        benchmark._MATRIX_CAPABILITY_ISSUER,
        b"u" * 32,
    )
    unlock_state = benchmark._MatrixUnlockState(
        owner_pid=os.getpid(),
        owner_thread=threading.current_thread(),
        nonce=b"u" * 32,
        binding=binding,
    )
    benchmark._MATRIX_UNLOCK_CAPABILITIES[unlock] = unlock_state
    current["sha256"] = "e" * 64
    with pytest.raises(RuntimeError, match="source set changed"):
        benchmark._consume_matrix_unlock_capability(unlock)
    assert unlock not in benchmark._MATRIX_UNLOCK_CAPABILITIES

    matrix = unlock_state
    benchmark._ACTIVE_MATRIX_STATES.add(id(matrix))
    try:
        with pytest.raises(RuntimeError, match="source set changed"):
            benchmark._issue_matrix_round_capability(
                matrix,
                round_name="mx-01-luna-low-p",
                mode="preflight",
                model="gpt-5.6-luna",
                effort="low",
                timeout_seconds=5400,
                preflight_round=None,
            )

        current["sha256"] = _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        round_capability = benchmark._issue_matrix_round_capability(
            matrix,
            round_name="mx-01-luna-low-p",
            mode="preflight",
            model="gpt-5.6-luna",
            effort="low",
            timeout_seconds=5400,
            preflight_round=None,
        )
        current["sha256"] = "e" * 64
        with pytest.raises(ValueError, match="live host capability"):
            benchmark._consume_matrix_round_capability(
                round_capability,
                round_name="mx-01-luna-low-p",
                mode="preflight",
                model="gpt-5.6-luna",
                effort="low",
                timeout_seconds=5400,
                preflight_round=None,
            )
        assert round_capability not in benchmark._MATRIX_ROUND_CAPABILITIES
    finally:
        benchmark._ACTIVE_MATRIX_STATES.discard(id(matrix))
        benchmark._MATRIX_ROUND_CAPABILITIES.clear()


def test_matrix_capability_types_are_not_publicly_constructible_or_pickleable() -> None:
    import pickle

    with pytest.raises(RuntimeError, match="unavailable"):
        benchmark._MatrixUnlockCapability()
    with pytest.raises(RuntimeError, match="unavailable"):
        benchmark._MatrixRoundCapability()

    unlock = benchmark._MatrixUnlockCapability(
        benchmark._MATRIX_CAPABILITY_ISSUER,
        b"u" * 32,
    )
    round_capability = benchmark._MatrixRoundCapability(
        benchmark._MATRIX_CAPABILITY_ISSUER,
        b"r" * 32,
    )
    with pytest.raises(RuntimeError, match="unavailable"):
        pickle.dumps(unlock)
    with pytest.raises(RuntimeError, match="unavailable"):
        pickle.dumps(round_capability)


def test_matrix_round_prefix_is_tightly_bounded_before_qualification_consumption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consumed: list[object] = []
    from webarchiver.site_ai import disposable_acceptance

    monkeypatch.setattr(
        disposable_acceptance,
        "_consume_production_qualification",
        lambda capability, callback: consumed.append((capability, callback)),
        raising=False,
    )
    for prefix in ("", "-bad", "bad-", "A", "a" * 15, "../escape"):
        with pytest.raises(ValueError, match="prefix"):
            benchmark._run_matrix_after_production_qualification(
                object(),
                round_prefix=prefix,
            )
    assert consumed == []


def test_matrix_stops_when_finalized_preflight_fingerprint_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    capability, matrix = _matrix_test_unlock(monkeypatch)

    def run_round_locked(**kwargs: object) -> object:
        calls.append(dict(kwargs))
        return {"status": "ready"}

    monkeypatch.setattr(benchmark, "_run_round_locked", run_round_locked)
    monkeypatch.setattr(
        benchmark,
        "_load_matrix_preflight_input_fingerprint",
        lambda **_kwargs: (_ for _ in ()).throw(
            RuntimeError("matrix preflight receipt is unavailable")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_load_matrix_generation_scalars",
        lambda **_kwargs: pytest.fail("generation ran after preflight failure"),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_input_baseline",
        lambda **_kwargs: pytest.fail("unverified baseline was persisted"),
    )

    with pytest.raises(RuntimeError, match="preflight receipt is unavailable"):
        benchmark._run_matrix_locked(capability, round_prefix="mx")  # type: ignore[arg-type]

    assert len(calls) == 1
    assert calls[0]["round_name"] == "mx-01-luna-low-p"
    assert benchmark._MATRIX_ROUND_CAPABILITIES == {}
    assert id(matrix) not in benchmark._ACTIVE_MATRIX_STATES


def test_matrix_continues_after_refusal_and_normal_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capability, matrix = _matrix_test_unlock(monkeypatch)
    fingerprint = _matrix_test_fingerprint()
    calls: list[dict[str, object]] = []
    generation_calls: list[dict[str, object]] = []
    persisted: list[benchmark._MatrixCombinationResult] = []

    def run_round_locked(**kwargs: object) -> object:
        calls.append(dict(kwargs))
        return object()

    def load_generation(**kwargs: object) -> benchmark._MatrixGenerationScalars:
        generation_calls.append(dict(kwargs))
        if len(generation_calls) == 1:
            return _matrix_test_generation()
        if len(generation_calls) == 2:
            return _matrix_test_generation(
                run_status="failed",
                candidate_outcome="failed_no_candidate",
                failure_phase="generation",
                failure_classification="timeout",
                workflow_status="failed",
            )
        return _matrix_test_generation()

    monkeypatch.setattr(benchmark, "_run_round_locked", run_round_locked)
    monkeypatch.setattr(
        benchmark,
        "_load_matrix_preflight_input_fingerprint",
        lambda **_kwargs: fingerprint,
    )
    monkeypatch.setattr(benchmark, "_load_matrix_generation_scalars", load_generation)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_matrix_input_fingerprint",
        lambda **_kwargs: fingerprint,
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_input_baseline",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_combination_result",
        lambda result, *, matrix_anchor_round: (
            persisted.append(result)
            if matrix_anchor_round == "mx-01-luna-low-p"
            else pytest.fail("matrix result used a different anchor")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_completed_matrix_summary",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        benchmark,
        "_evaluate_matrix_combination_acceptance",
        lambda **_kwargs: pytest.fail("non-candidate result reached acceptance"),
    )

    results = benchmark._run_matrix_locked(capability, round_prefix="mx")  # type: ignore[arg-type]

    assert len(results) == 18
    assert len(calls) == 34
    assert calls[0]["round_name"] == "mx-01-luna-low-p"
    assert calls[1]["round_name"] == "mx-01-luna-low-r"
    assert results[0].candidate_outcome == "refused_no_candidate"
    assert results[0].run_status == "complete"
    assert results[1].candidate_outcome == "failed_no_candidate"
    assert results[1].run_status == "failed"
    assert results[1].failure_classification == "timeout"
    assert results[5].support_status == "unsupported"
    assert results[5].samples_per_combination == 0
    assert len(generation_calls) == 17
    assert all(item.acceptance_verdict == "not_run" for item in results)
    assert persisted == list(results)
    assert benchmark._MATRIX_ROUND_CAPABILITIES == {}
    assert id(matrix) not in benchmark._ACTIVE_MATRIX_STATES


@pytest.mark.parametrize("classification", ["transport_error", "budget_exhausted"])
def test_matrix_stops_on_infrastructure_failure_after_persisted_samples(
    monkeypatch: pytest.MonkeyPatch,
    classification: str,
) -> None:
    capability, matrix = _matrix_test_unlock(monkeypatch)
    fingerprint = _matrix_test_fingerprint()
    calls: list[dict[str, object]] = []
    generation_calls: list[dict[str, object]] = []
    persisted: list[benchmark._MatrixCombinationResult] = []
    current_captures: list[None] = []

    monkeypatch.setattr(
        benchmark,
        "_run_round_locked",
        lambda **kwargs: (calls.append(dict(kwargs)) or object()),
    )
    monkeypatch.setattr(
        benchmark,
        "_load_matrix_preflight_input_fingerprint",
        lambda **_kwargs: fingerprint,
    )

    def load_generation(**kwargs: object) -> benchmark._MatrixGenerationScalars:
        generation_calls.append(dict(kwargs))
        if len(generation_calls) == 2:
            raise RuntimeError(
                "matrix generation stopped on infrastructure failure: " + classification
            )
        return _matrix_test_generation()

    monkeypatch.setattr(benchmark, "_load_matrix_generation_scalars", load_generation)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_matrix_input_fingerprint",
        lambda **_kwargs: (current_captures.append(None) or fingerprint),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_input_baseline",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_combination_result",
        lambda result, *, matrix_anchor_round: (
            persisted.append(result)
            if matrix_anchor_round == "mx-01-luna-low-p"
            else pytest.fail("matrix result used a different anchor")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_evaluate_matrix_combination_acceptance",
        lambda **_kwargs: pytest.fail("non-candidate result reached acceptance"),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_completed_matrix_summary",
        lambda **_kwargs: pytest.fail("incomplete matrix wrote a summary"),
    )

    with pytest.raises(RuntimeError, match=f"infrastructure failure: {classification}"):
        benchmark._run_matrix_locked(capability, round_prefix="mx")  # type: ignore[arg-type]

    assert len(calls) == 4
    assert [item["round_name"] for item in generation_calls] == [
        "mx-01-luna-low-r",
        "mx-02-luna-medium-r",
    ]
    assert len(persisted) == 1
    assert persisted[0].run_round == "mx-01-luna-low-r"
    assert current_captures == [None]
    assert benchmark._MATRIX_ROUND_CAPABILITIES == {}
    assert id(matrix) not in benchmark._ACTIVE_MATRIX_STATES


@pytest.mark.parametrize(
    ("drift_on_generation", "expected_persisted"),
    [(1, 0), (17, 17)],
)
def test_matrix_checks_terminal_harness_before_persisting_each_cell(
    monkeypatch: pytest.MonkeyPatch,
    drift_on_generation: int,
    expected_persisted: int,
) -> None:
    capability, matrix = _matrix_test_unlock(monkeypatch)
    fingerprint = _matrix_test_fingerprint()
    calls: list[dict[str, object]] = []
    generation_calls: list[dict[str, object]] = []
    current_captures: list[None] = []
    persisted: list[benchmark._MatrixCombinationResult] = []
    drifted = False

    def stable_harness_sha256() -> str:
        return "f" * 64 if drifted else "b" * 64

    def load_generation(**kwargs: object) -> benchmark._MatrixGenerationScalars:
        nonlocal drifted
        generation_calls.append(dict(kwargs))
        if len(generation_calls) == drift_on_generation:
            drifted = True
        return _matrix_test_generation()

    monkeypatch.setattr(benchmark, "_stable_harness_sha256", stable_harness_sha256)
    monkeypatch.setattr(
        benchmark,
        "_run_round_locked",
        lambda **kwargs: (calls.append(dict(kwargs)) or object()),
    )
    monkeypatch.setattr(
        benchmark,
        "_load_matrix_preflight_input_fingerprint",
        lambda **_kwargs: fingerprint,
    )
    monkeypatch.setattr(benchmark, "_load_matrix_generation_scalars", load_generation)
    monkeypatch.setattr(
        benchmark,
        "_capture_current_matrix_input_fingerprint",
        lambda **_kwargs: (current_captures.append(None) or fingerprint),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_input_baseline",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_combination_result",
        lambda result, *, matrix_anchor_round: (
            persisted.append(result)
            if matrix_anchor_round == "mx-01-luna-low-p"
            else pytest.fail("matrix result used a different anchor")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_completed_matrix_summary",
        lambda **_kwargs: pytest.fail("drifted matrix wrote a summary"),
    )
    monkeypatch.setattr(
        benchmark,
        "_evaluate_matrix_combination_acceptance",
        lambda **_kwargs: pytest.fail("non-candidate result reached acceptance"),
    )

    with pytest.raises(RuntimeError, match="harness changed during combination"):
        benchmark._run_matrix_locked(capability, round_prefix="mx")  # type: ignore[arg-type]

    assert len(generation_calls) == drift_on_generation
    assert len(calls) == 2 * drift_on_generation
    assert len(current_captures) == drift_on_generation - 1
    assert len(persisted) == expected_persisted
    assert generation_calls[-1]["round_name"] not in {
        result.run_round for result in persisted
    }
    assert benchmark._MATRIX_ROUND_CAPABILITIES == {}
    assert id(matrix) not in benchmark._ACTIVE_MATRIX_STATES


def test_matrix_evaluates_each_awaiting_review_combination_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capability, matrix = _matrix_test_unlock(monkeypatch)
    fingerprint = _matrix_test_fingerprint()
    generation_calls: list[dict[str, object]] = []
    acceptance_calls: list[dict[str, object]] = []
    persisted: list[benchmark._MatrixCombinationResult] = []
    accepted = benchmark._MatrixAcceptanceScalars(
        production_smoke="passed",
        business_oracle="passed",
        candidate_review="pending_host_review",
        quality_verdict="pending_host_review",
        acceptance_status="complete",
        acceptance_verdict="qualified",
        acceptance_outcome_classification="qualified",
        acceptance_observations=tuple(
            (name, 3 if name in {"target_count", "targets_exercised"} else 1)
            for name in benchmark._MATRIX_ACCEPTANCE_OBSERVATION_NAMES
        ),
    )
    candidate_failure = benchmark._MatrixAcceptanceScalars(
        production_smoke="not_observed",
        business_oracle="not_observed",
        candidate_review="not_qualified",
        quality_verdict="not_qualified",
        acceptance_status="failed",
        acceptance_verdict="inconclusive",
        acceptance_outcome_classification="candidate_failure",
        acceptance_observations=tuple(
            (name, 3 if name == "target_count" else 0)
            for name in benchmark._MATRIX_ACCEPTANCE_OBSERVATION_NAMES
        ),
    )

    monkeypatch.setattr(benchmark, "_run_round_locked", lambda **_kwargs: object())
    monkeypatch.setattr(
        benchmark,
        "_load_matrix_preflight_input_fingerprint",
        lambda **_kwargs: fingerprint,
    )

    def load_generation(**kwargs: object) -> benchmark._MatrixGenerationScalars:
        generation_calls.append(dict(kwargs))
        if len(generation_calls) in {1, 17}:
            return _matrix_test_generation(
                candidate_outcome="awaiting_review",
                workflow_status="awaiting_review",
            )
        return _matrix_test_generation()

    def evaluate_acceptance(**kwargs: object) -> benchmark._MatrixAcceptanceScalars:
        acceptance_calls.append(dict(kwargs))
        return accepted if len(acceptance_calls) == 1 else candidate_failure

    monkeypatch.setattr(benchmark, "_load_matrix_generation_scalars", load_generation)
    monkeypatch.setattr(
        benchmark,
        "_evaluate_matrix_combination_acceptance",
        evaluate_acceptance,
    )
    monkeypatch.setattr(
        benchmark,
        "_capture_current_matrix_input_fingerprint",
        lambda **_kwargs: fingerprint,
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_input_baseline",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_matrix_combination_result",
        lambda result, *, matrix_anchor_round: (
            persisted.append(result)
            if matrix_anchor_round == "mx-01-luna-low-p"
            else pytest.fail("matrix result used a different anchor")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_persist_completed_matrix_summary",
        lambda **_kwargs: None,
    )

    results = benchmark._run_matrix_locked(capability, round_prefix="mx")  # type: ignore[arg-type]

    assert len(results) == 18
    assert acceptance_calls == [
        {
            "report_path": benchmark._matrix_report_path("mx-01-luna-low-r"),
            "round_name": "mx-01-luna-low-r",
            "model": "gpt-5.6-luna",
            "effort": "low",
            "harness_sha256": "b" * 64,
            "acceptance_source_set_sha256": (
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
        },
        {
            "report_path": benchmark._matrix_report_path("mx-18-sol-ultra-r"),
            "round_name": "mx-18-sol-ultra-r",
            "model": "gpt-5.6-sol",
            "effort": "ultra",
            "harness_sha256": "b" * 64,
            "acceptance_source_set_sha256": (
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
        },
    ]
    assert results[0].acceptance_verdict == "qualified"
    assert results[-1].acceptance_verdict == "inconclusive"
    assert results[-1].acceptance_outcome_classification == "candidate_failure"
    assert results[5].candidate_outcome == "unsupported_not_run"
    assert all(item.acceptance_verdict == "not_run" for item in results[1:-1])
    assert persisted == list(results)
    assert benchmark._MATRIX_ROUND_CAPABILITIES == {}
    assert id(matrix) not in benchmark._ACTIVE_MATRIX_STATES


def test_matrix_combination_qualification_sink_consumes_exactly_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    qualification = object()
    binding = object()
    events: list[object] = []
    report_path = tmp_path / "report.json"
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    monkeypatch.setattr(
        benchmark,
        "_binding_from_production_qualification",
        lambda value: (
            SimpleNamespace(
                acceptance_source_set_sha256=(
                    _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
                )
            )
            if value is binding
            else pytest.fail("different qualification binding was projected")
        ),
    )

    def consume(
        value: object,
        callback: Callable[[object], None],
    ) -> None:
        events.append(("consume", value))
        assert value is qualification
        callback(binding)
        events.append("consume-return")

    def evaluate(
        path: object,
        *,
        identity: object,
        on_qualified: Callable[[object], None],
    ) -> dict[str, object]:
        assert path == report_path
        assert type(identity) is disposable_acceptance.AcceptanceIdentity
        assert identity.round == "mx-01-luna-low-r"
        assert identity.model == "gpt-5.6-luna"
        assert identity.reasoning_effort == "low"
        events.append("evaluate")
        on_qualified(qualification)
        events.append("evaluate-return")
        return _matrix_test_acceptance_receipt()

    monkeypatch.setattr(
        disposable_acceptance,
        "_consume_production_qualification",
        consume,
    )
    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        evaluate,
    )
    monkeypatch.setattr(
        benchmark,
        "_issue_matrix_unlock_capability",
        lambda _value: pytest.fail("combination sink minted matrix authority"),
    )
    monkeypatch.setattr(
        benchmark,
        "_run_matrix_after_production_qualification",
        lambda *_args, **_kwargs: pytest.fail("combination sink recursed"),
    )

    observed = benchmark._evaluate_matrix_combination_acceptance(
        report_path=report_path,
        round_name="mx-01-luna-low-r",
        model="gpt-5.6-luna",
        effort="low",
        harness_sha256="b" * 64,
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )

    assert observed.acceptance_verdict == "qualified"
    assert observed.production_smoke == "passed"
    assert observed.business_oracle == "passed"
    assert dict(observed.acceptance_observations)["target_count"] == 3
    assert events == [
        "evaluate",
        ("consume", qualification),
        "consume-return",
        "evaluate-return",
    ]


def test_matrix_combination_callback_rejects_different_acceptance_source_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    qualification = object()
    callback_binding = object()
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    monkeypatch.setattr(
        benchmark,
        "_binding_from_production_qualification",
        lambda value: (
            SimpleNamespace(acceptance_source_set_sha256="e" * 64)
            if value is callback_binding
            else pytest.fail("different callback binding was projected")
        ),
    )
    monkeypatch.setattr(
        disposable_acceptance,
        "_consume_production_qualification",
        lambda value, callback: (
            callback(callback_binding)
            if value is qualification
            else pytest.fail("different qualification was consumed")
        ),
    )

    def evaluate(
        _path: object,
        *,
        identity: object,
        on_qualified: Callable[[object], None],
    ) -> dict[str, object]:
        del identity
        on_qualified(qualification)
        return _matrix_test_acceptance_receipt()

    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        evaluate,
    )

    with pytest.raises(RuntimeError, match="source set changed"):
        benchmark._evaluate_matrix_combination_acceptance(
            report_path=tmp_path / "report.json",
            round_name="mx-01-luna-low-r",
            model="gpt-5.6-luna",
            effort="low",
            harness_sha256="b" * 64,
            acceptance_source_set_sha256=(
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
        )


def test_matrix_acceptance_candidate_failure_is_a_descriptive_continuation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    receipt = _matrix_test_acceptance_receipt()
    receipt["status"] = "failed"
    receipt["verdict"] = "inconclusive"
    receipt["outcome_classification"] = "candidate_failure"
    execution = receipt["execution"]
    assert isinstance(execution, dict)
    execution["invocations"] = 0
    execution["qualification_plan_probe_attempts"] = 0
    execution["successful_qualification_plan_probe_attempts"] = 0
    checks = receipt["checks"]
    assert isinstance(checks, list)
    for check in checks:
        assert isinstance(check, dict)
        check["status"] = "not_observed"
    observations = receipt["observations"]
    assert isinstance(observations, dict)
    for name in benchmark._MATRIX_ACCEPTANCE_OBSERVATION_NAMES:
        observations[name] = 3 if name == "target_count" else 0

    projected = benchmark._project_matrix_acceptance_receipt(
        receipt,
        expected_round="mx-01-luna-low-r",
        expected_model="gpt-5.6-luna",
        expected_effort="low",
        expected_harness_sha256="b" * 64,
        expected_acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
        qualification_callbacks=0,
        qualification_consumptions=0,
    )

    assert projected.acceptance_status == "failed"
    assert projected.acceptance_verdict == "inconclusive"
    assert projected.acceptance_outcome_classification == "candidate_failure"
    assert projected.production_smoke == "not_observed"
    assert projected.business_oracle == "not_observed"


@pytest.mark.parametrize(
    "outcome",
    ["platform_failure", "cleanup_failure", "measurement_integrity_failure"],
)
def test_matrix_acceptance_infrastructure_outcome_stops_fail_closed(
    outcome: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    receipt = _matrix_test_acceptance_receipt()
    receipt["status"] = "failed"
    receipt["verdict"] = "inconclusive"
    receipt["outcome_classification"] = outcome

    with pytest.raises(
        RuntimeError,
        match=f"infrastructure failure: {outcome}",
    ):
        benchmark._project_matrix_acceptance_receipt(
            receipt,
            expected_round="mx-01-luna-low-r",
            expected_model="gpt-5.6-luna",
            expected_effort="low",
            expected_harness_sha256="b" * 64,
            expected_acceptance_source_set_sha256=(
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
            qualification_callbacks=0,
            qualification_consumptions=0,
        )


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("binding", "receipt is invalid"),
        ("source_binding", "receipt is invalid"),
        ("limits", "receipt is invalid"),
        ("execution_elapsed", "receipt is invalid"),
        ("cleanup_elapsed", "cleanup is inconclusive"),
    ],
)
def test_matrix_acceptance_rejects_cross_cell_and_elapsed_masquerades(
    case: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    receipt = _matrix_test_acceptance_receipt()
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    if case == "binding":
        binding = receipt["binding"]
        assert isinstance(binding, dict)
        binding["generation_round"] = "mx-02-luna-medium-r"
    elif case == "source_binding":
        binding = receipt["binding"]
        assert isinstance(binding, dict)
        binding["acceptance_source_set_sha256"] = "e" * 64
    elif case == "limits":
        limits = receipt["limits"]
        assert isinstance(limits, dict)
        limits["max_seconds"] = disposable_acceptance.ACCEPTANCE_WALL_SECONDS + 1
    elif case == "execution_elapsed":
        execution = receipt["execution"]
        assert isinstance(execution, dict)
        execution["elapsed_seconds"] = (
            disposable_acceptance.ACCEPTANCE_WALL_SECONDS + 1.0
        )
    else:
        cleanup = receipt["cleanup"]
        assert isinstance(cleanup, dict)
        cleanup["elapsed_seconds"] = disposable_acceptance.CLEANUP_SECONDS + 1.0

    with pytest.raises(RuntimeError, match=message):
        benchmark._project_matrix_acceptance_receipt(
            receipt,
            expected_round="mx-01-luna-low-r",
            expected_model="gpt-5.6-luna",
            expected_effort="low",
            expected_harness_sha256="b" * 64,
            expected_acceptance_source_set_sha256=(
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
            qualification_callbacks=1,
            qualification_consumptions=1,
        )


def test_matrix_combination_rejects_repeated_qualification_callback_before_sink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    qualification = object()
    consumptions: list[object] = []
    monkeypatch.setattr(
        benchmark,
        "_capture_current_acceptance_source_set_sha256",
        lambda: _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256,
    )
    monkeypatch.setattr(
        benchmark,
        "_binding_from_production_qualification",
        lambda _value: SimpleNamespace(
            acceptance_source_set_sha256=(
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            )
        ),
    )

    def consume(
        value: object,
        callback: Callable[[object], None],
    ) -> None:
        consumptions.append(value)
        callback(object())

    def repeat(
        _path: object,
        *,
        identity: object,
        on_qualified: Callable[[object], None],
    ) -> dict[str, object]:
        del identity
        on_qualified(qualification)
        on_qualified(qualification)
        return _matrix_test_acceptance_receipt()

    monkeypatch.setattr(
        disposable_acceptance,
        "_consume_production_qualification",
        consume,
    )
    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        repeat,
    )

    with pytest.raises(RuntimeError, match="callback repeated"):
        benchmark._evaluate_matrix_combination_acceptance(
            report_path=tmp_path / "report.json",
            round_name="mx-01-luna-low-r",
            model="gpt-5.6-luna",
            effort="low",
            harness_sha256="b" * 64,
            acceptance_source_set_sha256=(
                _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
            ),
        )

    assert consumptions == [qualification]


def test_matrix_unlock_capability_consumption_failure_is_destructive() -> None:
    capability = benchmark._MatrixUnlockCapability(
        benchmark._MATRIX_CAPABILITY_ISSUER,
        b"w" * 32,
    )
    binding = benchmark._MatrixBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256="d" * 64,
        acceptance_contract_sha256="e" * 64,
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )
    benchmark._MATRIX_UNLOCK_CAPABILITIES[capability] = benchmark._MatrixUnlockState(
        owner_pid=os.getpid(),
        owner_thread=threading.current_thread(),
        nonce=b"e" * 32,
        binding=binding,
    )

    with pytest.raises(RuntimeError, match="unavailable"):
        benchmark._consume_matrix_unlock_capability(capability)
    with pytest.raises(RuntimeError, match="unavailable"):
        benchmark._consume_matrix_unlock_capability(capability)

    assert capability not in benchmark._MATRIX_UNLOCK_CAPABILITIES


def test_matrix_orchestrator_uses_only_private_consumer_and_one_locked_callback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    qualification = object()
    binding = object()
    events: list[object] = []
    issued_capability = object()
    expected = tuple()

    def consume(capability: object, callback: Callable[[object], None]) -> None:
        events.append(("consume", capability))
        assert capability is qualification
        callback(binding)
        events.append("consume-return")

    @contextmanager
    def exclusive_round_lock():
        events.append("lock-enter")
        try:
            yield
        finally:
            events.append("lock-exit")

    monkeypatch.setattr(
        disposable_acceptance,
        "_consume_production_qualification",
        consume,
        raising=False,
    )
    monkeypatch.setattr(benchmark, "_exclusive_round_lock", exclusive_round_lock)
    monkeypatch.setattr(
        benchmark,
        "_issue_matrix_unlock_capability",
        lambda value: (
            issued_capability
            if value is binding
            else pytest.fail("different qualification binding was issued")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_run_matrix_locked",
        lambda capability, *, round_prefix: (
            events.append(("matrix", capability, round_prefix)) or expected
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_revoke_matrix_unlock_capability",
        lambda capability: events.append(("revoke", capability)),
    )

    result = benchmark._run_matrix_after_production_qualification(
        qualification,
        round_prefix="mx",
    )

    assert result is expected
    assert events == [
        ("consume", qualification),
        "lock-enter",
        ("matrix", issued_capability, "mx"),
        "lock-exit",
        ("revoke", issued_capability),
        "consume-return",
    ]


def test_matrix_orchestrator_propagates_consumer_rejection_without_lock_or_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    events: list[str] = []

    def reject(_capability: object, _callback: Callable[[object], None]) -> None:
        events.append("consume")
        raise RuntimeError("qualification unavailable")

    monkeypatch.setattr(
        disposable_acceptance,
        "_consume_production_qualification",
        reject,
        raising=False,
    )
    monkeypatch.setattr(
        benchmark,
        "_exclusive_round_lock",
        lambda: pytest.fail("lock acquired after qualification rejection"),
    )
    monkeypatch.setattr(
        benchmark,
        "_run_matrix_locked",
        lambda *_args, **_kwargs: pytest.fail(
            "matrix ran after qualification rejection"
        ),
    )

    with pytest.raises(RuntimeError, match="qualification unavailable"):
        benchmark._run_matrix_after_production_qualification(
            object(),
            round_prefix="mx",
        )

    assert events == ["consume"]


def test_private_production_entry_runs_matrix_only_inside_qualified_callback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    report_path = tmp_path / "report.json"
    identity = disposable_acceptance.AcceptanceIdentity(
        round="r124",
        model="gpt-5.6-luna",
        reasoning_effort="max",
    )
    qualification = object()
    expected_matrix = tuple()
    receipt = {
        "verdict": "qualified",
        "production_attestation": "verified",
    }
    callback_active = False
    events: list[object] = []

    def evaluate(
        path: object,
        *,
        identity: object,
        on_qualified: Callable[[object], None],
    ) -> dict[str, object]:
        nonlocal callback_active
        events.append(("evaluate", path, identity))
        callback_active = True
        try:
            on_qualified(qualification)
        finally:
            callback_active = False
        events.append("evaluate-return")
        return receipt

    def run_matrix(
        value: object,
        *,
        round_prefix: str,
    ) -> tuple[benchmark._MatrixCombinationResult, ...]:
        assert callback_active is True
        assert value is qualification
        events.append(("matrix", round_prefix))
        return expected_matrix

    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        evaluate,
    )
    monkeypatch.setattr(
        benchmark,
        "_run_matrix_after_production_qualification",
        run_matrix,
    )

    actual_receipt, actual_matrix = (
        benchmark._evaluate_production_acceptance_then_matrix(
            report_path,
            identity=identity,
            round_prefix="mx",
        )
    )

    assert actual_receipt is receipt
    assert actual_matrix is expected_matrix
    assert events == [
        ("evaluate", report_path, identity),
        ("matrix", "mx"),
        "evaluate-return",
    ]


def test_private_production_entry_does_not_run_matrix_without_qualification(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    receipt = {
        "verdict": "inconclusive",
        "production_attestation": "not_verified",
    }
    identity = disposable_acceptance.AcceptanceIdentity(
        round="r124",
        model="gpt-5.6-luna",
        reasoning_effort="max",
    )
    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        lambda _path, *, identity, on_qualified: receipt,
    )
    monkeypatch.setattr(
        benchmark,
        "_run_matrix_after_production_qualification",
        lambda *_args, **_kwargs: pytest.fail(
            "matrix ran without a production qualification"
        ),
    )

    actual_receipt, actual_matrix = (
        benchmark._evaluate_production_acceptance_then_matrix(
            tmp_path / "report.json",
            identity=identity,
            round_prefix="mx",
        )
    )

    assert actual_receipt is receipt
    assert actual_matrix is None


@pytest.mark.parametrize("verdict", ["not_qualified", "inconclusive"])
def test_private_production_entry_allows_verified_nonqualification_without_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    verdict: str,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    receipt = {
        "verdict": verdict,
        "production_attestation": "verified",
    }
    identity = disposable_acceptance.AcceptanceIdentity(
        round="r124",
        model="gpt-5.6-luna",
        reasoning_effort="max",
    )
    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        lambda _path, *, identity, on_qualified: receipt,
    )
    monkeypatch.setattr(
        benchmark,
        "_run_matrix_after_production_qualification",
        lambda *_args, **_kwargs: pytest.fail(
            "matrix ran for a verified non-qualified acceptance"
        ),
    )

    actual_receipt, actual_matrix = (
        benchmark._evaluate_production_acceptance_then_matrix(
            tmp_path / "report.json",
            identity=identity,
            round_prefix="mx",
        )
    )

    assert actual_receipt is receipt
    assert actual_matrix is None


def test_private_production_entry_rejects_inputs_before_evaluator(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    calls: list[object] = []
    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    identity = disposable_acceptance.AcceptanceIdentity(
        round="r124",
        model="gpt-5.6-luna",
        reasoning_effort="max",
    )

    with pytest.raises(ValueError, match="prefix"):
        benchmark._evaluate_production_acceptance_then_matrix(
            tmp_path / "report.json",
            identity=identity,
            round_prefix="../escape",
        )
    with pytest.raises(TypeError, match="identity"):
        benchmark._evaluate_production_acceptance_then_matrix(
            tmp_path / "report.json",
            identity={
                "round": "r124",
                "model": "gpt-5.6-luna",
                "reasoning_effort": "max",
            },
            round_prefix="mx",
        )

    assert calls == []


def test_private_production_entry_rejects_repeated_or_missing_callback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    identity = disposable_acceptance.AcceptanceIdentity(
        round="r124",
        model="gpt-5.6-luna",
        reasoning_effort="max",
    )
    matrix_calls: list[object] = []
    monkeypatch.setattr(
        benchmark,
        "_run_matrix_after_production_qualification",
        lambda value, *, round_prefix: (
            matrix_calls.append((value, round_prefix)) or tuple()
        ),
    )

    def repeated(
        _path: object,
        *,
        identity: object,
        on_qualified: Callable[[object], None],
    ) -> dict[str, object]:
        on_qualified(object())
        on_qualified(object())
        return {
            "verdict": "qualified",
            "production_attestation": "verified",
        }

    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        repeated,
    )
    with pytest.raises(RuntimeError, match="repeated"):
        benchmark._evaluate_production_acceptance_then_matrix(
            tmp_path / "report.json",
            identity=identity,
            round_prefix="mx",
        )
    assert len(matrix_calls) == 1

    monkeypatch.setattr(
        disposable_acceptance,
        "_evaluate_production_disposable_acceptance",
        lambda _path, *, identity, on_qualified: {
            "verdict": "qualified",
            "production_attestation": "verified",
        },
    )
    with pytest.raises(RuntimeError, match="not completed"):
        benchmark._evaluate_production_acceptance_then_matrix(
            tmp_path / "report.json",
            identity=identity,
            round_prefix="mx",
        )


def test_forged_receipt_binding_and_plain_objects_never_reach_matrix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import disposable_acceptance

    matrix_calls: list[object] = []
    monkeypatch.setattr(
        benchmark,
        "_run_matrix_locked",
        lambda *args, **kwargs: matrix_calls.append((args, kwargs)),
    )
    forged_binding = disposable_acceptance._ProductionQualificationBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256=benchmark._target_spec_sha256(),
        acceptance_contract_sha256=(
            disposable_acceptance._PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ),
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )
    values = (
        forged_binding,
        {
            "verdict": "qualified",
            "production_attestation": "verified",
        },
        True,
        object(),
    )
    for value in values:
        with pytest.raises(disposable_acceptance.DisposableAcceptanceCapabilityError):
            benchmark._run_matrix_after_production_qualification(
                value,
                round_prefix="mx",
            )

    assert matrix_calls == []


def test_constructed_production_binding_cannot_directly_mint_matrix_capability() -> (
    None
):
    from webarchiver.site_ai import disposable_acceptance

    binding = disposable_acceptance._ProductionQualificationBinding(
        generation_report_sha256="a" * 64,
        harness_sha256="b" * 64,
        candidate_digest="c" * 64,
        target_spec_sha256=benchmark._target_spec_sha256(),
        acceptance_contract_sha256=(
            disposable_acceptance._PRODUCTION_ACCEPTANCE_CONTRACT_SHA256
        ),
        acceptance_source_set_sha256=(
            _MATRIX_TEST_ACCEPTANCE_SOURCE_SET_SHA256
        ),
    )

    with pytest.raises(disposable_acceptance.DisposableAcceptanceCapabilityError):
        benchmark._issue_matrix_unlock_capability(binding)

    assert benchmark._MATRIX_UNLOCK_CAPABILITIES == {}


def test_preflight_receipt_binding_is_exact_and_path_free() -> None:
    report = _valid_preflight_report()
    reference = report["sections"]["reference"]
    knowledge = report["sections"]["approved_knowledge"]
    resolver_config = report["sections"]["resolver_config_generation"]
    resolver_observation = report["sections"]["resolver_observation"]
    assert isinstance(reference, dict)
    assert isinstance(knowledge, dict)
    assert isinstance(resolver_config, dict)
    assert isinstance(resolver_observation, dict)
    receipt = benchmark.PreparedPreflightReceipt(
        round_name="receipt-preflight",
        report_sha256="c" * 64,
        harness_sha256="e" * 64,
        requested_limits=_preflight_limits(),
        reference=dict(reference),
        approved_knowledge=dict(knowledge),
        resolver_config_generation=dict(resolver_config),
        resolver_observation=dict(resolver_observation),
    )
    sections: dict[str, object] = {
        "preflight_receipt": receipt.report_section(),
        "reference": dict(reference),
        "approved_knowledge": copy.deepcopy(knowledge),
        "resolver_config_generation": copy.deepcopy(resolver_config),
        "resolver_observation": copy.deepcopy(resolver_observation),
    }
    sections["resolver_observation"]["activation_id_sha256"] = "d" * 64

    benchmark._verify_preflight_receipt_binding(
        receipt,
        sections,
        harness_sha256="e" * 64,
    )

    assert sections["preflight_receipt"] == {
        "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
        "status": "ready",
        "binding": "verified",
        "preflight_round": "receipt-preflight",
        "report_sha256": "c" * 64,
        "harness_sha256": "e" * 64,
    }

    mismatched = copy.deepcopy(sections)
    mismatched_reference = mismatched["reference"]
    assert isinstance(mismatched_reference, dict)
    mismatched_reference["aggregate_sha256"] = "d" * 64
    with pytest.raises(RuntimeError, match="differ"):
        benchmark._verify_preflight_receipt_binding(
            receipt,
            mismatched,
            harness_sha256="e" * 64,
        )
    assert mismatched["preflight_receipt"]["status"] == "failed"
    assert mismatched["preflight_receipt"]["binding"] == "failed"

    for key, replacement in (
        ("aggregate_sha256", "d" * 64),
        ("files", 8),
        ("bytes", 12_346),
    ):
        knowledge_mismatch = copy.deepcopy(sections)
        current_knowledge = knowledge_mismatch["approved_knowledge"]
        assert isinstance(current_knowledge, dict)
        current_knowledge[key] = replacement
        with pytest.raises(RuntimeError, match="differ"):
            benchmark._verify_preflight_receipt_binding(
                receipt,
                knowledge_mismatch,
                harness_sha256="e" * 64,
            )
        assert knowledge_mismatch["preflight_receipt"]["status"] == "failed"
        assert knowledge_mismatch["preflight_receipt"]["binding"] == "failed"

    resolver_mismatch = copy.deepcopy(sections)
    current_resolver = resolver_mismatch["resolver_config_generation"]
    assert isinstance(current_resolver, dict)
    current_resolver["implementation_sha256"] = "d" * 64
    with pytest.raises((RuntimeError, ValueError), match="differ|invalid"):
        benchmark._verify_preflight_receipt_binding(
            receipt,
            resolver_mismatch,
            harness_sha256="e" * 64,
        )
    assert resolver_mismatch["preflight_receipt"]["status"] == "failed"
    assert resolver_mismatch["preflight_receipt"]["binding"] == "failed"

    harness_mismatch = copy.deepcopy(sections)
    with pytest.raises(RuntimeError, match="differ"):
        benchmark._verify_preflight_receipt_binding(
            receipt,
            harness_mismatch,
            harness_sha256="f" * 64,
        )
    assert harness_mismatch["preflight_receipt"]["status"] == "failed"
    assert harness_mismatch["preflight_receipt"]["binding"] == "failed"


@pytest.mark.parametrize(
    "argv",
    (
        ("--auto-accept",),
        ("--replay-rollout", "rollout.jsonl"),
        ("--replay-base-rollout", "base.jsonl"),
        ("--replay-candidate", "candidate"),
        ("--replay-candidate-digest", "0" * 64),
        ("--replay-delta-rollout", "delta.jsonl"),
        ("--revise-after-replay",),
        ("--tool-budget", "160"),
        ("--total-token-budget", "12000000"),
        ("--uncached-token-budget", "1000000"),
    ),
)
def test_fresh_only_parser_rejects_accept_and_replay_flags(
    argv: tuple[str, ...],
) -> None:
    with pytest.raises(SystemExit) as raised:
        benchmark.build_parser().parse_args(argv)

    assert raised.value.code == 2


def test_fresh_only_entrypoint_forwards_no_mutating_or_replay_options(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[dict[str, object]] = []

    def fake_run_round(**kwargs: object) -> dict[str, object]:
        calls.append(dict(kwargs))
        return {"status": "complete"}

    monkeypatch.setattr(benchmark, "run_round", fake_run_round)

    assert (
        benchmark.main(
            [
                "--run",
                "--round",
                "fresh-only",
                "--preflight-round",
                "fresh-preflight",
                "--compact",
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    assert calls == [
        {
            "round_name": "fresh-only",
            "mode": "run",
            "model": "gpt-5.6-luna",
            "effort": "max",
            "timeout_seconds": 5400,
            "preflight_round": "fresh-preflight",
        }
    ]


@pytest.mark.parametrize(
    ("status", "expected_returncode"),
    (("ready", 0), ("complete", 0), ("failed", 2)),
)
def test_run_entrypoint_never_prints_report_values_and_preserves_durable_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: str,
    expected_returncode: int,
) -> None:
    report_path = tmp_path / "durable" / "report.json"
    report = {
        "status": status,
        "job": {"id": "PRIVATE_JOB_VALUE"},
        "database": {"url": "PRIVATE_DATABASE_VALUE"},
        "candidate": {"path": "PRIVATE_CANDIDATE_VALUE"},
        "digest": "PRIVATE_DIGEST_VALUE",
        "url": "PRIVATE_URL_VALUE",
        "prompt": "PRIVATE_PROMPT_VALUE",
        "session": "PRIVATE_SESSION_VALUE",
    }

    def fake_run_round(**_kwargs: object) -> dict[str, object]:
        benchmark._write_json(report_path, report)
        return report

    monkeypatch.setattr(benchmark, "run_round", fake_run_round)

    returncode = benchmark.main(
        [
            "--run",
            "--round",
            "silent-run",
            "--preflight-round",
            "silent-preflight",
        ]
    )

    captured = capsys.readouterr()
    assert returncode == expected_returncode
    assert captured.out == ""
    assert captured.err == ""
    assert json.loads(report_path.read_text(encoding="utf-8")) == report


@pytest.mark.parametrize(
    "argv",
    (
        ("--run", "--round", "fresh-run"),
        ("--preflight", "--preflight-round", "fresh-preflight"),
        (
            "--run",
            "--round",
            "same-round",
            "--preflight-round",
            "same-round",
        ),
        (
            "--run",
            "--round",
            "fresh-run",
            "--preflight-round",
            "../escape",
        ),
    ),
)
def test_run_parser_requires_a_distinct_preflight_round(
    argv: tuple[str, ...],
) -> None:
    with pytest.raises(SystemExit) as raised:
        benchmark.build_parser().parse_args(argv)

    assert raised.value.code == 2


@pytest.mark.parametrize(
    ("mode", "round_name", "preflight_round"),
    (
        ("run", "fresh-run", None),
        ("run", "same-round", "same-round"),
        ("run", "fresh-run", "../escape"),
        ("preflight", "fresh-preflight", "other-preflight"),
    ),
)
def test_run_round_rejects_invalid_receipt_selection_before_allocation(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    round_name: str,
    preflight_round: str | None,
) -> None:
    allocations: list[str] = []
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        classmethod(lambda _cls: allocations.append("database")),
    )

    with pytest.raises(ValueError, match="preflight|round"):
        benchmark.run_round(
            round_name=round_name,
            mode=mode,
            model="gpt-5.6-luna",
            effort="max",
            timeout_seconds=5400,
            preflight_round=preflight_round,
        )

    assert allocations == []


def test_preflight_returns_before_workflow_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from webarchiver.site_ai import review_assets, runtime_composition

    cleanup_calls: list[str] = []

    class Fixture:
        data_url = "postgresql+psycopg://data"

        def provision(self) -> None:
            return None

        def cleanup(self) -> dict[str, object]:
            cleanup_calls.append("cleanup")
            return {
                "profile": "webarchiver-site-ai-database-cleanup-v1",
                "status": "ready",
                "database_absent": True,
                "roles_absent": True,
                "verified_role_count": 4,
            }

    paths = SimpleNamespace(
        root=tmp_path / "work",
        report_dir=tmp_path / "report",
        agent_runs=tmp_path / "agent-runs",
    )
    paths.root.mkdir()
    snapshot = SimpleNamespace(sha256="a" * 64)
    reference = benchmark.PreparedReferenceSnapshot(
        root=tmp_path / "reference",
        sha256="b" * 64,
        section={"status": "ready"},
    )
    generator = SimpleNamespace(approved_knowledge_snapshot=snapshot)
    runtime = SimpleNamespace(runner=SimpleNamespace(generator=generator))

    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        classmethod(lambda _cls: Fixture()),
    )
    monkeypatch.setattr(
        benchmark.RoundPaths,
        "allocate",
        classmethod(lambda _cls, _round_name: paths),
    )
    monkeypatch.setattr(benchmark, "_prepare_cgroup_root", lambda: {"status": "ready"})
    monkeypatch.setattr(
        benchmark, "_configure_environment", lambda *_args, **_kwargs: None
    )
    resolver = SimpleNamespace(config_generation=resolver_static_receipt())
    monkeypatch.setattr(
        benchmark,
        "_start_round_resolver",
        lambda _paths: resolver,
    )
    monkeypatch.setattr(
        benchmark,
        "_run_round_resolver_worker",
        lambda boundary, *, body, initial_report: (
            body(_valid_preflight_report()["sections"]["resolver_observation"])
            if boundary is resolver
            else pytest.fail("different resolver boundary was entered")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_stop_round_resolver",
        lambda boundary: (
            resolver_cleanup_receipt(ready=True)
            if boundary is resolver
            else pytest.fail("different resolver boundary was cleaned")
        ),
    )
    monkeypatch.setattr(benchmark, "_run_migrations", lambda: {"status": "ready"})
    monkeypatch.setattr(
        benchmark, "_reset_candidate_notes", _ready_candidate_reset_receipt
    )
    monkeypatch.setattr(review_assets, "ensure_global_knowledge", lambda: None)
    monkeypatch.setattr(
        review_assets,
        "capture_approved_knowledge_snapshot",
        lambda: snapshot,
    )
    monkeypatch.setattr(
        benchmark,
        "_approved_knowledge_preflight",
        lambda **_kwargs: {"status": "ready", "aggregate_sha256": snapshot.sha256},
    )
    monkeypatch.setattr(benchmark, "_seed_database", lambda _fixture: 7)
    monkeypatch.setattr(benchmark, "_reference_preflight", lambda _paths: reference)
    monkeypatch.setattr(
        benchmark, "_agent_preflight", lambda *_args: {"status": "ready"}
    )
    monkeypatch.setattr(
        runtime_composition,
        "build_production_site_ai_runtime",
        lambda **_kwargs: runtime,
    )
    monkeypatch.setattr(
        benchmark, "_runtime_preflight", lambda *_args: {"status": "ready"}
    )
    monkeypatch.setattr(
        benchmark, "_table_snapshot", lambda *_args, **_kwargs: {"tables": {}}
    )
    monkeypatch.setattr(
        benchmark,
        "_run_workflow",
        lambda *_args, **_kwargs: pytest.fail("preflight executed workflow"),
    )
    monkeypatch.setattr(
        benchmark,
        "_candidate_knowledge_review_snapshot",
        lambda *_args, **_kwargs: {"status": "ready"},
    )
    monkeypatch.setattr(
        benchmark,
        "_attest_reference_snapshot_use_for_report",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(benchmark, "_write_json", lambda *_args: None)

    report = benchmark.run_round(
        round_name="fresh-preflight",
        mode="preflight",
        model="gpt-5.6-luna",
        effort="max",
        timeout_seconds=5400,
    )

    assert report["status"] == "ready"
    assert report["mode"] == "preflight"
    assert report["uses_real_llm"] is False
    assert report["harness_sha256"] == benchmark._stable_harness_sha256()
    assert report["requested_limits"] == {"timeout_seconds": 5400}
    assert "workflow" not in report
    assert report["sections"]["database_cleanup"] == {
        "profile": "webarchiver-site-ai-database-cleanup-v1",
        "status": "ready",
        "database_absent": True,
        "roles_absent": True,
        "verified_role_count": 4,
    }
    assert cleanup_calls == ["cleanup"]


@pytest.mark.parametrize(
    "mismatch",
    (
        "reference_sha256",
        "approved_knowledge_sha256",
        "approved_knowledge_files",
        "approved_knowledge_bytes",
    ),
)
def test_run_preflight_input_mismatch_fails_before_real_model_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mismatch: str,
) -> None:
    from webarchiver.db import session as db_session
    from webarchiver.site_ai import review_assets, runtime_composition

    prior = _valid_preflight_report()
    prior_sections = prior["sections"]
    assert isinstance(prior_sections, dict)
    prior_reference = prior_sections["reference"]
    prior_knowledge = prior_sections["approved_knowledge"]
    prior_resolver = prior_sections["resolver_config_generation"]
    prior_resolver_observation = prior_sections["resolver_observation"]
    assert isinstance(prior_reference, dict)
    assert isinstance(prior_knowledge, dict)
    assert isinstance(prior_resolver, dict)
    assert isinstance(prior_resolver_observation, dict)
    receipt = benchmark.PreparedPreflightReceipt(
        round_name="receipt-preflight",
        report_sha256="c" * 64,
        harness_sha256="e" * 64,
        requested_limits=_preflight_limits(),
        reference=dict(prior_reference),
        approved_knowledge=copy.deepcopy(prior_knowledge),
        resolver_config_generation=copy.deepcopy(prior_resolver),
        resolver_observation=copy.deepcopy(prior_resolver_observation),
    )
    current_reference = copy.deepcopy(prior_reference)
    current_knowledge = copy.deepcopy(prior_knowledge)
    if mismatch == "reference_sha256":
        current_reference["aggregate_sha256"] = "d" * 64
    elif mismatch == "approved_knowledge_sha256":
        current_knowledge["aggregate_sha256"] = "d" * 64
    elif mismatch == "approved_knowledge_files":
        current_knowledge["files"] = int(current_knowledge["files"]) + 1
    else:
        current_knowledge["bytes"] = int(current_knowledge["bytes"]) + 1
    snapshot = SimpleNamespace(sha256=current_knowledge["aggregate_sha256"])
    generator = SimpleNamespace(approved_knowledge_snapshot=snapshot)
    runtime = SimpleNamespace(runner=SimpleNamespace(generator=generator))
    workflow_calls: list[str] = []

    class Fixture:
        data_url = "postgresql+psycopg://data"

        def provision(self) -> None:
            return None

        def cleanup(self) -> dict[str, object]:
            return benchmark._ready_database_cleanup_receipt()

    paths = SimpleNamespace(
        root=tmp_path / "work",
        report_dir=tmp_path / "report",
        agent_runs=tmp_path / "agent-runs",
    )
    paths.root.mkdir()
    prepared_reference = benchmark.PreparedReferenceSnapshot(
        root=tmp_path / "reference",
        sha256=str(current_reference["aggregate_sha256"]),
        section=current_reference,
    )
    monkeypatch.setattr(
        benchmark.DatabaseFixture,
        "allocate",
        classmethod(lambda _cls: Fixture()),
    )
    monkeypatch.setattr(
        benchmark.RoundPaths,
        "allocate",
        classmethod(lambda _cls, _round_name: paths),
    )
    monkeypatch.setattr(benchmark, "_stable_harness_sha256", lambda: "e" * 64)
    monkeypatch.setattr(benchmark, "_load_preflight_receipt", lambda **_kwargs: receipt)
    monkeypatch.setattr(benchmark, "_prepare_cgroup_root", lambda: {"status": "ready"})
    monkeypatch.setattr(
        benchmark,
        "_configure_environment",
        lambda *_args, **_kwargs: None,
    )
    resolver = SimpleNamespace(config_generation=resolver_static_receipt())
    monkeypatch.setattr(
        benchmark,
        "_start_round_resolver",
        lambda _paths: resolver,
    )
    monkeypatch.setattr(
        benchmark,
        "_run_round_resolver_worker",
        lambda boundary, *, body, initial_report: (
            body(_valid_preflight_report()["sections"]["resolver_observation"])
            if boundary is resolver
            else pytest.fail("different resolver boundary was entered")
        ),
    )
    monkeypatch.setattr(
        benchmark,
        "_stop_round_resolver",
        lambda boundary: (
            resolver_cleanup_receipt(ready=True)
            if boundary is resolver
            else pytest.fail("different resolver boundary was cleaned")
        ),
    )
    monkeypatch.setattr(benchmark, "_run_migrations", lambda: {"status": "ready"})
    monkeypatch.setattr(
        benchmark,
        "_reset_candidate_notes",
        _ready_candidate_reset_receipt,
    )
    monkeypatch.setattr(review_assets, "ensure_global_knowledge", lambda: None)
    monkeypatch.setattr(
        review_assets,
        "capture_approved_knowledge_snapshot",
        lambda: snapshot,
    )
    monkeypatch.setattr(
        benchmark,
        "_approved_knowledge_preflight",
        lambda **_kwargs: copy.deepcopy(current_knowledge),
    )
    monkeypatch.setattr(benchmark, "_seed_database", lambda _fixture: 7)
    monkeypatch.setattr(
        benchmark,
        "_reference_preflight",
        lambda _paths: prepared_reference,
    )
    monkeypatch.setattr(
        benchmark,
        "_agent_preflight",
        lambda *_args: {"status": "ready"},
    )
    monkeypatch.setattr(
        runtime_composition,
        "build_production_site_ai_runtime",
        lambda **_kwargs: runtime,
    )
    monkeypatch.setattr(
        benchmark,
        "_run_workflow_with_generator_restore",
        lambda *_args, **_kwargs: workflow_calls.append("model"),
    )
    monkeypatch.setattr(
        benchmark,
        "_finalize_candidate_knowledge_review",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(db_session.engine, "dispose", lambda: None)
    monkeypatch.setattr(benchmark.gc, "collect", lambda: 0)
    monkeypatch.setattr(benchmark, "_write_json", lambda *_args: None)

    report = benchmark.run_round(
        round_name="receipt-run",
        mode="run",
        model="gpt-5.6-luna",
        effort="max",
        timeout_seconds=5400,
        preflight_round="receipt-preflight",
    )

    assert report["status"] == "failed"
    assert report["uses_real_llm"] is False
    assert workflow_calls == []
    assert report["sections"]["preflight_receipt"] == {
        "profile": "webarchiver-site-ai-preflight-receipt-binding-v1",
        "status": "failed",
        "binding": "failed",
        "preflight_round": "receipt-preflight",
        "report_sha256": "c" * 64,
        "harness_sha256": "e" * 64,
    }


def test_workflow_base_exception_remains_primary_when_generator_restore_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = object()
    replacement = object()

    class Runner:
        def __init__(self) -> None:
            self._generator = original

        @property
        def generator(self) -> object:
            return self._generator

        @generator.setter
        def generator(self, value: object) -> None:
            if value is original and self._generator is replacement:
                raise SystemExit("restore interrupted")
            self._generator = value

    runtime = SimpleNamespace(runner=Runner())
    monkeypatch.setattr(
        benchmark,
        "_run_workflow",
        lambda *_args: (_ for _ in ()).throw(KeyboardInterrupt("workflow interrupted")),
    )

    with pytest.raises(KeyboardInterrupt, match="workflow interrupted"):
        benchmark._run_workflow_with_generator_restore(
            runtime,
            apex_id=7,
            paths=SimpleNamespace(report_dir=tmp_path),
            generator=replacement,
        )


def test_workflow_boundary_restores_generator_after_partial_install_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = object()
    replacement = object()

    class Runner:
        def __init__(self) -> None:
            self._generator = original

        @property
        def generator(self) -> object:
            return self._generator

        @generator.setter
        def generator(self, value: object) -> None:
            self._generator = value
            if value is replacement:
                raise KeyboardInterrupt("generator install interrupted")

    runtime = SimpleNamespace(runner=Runner())
    monkeypatch.setattr(
        benchmark,
        "_run_workflow",
        lambda *_args, **_kwargs: pytest.fail("workflow unexpectedly started"),
    )

    with pytest.raises(KeyboardInterrupt, match="generator install interrupted"):
        benchmark._run_workflow_with_generator_restore(
            runtime,
            apex_id=7,
            paths=SimpleNamespace(report_dir=tmp_path),
            generator=replacement,
        )

    assert runtime.runner.generator is original


def test_workflow_boundary_restores_cleanup_after_partial_install_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_generator = object()
    replacement_generator = object()

    def original_cleanup(**_kwargs: object) -> bool:
        return True

    class Runner:
        def __init__(self) -> None:
            self.generator = original_generator
            self._cleanup = original_cleanup

        @property
        def _candidate_knowledge_cleanup(self) -> object:
            return self._cleanup

        @_candidate_knowledge_cleanup.setter
        def _candidate_knowledge_cleanup(self, value: object) -> None:
            self._cleanup = value
            if value is capture:
                raise KeyboardInterrupt("cleanup install interrupted")

    capture = benchmark._CandidateKnowledgeReviewCapture(
        SimpleNamespace(report_dir=tmp_path)
    )
    runtime = SimpleNamespace(runner=Runner())
    monkeypatch.setattr(
        benchmark,
        "_run_workflow",
        lambda *_args, **_kwargs: pytest.fail("workflow unexpectedly started"),
    )

    with pytest.raises(KeyboardInterrupt, match="cleanup install interrupted"):
        benchmark._run_workflow_with_generator_restore(
            runtime,
            apex_id=7,
            paths=SimpleNamespace(report_dir=tmp_path),
            generator=replacement_generator,
            candidate_knowledge_capture=capture,
        )

    assert runtime.runner.generator is original_generator
    assert runtime.runner._candidate_knowledge_cleanup is original_cleanup


def test_workflow_boundary_captures_before_terminal_knowledge_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_generator = object()
    replacement_generator = object()
    events: list[str] = []

    def cleanup(**_kwargs: object) -> bool:
        events.append("cleanup")
        return True

    runner = SimpleNamespace(
        generator=original_generator,
        _candidate_knowledge_cleanup=cleanup,
    )
    runtime = SimpleNamespace(runner=runner)
    capture = benchmark._CandidateKnowledgeReviewCapture(
        SimpleNamespace(report_dir=tmp_path)
    )

    def snapshot(*_args: object, **_kwargs: object) -> dict[str, object]:
        events.append("snapshot")
        return {"status": "ready", "topic_count": 0}

    def run_workflow(*_args: object, **_kwargs: object) -> dict[str, object]:
        assert runner.generator is replacement_generator
        assert runner._candidate_knowledge_cleanup is capture
        assert (
            runner._candidate_knowledge_cleanup(
                apex_domain_id=7,
                candidate_scope_id="job-11",
            )
            is True
        )
        return {"status": "refused", "job_id": 11}

    monkeypatch.setattr(
        benchmark,
        "_candidate_knowledge_review_snapshot",
        snapshot,
    )
    monkeypatch.setattr(benchmark, "_run_workflow", run_workflow)

    result = benchmark._run_workflow_with_generator_restore(
        runtime,
        apex_id=7,
        paths=SimpleNamespace(report_dir=tmp_path),
        generator=replacement_generator,
        candidate_knowledge_capture=capture,
    )

    assert result == {"status": "refused", "job_id": 11}
    assert events == ["snapshot", "cleanup"]
    assert runner.generator is original_generator
    assert runner._candidate_knowledge_cleanup is cleanup


def test_run_workflow_stops_at_review_without_accept_publish_or_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []

    @contextmanager
    def session_scope():
        yield object()

    class ConsoleService:
        def start_job(self, _db: object, **kwargs: object) -> dict[str, int]:
            calls.append(("start_job", kwargs))
            return {"job_id": 11}

    class Runner:
        generator = SimpleNamespace(last_selection_metrics={"selected": "create"})

        def run_once(self, job_id: int) -> None:
            calls.append(("run_once", job_id))

        def accept(self, *_args: object, **_kwargs: object) -> None:
            pytest.fail("fresh benchmark accepted a candidate")

        def publish(self, *_args: object, **_kwargs: object) -> None:
            pytest.fail("fresh benchmark published a candidate")

    class ForbiddenExecution:
        def __getattribute__(self, name: str) -> object:
            raise AssertionError(f"fresh benchmark accessed execution route: {name}")

    runtime = SimpleNamespace(
        session_scope=session_scope,
        console_service=ConsoleService(),
        runner=Runner(),
        execution=ForbiddenExecution(),
    )
    observed = {
        "state": "awaiting_review",
        "candidate_digest": "a" * 64,
        "claim_epoch": 3,
    }
    monkeypatch.setattr(benchmark, "_job", lambda *_args: dict(observed))
    monkeypatch.setattr(
        benchmark,
        "_copy_candidate",
        lambda _runtime, job_id, digest, destination: {
            "job_id": job_id,
            "digest": digest,
            "destination": str(destination),
        },
    )

    result = benchmark._run_workflow(
        runtime,
        apex_id=7,
        paths=SimpleNamespace(report_dir=tmp_path),
    )

    assert result["status"] == "awaiting_review"
    assert result["candidate"]["digest"] == "a" * 64
    assert calls == [
        (
            "start_job",
            {
                "apex_domain_id": 7,
                "operation": "select",
                "target_package_id": None,
                "instruction": None,
            },
        ),
        ("run_once", 11),
    ]


def test_time_only_host_validation_retry_has_no_count_limit() -> None:
    from webarchiver.site_ai.workflow_runner import PublicationRetry

    class Runner:
        def __init__(self) -> None:
            self.calls = 0

        def run_once(self, job_id: int) -> None:
            assert job_id == 17
            self.calls += 1
            if self.calls <= 4:
                raise PublicationRetry("transient validation infrastructure")

    runner = Runner()
    runtime = SimpleNamespace(runner=runner)

    retries = benchmark._run_once_with_host_retry(
        runtime,
        17,
        retry_limit=None,
    )

    assert retries == 4
    assert runner.calls == 5


def test_bounded_host_validation_retry_retains_single_retry_limit() -> None:
    from webarchiver.site_ai.workflow_runner import PublicationRetry

    class Runner:
        def __init__(self) -> None:
            self.calls = 0

        def run_once(self, job_id: int) -> None:
            assert job_id == 19
            self.calls += 1
            raise PublicationRetry("persistent validation infrastructure")

    runner = Runner()
    runtime = SimpleNamespace(runner=runner)

    with pytest.raises(PublicationRetry) as raised:
        benchmark._run_once_with_host_retry(runtime, 19, retry_limit=1)

    assert runner.calls == 2
    assert raised.value.host_validation_retry_count == 1


def test_time_only_host_retry_count_survives_later_non_retry_failure() -> None:
    from webarchiver.site_ai.workflow_runner import PublicationRetry

    terminal = RuntimeError("authored validation failure")

    class Runner:
        def __init__(self) -> None:
            self.calls = 0

        def run_once(self, _job_id: int) -> None:
            self.calls += 1
            if self.calls <= 3:
                raise PublicationRetry("transient validation infrastructure")
            raise terminal

    runner = Runner()

    with pytest.raises(RuntimeError) as raised:
        benchmark._run_once_with_host_retry(
            SimpleNamespace(runner=runner),
            23,
            retry_limit=None,
        )

    assert raised.value is terminal
    assert raised.value.host_validation_retry_count == 3


@pytest.mark.parametrize("snapshot_fails", [False, True])
def test_benchmark_seals_then_cleans_exact_job_knowledge_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    snapshot_fails: bool,
) -> None:
    from webarchiver.site_ai import review_assets

    events: list[tuple[str, int, str]] = []

    def capture(
        _paths: object,
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> dict[str, object]:
        events.append(("snapshot", apex_domain_id, candidate_scope_id))
        if snapshot_fails:
            raise RuntimeError("snapshot failed")
        return {"status": "ready", "topic_count": 0}

    def remove(*, apex_domain_id: int, candidate_scope_id: str) -> bool:
        events.append(("cleanup", apex_domain_id, candidate_scope_id))
        return True

    monkeypatch.setattr(benchmark, "_candidate_knowledge_review_snapshot", capture)
    monkeypatch.setattr(review_assets, "remove_candidate_knowledge_scope", remove)
    report: dict[str, object] = {
        "status": "complete",
        "sections": {},
        "workflow": {"status": "awaiting_review", "job_id": 17},
    }

    benchmark._finalize_candidate_knowledge_review(
        report,
        SimpleNamespace(report_dir=tmp_path),
        apex_domain_id=9,
    )

    if snapshot_fails:
        assert events == [("snapshot", 9, "job-17")]
        assert report["status"] == "failed"
        assert report["sections"]["candidate_knowledge_review"]["status"] == "failed"
        assert "candidate_knowledge_cleanup" not in report["sections"]
    else:
        assert events == [
            ("snapshot", 9, "job-17"),
            ("cleanup", 9, "job-17"),
        ]
        assert report["status"] == "complete"
        assert report["sections"]["candidate_knowledge_review"] == {
            "status": "ready",
            "topic_count": 0,
        }
        assert report["sections"]["candidate_knowledge_cleanup"] == {
            "status": "ready",
            "removed": True,
        }


@pytest.mark.parametrize("terminal_cleanup_ran", [False, True])
def test_candidate_knowledge_capture_precedes_terminal_cleanup_and_is_reused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal_cleanup_ran: bool,
) -> None:
    events: list[tuple[str, int, str]] = []

    def snapshot(
        _paths: object,
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> dict[str, object]:
        events.append(("snapshot", apex_domain_id, candidate_scope_id))
        return {"status": "ready", "topic_count": 1}

    def cleanup(*, apex_domain_id: int, candidate_scope_id: str) -> bool:
        events.append(("cleanup", apex_domain_id, candidate_scope_id))
        return True

    monkeypatch.setattr(
        benchmark,
        "_candidate_knowledge_review_snapshot",
        snapshot,
    )
    capture = benchmark._CandidateKnowledgeReviewCapture(
        SimpleNamespace(report_dir=tmp_path)
    )
    capture.bind_cleanup(cleanup)
    if terminal_cleanup_ran:
        assert (
            capture(
                apex_domain_id=9,
                candidate_scope_id="job-17",
            )
            is True
        )
    report: dict[str, object] = {
        "status": "complete",
        "sections": {},
        "workflow": {
            "status": "refused" if terminal_cleanup_ran else "awaiting_review",
            "job_id": 17,
        },
    }

    benchmark._finalize_candidate_knowledge_review(
        report,
        SimpleNamespace(report_dir=tmp_path),
        apex_domain_id=9,
        capture=capture,
    )

    assert events == [
        ("snapshot", 9, "job-17"),
        ("cleanup", 9, "job-17"),
    ]
    assert report["status"] == "complete"
    assert report["sections"]["candidate_knowledge_review"] == {
        "status": "ready",
        "topic_count": 1,
    }
    assert report["sections"]["candidate_knowledge_cleanup"] == {
        "status": "ready",
        "removed": True,
    }


def test_candidate_knowledge_capture_failure_does_not_delete_live_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    def snapshot(*_args: object, **_kwargs: object) -> dict[str, object]:
        events.append("snapshot")
        raise RuntimeError("snapshot failed")

    def cleanup(**_kwargs: object) -> bool:
        events.append("cleanup")
        return True

    monkeypatch.setattr(
        benchmark,
        "_candidate_knowledge_review_snapshot",
        snapshot,
    )
    capture = benchmark._CandidateKnowledgeReviewCapture(
        SimpleNamespace(report_dir=tmp_path)
    )
    capture.bind_cleanup(cleanup)

    with pytest.raises(RuntimeError, match="snapshot failed"):
        capture(apex_domain_id=9, candidate_scope_id="job-17")

    report: dict[str, object] = {
        "status": "complete",
        "sections": {},
        "workflow": {"status": "refused", "job_id": 17},
    }
    benchmark._finalize_candidate_knowledge_review(
        report,
        SimpleNamespace(report_dir=tmp_path),
        apex_domain_id=9,
        capture=capture,
    )

    assert events == ["snapshot", "snapshot"]
    assert report["status"] == "failed"
    assert report["sections"]["candidate_knowledge_review"]["status"] == ("failed")
    assert "candidate_knowledge_cleanup" not in report["sections"]


@pytest.mark.parametrize("baseline_available", [True, False])
def test_candidate_knowledge_review_uses_sealed_invocation_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    baseline_available: bool,
) -> None:
    from webarchiver.site_ai import knowledge_review, review_assets

    baseline = object()
    captured: list[dict[str, object]] = []

    def load_baseline(
        *,
        apex_domain_id: int,
        candidate_scope_id: str,
    ) -> object | None:
        assert apex_domain_id == 9
        assert candidate_scope_id == "job-17"
        return baseline if baseline_available else None

    def capture_snapshot(
        destination: Path,
        **kwargs: object,
    ) -> dict[str, object]:
        captured.append({"destination": destination, **kwargs})
        return {"status": "ready", "topic_count": 1}

    monkeypatch.setattr(
        review_assets,
        "load_candidate_knowledge_invocation_baseline",
        load_baseline,
    )
    monkeypatch.setattr(
        knowledge_review,
        "capture_candidate_review_snapshot",
        capture_snapshot,
    )
    paths = SimpleNamespace(report_dir=tmp_path / "report")

    if not baseline_available:
        with pytest.raises(RuntimeError, match="baseline is unavailable"):
            benchmark._candidate_knowledge_review_snapshot(
                paths,
                apex_domain_id=9,
                candidate_scope_id="job-17",
            )
        assert captured == []
        return

    result = benchmark._candidate_knowledge_review_snapshot(
        paths,
        apex_domain_id=9,
        candidate_scope_id="job-17",
    )

    assert captured[0]["destination"] == (
        paths.report_dir / "candidate-knowledge-review"
    )
    assert captured[0]["candidate_baseline"] is baseline
    assert captured[0]["apex_domain_id"] == 9
    assert captured[0]["candidate_scope_id"] == "job-17"
    assert result["manifest"] == "candidate-knowledge-review/manifest.json"
    assert result["review_cli"] == ("scripts/review_site_ai_candidate_knowledge.py")


def test_benchmark_does_not_invent_candidate_scope_without_a_job() -> None:
    report: dict[str, object] = {
        "status": "ready",
        "sections": {},
    }

    benchmark._finalize_candidate_knowledge_review(
        report,
        SimpleNamespace(),
        apex_domain_id=9,
    )

    assert report == {"status": "ready", "sections": {}}
    assert not hasattr(benchmark, "_route_entries")


def _round_metric(
    *,
    tool_calls: int,
    provider_tool_calls: int | None = None,
    tool_limit: int = 160,
    failed_tool_calls: int = 0,
    rejected_tool_calls: int = 0,
    response_delivery_failures: int = 0,
    exec_attempts: int = 0,
    exec_limit: int = 160,
    total_tokens: int,
    uncached_tokens: int,
    elapsed_seconds: float = 1.0,
) -> dict[str, object]:
    completed_provider_tools = (
        tool_calls if provider_tool_calls is None else provider_tool_calls
    )

    def observed(divisor: int) -> dict[str, int]:
        return {
            "completed_tool_calls": completed_provider_tools // divisor,
            "exec_attempts": exec_attempts // divisor,
            "cumulative_total_tokens": total_tokens // divisor,
            "uncached_input_plus_output_tokens": uncached_tokens // divisor,
        }

    ledger_id = hashlib.sha256(
        f"{tool_calls}:{completed_provider_tools}:{tool_limit}:{failed_tool_calls}:"
        f"{rejected_tool_calls}:{response_delivery_failures}:"
        f"{exec_attempts}:{exec_limit}:"
        f"{total_tokens}:{uncached_tokens}:{elapsed_seconds}".encode()
    ).hexdigest()[:32]

    def stream_budget(divisor: int) -> dict[str, object]:
        current = observed(divisor)
        current_exec = current["exec_attempts"]
        return {
            "profile": "webarchiver-codex-stream-budget-v2",
            "configured": True,
            "observer_attached": True,
            "limits": {
                "completed_tool_calls": tool_limit,
                "exec_attempts": exec_limit,
            },
            "observed": current,
            "exec_attempt_budget": {
                "profile": "webarchiver-codex-exec-attempt-budget-v1",
                "observer_attached": True,
                "scan_complete": True,
                "scan_error": None,
                "limit": exec_limit,
                "observed": current_exec,
                "exhausted": current_exec >= exec_limit,
            },
        }

    tool_name_counts = {"read_notes": tool_calls}
    direct_tool_calls = max(0, completed_provider_tools - tool_calls)
    if direct_tool_calls:
        tool_name_counts["web_search"] = direct_tool_calls
    return {
        "elapsed_seconds": elapsed_seconds,
        "tool_name_counts": tool_name_counts,
        "run_id": f"run-{ledger_id}",
        "authoring_tool_usage": {
            "profile": "webarchiver-authoring-tool-usage-v1",
            "ledger_id": ledger_id,
            "usage_binding": f"run-{ledger_id}",
            "state": "sealed",
            "limit": tool_limit,
            "attempted_tool_calls": tool_calls + rejected_tool_calls,
            "accepted_tool_calls": tool_calls,
            "completed_tool_calls": tool_calls,
            "failed_tool_calls": failed_tool_calls,
            "in_flight_tool_calls": 0,
            "rejected_tool_calls": rejected_tool_calls,
            "response_delivery_failures": response_delivery_failures,
            "exhausted": tool_calls >= tool_limit,
        },
        # These aggregates deliberately double-count a resumed session. The
        # final stream snapshot is the authoritative per-generation value.
        "tool_call_count": completed_provider_tools * 2,
        "usage": {
            "total_tokens": total_tokens * 2,
            "uncached_input_tokens": uncached_tokens * 2,
            "output_tokens": 0,
        },
        "turns": [
            {"stream_budget": stream_budget(2)},
            {"stream_budget": stream_budget(1)},
        ],
    }


def _bind_round_metric_invocation(
    metric: dict[str, object],
    *,
    invocation_index: int,
    conversation_id: str = "conversation-safe",
    codex_turns: int = 1,
    include_audit: bool = False,
) -> dict[str, object]:
    binding = (
        f"{conversation_id}-invocation-{invocation_index}-" f"{invocation_index:032x}"
    )
    metric.update(
        {
            "run_id": conversation_id,
            "conversation_id": conversation_id,
            "generation_invocation_id": binding,
            "generation_invocation_index": invocation_index,
            "generation_invocations": 1,
            "codex_turns": codex_turns,
        }
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    usage["usage_binding"] = binding
    if include_audit:
        metric["authoring_tool_audit"] = {
            "profile": "webarchiver-authoring-tool-audit-v4",
            "ledger_id": usage["ledger_id"],
            "usage_binding": binding,
            "state": "sealed",
            "events": [],
            "closure": {
                "profile": "webarchiver-authoring-closure-audit-v2",
                "lifetime_state": "sealed",
                "state": "open",
                "events": [],
            },
        }
    return metric


def _time_only_metric(
    *,
    invocation_index: int,
    tool_calls: int,
    exec_attempts: int,
    total_tokens: int,
    uncached_tokens: int,
    elapsed_seconds: float = 1.0,
    validated_digest: str | None = None,
    conversation_id: str = "time-only-conversation",
) -> dict[str, object]:
    metric = _bind_round_metric_invocation(
        _round_metric(
            tool_calls=tool_calls,
            tool_limit=max(1, tool_calls),
            exec_attempts=exec_attempts,
            exec_limit=max(1, exec_attempts),
            total_tokens=total_tokens,
            uncached_tokens=uncached_tokens,
            elapsed_seconds=elapsed_seconds,
        ),
        invocation_index=invocation_index,
        conversation_id=conversation_id,
        codex_turns=1,
    )
    for turn in metric["turns"]:
        assert isinstance(turn, dict)
        stream = turn["stream_budget"]
        assert isinstance(stream, dict)
        stream["enforcement_mode"] = "telemetry_only"
        stream["usage_accounting_complete"] = True
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    ledger_id = hashlib.sha256(
        f"time-only-ledger:{invocation_index}".encode()
    ).hexdigest()[:32]
    usage.update(
        {
            "profile": "webarchiver-authoring-tool-usage-time-only-v1",
            "ledger_id": ledger_id,
            "limit": None,
            "exhausted": False,
        }
    )
    sampled_sequences = list(range(1, tool_calls + 1))
    if tool_calls > 256:
        sampled_sequences = [
            *range(1, 129),
            *range(tool_calls - 127, tool_calls + 1),
        ]
    events = [
        _closure_tool_event(sequence, "read_notes") for sequence in sampled_sequences
    ]
    closure = _closure_audit("open", [])
    if validated_digest is not None:
        assert tool_calls > 0
        validation_sequence = sampled_sequences[-1]
        events[-1] = _closure_tool_event(
            validation_sequence,
            "validate_candidate",
        )
        closure = _closure_audit(
            "terminal_only",
            [
                {
                    "sequence": validation_sequence,
                    "transition": "first_validation_succeeded",
                    "candidate_digest": validated_digest,
                }
            ],
        )
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-time-only-v2",
        "ledger_id": ledger_id,
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": events,
        "closure": closure,
    }
    return metric


def test_round_metric_usage_and_audit_bind_to_generation_invocation() -> None:
    metric = _bind_round_metric_invocation(
        _round_metric(
            tool_calls=0,
            tool_limit=10,
            total_tokens=100,
            uncached_tokens=20,
        ),
        invocation_index=1,
        include_audit=True,
    )

    receipt = benchmark._round_budget_metric_authoring_tool_receipt(metric)
    audit = benchmark._round_budget_metric_authoring_tool_audit(metric)

    assert receipt is not None
    assert audit is not None
    assert receipt[0] == audit[0]


@pytest.mark.parametrize(
    "mutation",
    (
        "missing_invocation_id",
        "missing_index",
        "zero_index",
        "wrong_conversation",
        "empty_invocation_id",
        "forged_usage_binding",
        "forged_audit_binding",
    ),
)
def test_round_metric_rejects_partial_or_forged_invocation_binding(
    mutation: str,
) -> None:
    metric = _bind_round_metric_invocation(
        _round_metric(
            tool_calls=0,
            tool_limit=10,
            total_tokens=100,
            uncached_tokens=20,
        ),
        invocation_index=1,
        include_audit=True,
    )
    usage = metric["authoring_tool_usage"]
    audit = metric["authoring_tool_audit"]
    assert isinstance(usage, dict)
    assert isinstance(audit, dict)
    if mutation == "missing_invocation_id":
        metric.pop("generation_invocation_id")
    elif mutation == "missing_index":
        metric.pop("generation_invocation_index")
    elif mutation == "zero_index":
        metric["generation_invocation_index"] = 0
    elif mutation == "wrong_conversation":
        metric["conversation_id"] = "another-conversation"
    elif mutation == "empty_invocation_id":
        metric["generation_invocation_id"] = ""
    elif mutation == "forged_usage_binding":
        usage["usage_binding"] = str(metric["run_id"])
    else:
        audit["usage_binding"] = str(metric["run_id"])

    if mutation == "forged_audit_binding":
        assert benchmark._round_budget_metric_authoring_tool_receipt(metric) is not None
        assert benchmark._round_budget_metric_authoring_tool_audit(metric) is None
    else:
        assert benchmark._round_budget_metric_authoring_tool_receipt(metric) is None
        assert benchmark._round_budget_metric_authoring_tool_audit(metric) is None


def test_round_metric_rejects_swapped_invocation_usage_and_audit() -> None:
    first = _bind_round_metric_invocation(
        _round_metric(
            tool_calls=0,
            tool_limit=10,
            total_tokens=100,
            uncached_tokens=20,
        ),
        invocation_index=1,
        include_audit=True,
    )
    second = _bind_round_metric_invocation(
        _round_metric(
            tool_calls=0,
            tool_limit=10,
            total_tokens=101,
            uncached_tokens=21,
        ),
        invocation_index=2,
        include_audit=True,
    )
    first["authoring_tool_usage"], second["authoring_tool_usage"] = (
        second["authoring_tool_usage"],
        first["authoring_tool_usage"],
    )
    first["authoring_tool_audit"], second["authoring_tool_audit"] = (
        second["authoring_tool_audit"],
        first["authoring_tool_audit"],
    )

    for metric in (first, second):
        assert benchmark._round_budget_metric_authoring_tool_receipt(metric) is None
        assert benchmark._round_budget_metric_authoring_tool_audit(metric) is None


def test_round_metric_legacy_run_binding_remains_supported() -> None:
    metric = _round_metric(
        tool_calls=0,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [],
        "closure": {
            "profile": "webarchiver-authoring-closure-audit-v2",
            "lifetime_state": "sealed",
            "state": "open",
            "events": [],
        },
    }

    assert benchmark._round_budget_metric_authoring_tool_receipt(metric) is not None
    assert benchmark._round_budget_metric_authoring_tool_audit(metric) is not None


def test_round_budget_counts_invocations_and_incremental_codex_turns() -> None:
    metrics = [
        _bind_round_metric_invocation(
            _round_metric(
                tool_calls=1,
                tool_limit=10,
                total_tokens=100,
                uncached_tokens=20,
            ),
            invocation_index=1,
            codex_turns=1,
        ),
        _bind_round_metric_invocation(
            _round_metric(
                tool_calls=1,
                tool_limit=9,
                total_tokens=50,
                uncached_tokens=10,
            ),
            invocation_index=2,
            codex_turns=2,
        ),
    ]

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metrics.pop(0))
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    assert budget.generate(object()) == "ready"
    snapshot = budget.snapshot()
    assert snapshot["model_calls"] == 2
    assert snapshot["generation_invocations"] == 2
    assert snapshot["codex_turns"] == 3


def test_round_budget_is_cumulative_and_passes_only_remaining_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []
            self.environments: list[dict[str, str | None]] = []
            self.metrics = [
                _round_metric(
                    tool_calls=3,
                    tool_limit=10,
                    exec_limit=10,
                    total_tokens=100,
                    uncached_tokens=20,
                    elapsed_seconds=2.0,
                ),
                _round_metric(
                    tool_calls=2,
                    tool_limit=7,
                    exec_limit=10,
                    total_tokens=50,
                    uncached_tokens=10,
                    elapsed_seconds=1.0,
                ),
            ]

        def generate(self, _request: object) -> str:
            self.environments.append(
                {
                    name: os.environ.get(env)
                    for name, env in benchmark._RoundBudgetGenerator._ENV.items()
                }
            )
            self.generation_metrics_history.append(self.metrics.pop(0))
            return "ready"

    for index, env in enumerate(benchmark._RoundBudgetGenerator._ENV.values()):
        monkeypatch.setenv(env, f"original-{index}")
    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=50,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: now[0],
    )

    assert budget.generate(object()) == "ready"
    now[0] = 105.0
    assert budget.generate(object()) == "ready"

    assert delegate.environments == [
        {
            "wall_seconds": "50.0",
            "tool_calls": "10",
            "exec_attempts": "10",
            "total_tokens": "1000",
            "uncached_tokens": "100",
        },
        {
            "wall_seconds": "45.0",
            "tool_calls": "7",
            "exec_attempts": "10",
            "total_tokens": "900",
            "uncached_tokens": "80",
        },
    ]
    for index, env in enumerate(benchmark._RoundBudgetGenerator._ENV.values()):
        assert os.environ[env] == f"original-{index}"
    snapshot = budget.snapshot()
    assert snapshot["consumed"] == {
        "wall_seconds": 5.0,
        "model_elapsed_seconds": 3.0,
        "tool_calls": 5,
        "exec_attempts": 0,
        "total_tokens": 150,
        "uncached_tokens": 30,
    }
    assert snapshot["remaining"] == {
        "wall_seconds": 45.0,
        "tool_calls": 5.0,
        "exec_attempts": 10.0,
        "total_tokens": 850.0,
        "uncached_tokens": 70.0,
    }
    assert snapshot["model_calls"] == 2
    assert snapshot["generation_invocations"] == 2
    assert snapshot["codex_turns"] == 0
    assert snapshot["authoring_tool_usage"] == {
        "ledger_count": 2,
        "attempted": 5,
        "accepted": 5,
        "completed": 5,
        "failed": 0,
        "rejected": 0,
        "response_delivery_failures": 0,
        "in_flight": 0,
        "exhausted": False,
        "complete": True,
    }
    assert snapshot["exhausted"] is False


def test_round_budget_cumulates_direct_and_broker_tool_streams() -> None:
    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []
            self.environments: list[str | None] = []
            self.metrics = [
                _round_metric(
                    tool_calls=2,
                    provider_tool_calls=5,
                    tool_limit=10,
                    total_tokens=100,
                    uncached_tokens=20,
                ),
                _round_metric(
                    tool_calls=1,
                    provider_tool_calls=3,
                    tool_limit=5,
                    total_tokens=50,
                    uncached_tokens=10,
                ),
            ]

        def generate(self, _request: object) -> str:
            self.environments.append(
                os.environ.get(benchmark._RoundBudgetGenerator._ENV["tool_calls"])
            )
            self.generation_metrics_history.append(self.metrics.pop(0))
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    assert budget.generate(object()) == "ready"

    snapshot = budget.snapshot()
    assert delegate.environments == ["10", "5"]
    assert snapshot["codex_completed_tool_calls"] == 8
    assert snapshot["consumed"]["tool_calls"] == 8
    assert snapshot["authoring_tool_usage"]["accepted"] == 3
    assert snapshot["remaining"]["tool_calls"] == 2.0
    assert snapshot["usage_complete"] is True


def test_round_budget_direct_tools_exhaust_shared_round_limit() -> None:
    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=1,
                    provider_tool_calls=4,
                    tool_limit=4,
                    total_tokens=10,
                    uncached_tokens=5,
                )
            )
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=4,
        total_tokens=100,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())

    snapshot = budget.snapshot()
    assert delegate.calls == 1
    assert snapshot["codex_completed_tool_calls"] == 4
    assert snapshot["authoring_tool_usage"]["accepted"] == 1
    assert snapshot["consumed"]["tool_calls"] == 4
    assert snapshot["stop_reason"] == "limit_reached"


def test_round_budget_charges_per_turn_when_tool_stream_dominance_crosses() -> None:
    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []
            self.environments: list[str | None] = []
            self.metrics = [
                _round_metric(
                    tool_calls=0,
                    provider_tool_calls=8,
                    tool_limit=10,
                    total_tokens=10,
                    uncached_tokens=5,
                ),
                _round_metric(
                    tool_calls=2,
                    provider_tool_calls=0,
                    tool_limit=2,
                    total_tokens=10,
                    uncached_tokens=5,
                ),
            ]

        def generate(self, _request: object) -> str:
            self.environments.append(
                os.environ.get(benchmark._RoundBudgetGenerator._ENV["tool_calls"])
            )
            self.generation_metrics_history.append(self.metrics.pop(0))
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=100,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    assert budget.generate(object()) == "ready"

    snapshot = budget.snapshot()
    assert delegate.environments == ["10", "2"]
    assert snapshot["codex_completed_tool_calls"] == 8
    assert snapshot["authoring_tool_usage"]["accepted"] == 2
    assert snapshot["consumed"]["tool_calls"] == 10
    assert snapshot["remaining"]["tool_calls"] == 0.0
    assert snapshot["exhausted"] is True


def test_round_budget_direct_tools_can_block_revision_admission() -> None:
    from webarchiver.site_ai.workflow_runner import (
        ValidationRevisionAdmission,
        ValidationRevisionAdmissionRequest,
    )

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=1,
                    provider_tool_calls=5,
                    tool_limit=12,
                    total_tokens=10,
                    uncached_tokens=5,
                )
            )
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=200,
        tool_calls=12,
        total_tokens=100_000,
        uncached_tokens=60_000,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"

    decision = budget.admit_validation_revision(
        ValidationRevisionAdmissionRequest(
            candidate_digest="a" * 64,
            validation_fingerprint="b" * 64,
        )
    )

    assert decision is ValidationRevisionAdmission.STOP_WITH_CURRENT_CANDIDATE
    snapshot = budget.snapshot()
    assert snapshot["remaining"]["tool_calls"] == 7.0
    assert snapshot["revision_admission"]["last"]["blocked_dimensions"] == [
        "tool_calls"
    ]


def test_round_budget_persists_failed_and_rejected_broker_counters() -> None:
    metric = _round_metric(
        tool_calls=4,
        tool_limit=4,
        failed_tool_calls=2,
        rejected_tool_calls=1,
        response_delivery_failures=1,
        total_tokens=100,
        uncached_tokens=20,
    )

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=4,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    snapshot = budget.snapshot()
    assert snapshot["consumed"]["tool_calls"] == 4
    assert snapshot["authoring_tool_usage"] == {
        "ledger_count": 1,
        "attempted": 5,
        "accepted": 4,
        "completed": 4,
        "failed": 2,
        "rejected": 1,
        "response_delivery_failures": 1,
        "in_flight": 0,
        "exhausted": True,
        "complete": True,
    }


def test_round_budget_stops_before_delegate_after_limit_is_consumed() -> None:
    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=2,
                    tool_limit=2,
                    exec_limit=2,
                    total_tokens=10,
                    uncached_tokens=5,
                )
            )
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=2,
        total_tokens=100,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    budget.generate(object())
    with pytest.raises(benchmark._RoundModelBudgetExceeded) as raised:
        budget.generate(object())

    assert delegate.calls == 1
    assert raised.value.round_budget["exhausted"] is True
    assert raised.value.round_budget["stop_reason"] == "limit_reached"


def test_time_only_generator_always_admits_independent_revision_calls() -> None:
    from webarchiver.site_ai.workflow_runner import (
        GenerationDisposition,
        ValidationRevisionAdmission,
        ValidationRevisionAdmissionRequest,
    )

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=self.calls,
                    tool_calls=200,
                    exec_attempts=300,
                    total_tokens=20_000_000,
                    uncached_tokens=2_000_000,
                    elapsed_seconds=1.5,
                )
            )
            return GenerationDisposition.READY

    delegate = Delegate()
    generator = benchmark._TimeOnlyGenerator(
        delegate,
        timeout_seconds=5400,
    )
    request = ValidationRevisionAdmissionRequest(
        candidate_digest="a" * 64,
        validation_fingerprint="b" * 64,
    )

    assert generator.generate(object()) is GenerationDisposition.READY
    assert (
        generator.admit_validation_revision(request)
        is ValidationRevisionAdmission.PROCEED
    )
    assert generator.generate(object()) is GenerationDisposition.READY
    snapshot = generator.snapshot()
    assert delegate.calls == 2
    assert snapshot["model_calls"] == 2
    assert snapshot["enforcement"] == "per_logical_turn_deadline_only"
    assert snapshot["validation_revision_gets_fresh_deadline"] is True
    assert snapshot["telemetry_complete"] is True
    assert [row["ordinal"] for row in snapshot["invocations"]] == [1, 2]
    assert snapshot["usage"] == {
        "model_elapsed_seconds": 3.0,
        "tool_calls": 400,
        "exec_attempts": 600,
        "total_tokens": 40_000_000,
        "uncached_tokens": 4_000_000,
    }


@pytest.mark.parametrize(
    ("expected_reason", "mutate"),
    (
        (
            "elapsed_invalid",
            lambda metric, _stream: metric.update(
                {"elapsed_seconds": "PRIVATE_ELAPSED", "codex_turns": False}
            ),
        ),
        (
            "turn_count_invalid",
            lambda metric, _stream: (
                metric.update({"codex_turns": False}),
                metric.pop("turns"),
            ),
        ),
        (
            "stream_missing",
            lambda metric, _stream: metric.pop("turns"),
        ),
        (
            "stream_profile_invalid",
            lambda _metric, stream: stream.update(
                {
                    "profile": "PRIVATE_PROFILE",
                    "usage_accounting_complete": False,
                    "observed": "PRIVATE_OBSERVED",
                }
            ),
        ),
        (
            "usage_accounting_incomplete",
            lambda _metric, stream: stream.update(
                {
                    "usage_accounting_complete": False,
                    "observed": "PRIVATE_OBSERVED",
                }
            ),
        ),
        (
            "observed_invalid",
            lambda _metric, stream: stream.update(
                {"observed": {"completed_tool_calls": "PRIVATE_COUNTER"}}
            ),
        ),
    ),
)
def test_time_only_usage_incomplete_reason_is_fixed_and_prioritized(
    expected_reason: str,
    mutate: Callable[[dict[str, object], dict[str, object]], object],
) -> None:
    metric = _time_only_metric(
        invocation_index=1,
        tool_calls=1,
        exec_attempts=1,
        total_tokens=100,
        uncached_tokens=10,
    )
    final_turn = metric["turns"][-1]
    assert isinstance(final_turn, dict)
    stream = final_turn["stream_budget"]
    assert isinstance(stream, dict)
    mutate(metric, stream)

    usage_delta, reason = benchmark._time_only_usage_observation(metric)
    row, _ledger_id, _binding = benchmark._time_only_invocation_observability(
        metric,
        invocation_index=1,
        disposition="error",
        last_audited_candidate_invocation_index=None,
    )

    assert usage_delta is None
    assert reason == expected_reason
    assert reason in benchmark._TIME_ONLY_USAGE_INCOMPLETE_REASON_CODES
    assert row["usage_delta"] is None
    assert row["usage_delta_complete"] is False
    assert row["usage_incomplete_reason_code"] == expected_reason
    assert "PRIVATE" not in reason
    assert "PRIVATE" not in json.dumps(row, sort_keys=True)


def test_time_only_complete_usage_omits_incomplete_reason() -> None:
    metric = _time_only_metric(
        invocation_index=1,
        tool_calls=1,
        exec_attempts=1,
        total_tokens=100,
        uncached_tokens=10,
    )

    row, _ledger_id, _binding = benchmark._time_only_invocation_observability(
        metric,
        invocation_index=1,
        disposition="ready",
        last_audited_candidate_invocation_index=None,
    )

    assert row["usage_delta_complete"] is True
    assert "usage_incomplete_reason_code" not in row


def test_time_only_observability_preserves_header_names_and_never_header_values() -> (
    None
):
    value_canary = "time-only-header-value-must-never-persist"
    metric = _time_only_metric(
        invocation_index=1,
        tool_calls=1,
        exec_attempts=1,
        total_tokens=100,
        uncached_tokens=10,
    )
    audit = metric["authoring_tool_audit"]
    assert isinstance(audit, dict)
    event = audit["events"][0]
    assert isinstance(event, dict)
    event.update(
        {
            "tool_name": "fetch_live_url",
            "operation": "live_url_request",
            "request_header_names": ["accept", "referer"],
        }
    )
    metric["request_headers"] = {"Referer": value_canary}

    row, _ledger_id, _binding = benchmark._time_only_invocation_observability(
        metric,
        invocation_index=1,
        disposition="ready",
        last_audited_candidate_invocation_index=None,
    )

    assert row["complete"] is True
    assert row["tool_events"][0]["request_header_names"] == [
        "accept",
        "referer",
    ]
    assert value_canary not in json.dumps(row, sort_keys=True)


def test_time_only_report_seals_value_free_invocations_and_refusal_binding() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    hidden_binding = "PRIVATE_SESSION_BINDING"
    hidden_prompt = "PRIVATE_PROMPT_TEXT"
    hidden_path = "/private/candidate/router.py"
    hidden_url = "https://private.invalid/secret"
    hidden_reason = "model supplied private refusal reason"
    candidate_digest = "d" * 64

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []
            self.last_audited_digest: str | None = None
            self.last_audited_candidate: object | None = None
            self.last_candidate_visibility_attestation: object | None = None
            self.last_audited_candidate_generation = 0

        def generate(self, _request: object) -> object:
            self.calls += 1
            ready = self.calls < 3
            metric = _time_only_metric(
                invocation_index=self.calls,
                tool_calls=2 if ready else 1,
                exec_attempts=self.calls,
                total_tokens=1_000 * self.calls,
                uncached_tokens=100 * self.calls,
                validated_digest=candidate_digest if ready else None,
                conversation_id=hidden_binding,
            )
            metric.update(
                {
                    "prompt": hidden_prompt,
                    "candidate_path": hidden_path,
                    "target_url": hidden_url,
                    "reason": hidden_reason,
                    "provider_raw": {"digest": candidate_digest},
                }
            )
            self.generation_metrics_history.append(metric)
            if ready:
                self.last_audited_digest = candidate_digest
                self.last_audited_candidate = SimpleNamespace(digest=candidate_digest)
                self.last_candidate_visibility_attestation = object()
                self.last_audited_candidate_generation += 1
                return GenerationDisposition.READY
            return GenerationDisposition.STOP

    delegate = Delegate()
    generator = benchmark._TimeOnlyGenerator(delegate, timeout_seconds=5400)

    assert generator.generate(object()) is GenerationDisposition.READY
    assert generator.generate(object()) is GenerationDisposition.READY
    assert generator.generate(object()) is GenerationDisposition.STOP
    snapshot = generator.snapshot()

    assert snapshot["profile"] == "webarchiver-site-ai-time-only-generation-v3"
    assert snapshot["telemetry_complete"] is True
    assert [row["disposition"] for row in snapshot["invocations"]] == [
        "ready",
        "ready",
        "refused",
    ]
    refusal = snapshot["invocations"][2]
    base_row_keys = {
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
    assert set(snapshot["invocations"][0]) == base_row_keys
    assert set(refusal) == {
        *base_row_keys,
        "refusal_reason_code",
        "last_audited_candidate_invocation_index",
    }
    assert refusal["refusal_reason_code"] == "authoring_agent_refused"
    assert refusal["last_audited_candidate_invocation_index"] == 2
    assert all("refusal_reason_code" not in row for row in snapshot["invocations"][:2])
    first = snapshot["invocations"][0]
    assert first["usage_delta"] == {
        "model_elapsed_seconds": 1.0,
        "codex_turns": 1,
        "tool_calls": 2,
        "exec_attempts": 1,
        "total_tokens": 1_000,
        "uncached_tokens": 100,
    }
    assert first["delivery"] == {
        "attempted": 2,
        "accepted": 2,
        "completed": 2,
        "failed": 0,
        "rejected": 0,
        "response_delivery_failures": 0,
        "in_flight": 0,
        "complete": True,
    }
    assert first["tool_events"][-1] == {
        "sequence": 2,
        "tool_name": "validate_candidate",
        "operation": "generic",
        "failed": False,
        "reason_code": "ok",
    }
    assert first["closure"] == {
        "profile": "webarchiver-authoring-closure-audit-v2",
        "lifetime_state": "sealed",
        "state": "terminal_only",
        "events": [{"sequence": 2, "transition": "first_validation_succeeded"}],
    }
    rendered = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    for forbidden in (
        hidden_binding,
        hidden_prompt,
        hidden_path,
        hidden_url,
        hidden_reason,
        candidate_digest,
        "usage_binding",
        "ledger_id",
        "run_id",
        "conversation_id",
        "generation_invocation_id",
    ):
        assert forbidden not in rendered


def test_time_only_refusal_records_candidate_audited_in_same_invocation() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    digest = "a" * 64

    class Delegate:
        def __init__(self) -> None:
            self.last_audited_digest = None
            self.last_audited_candidate = None
            self.last_candidate_visibility_attestation = None
            self.last_audited_candidate_generation = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.last_audited_digest = digest
            self.last_audited_candidate = SimpleNamespace(digest=digest)
            self.last_candidate_visibility_attestation = object()
            self.last_audited_candidate_generation += 1
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=1,
                    tool_calls=1,
                    exec_attempts=0,
                    total_tokens=100,
                    uncached_tokens=10,
                    validated_digest=digest,
                )
            )
            return GenerationDisposition.STOP

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)

    assert generator.generate(object()) is GenerationDisposition.STOP
    refusal = generator.snapshot()["invocations"][0]
    assert refusal["disposition"] == "refused"
    assert refusal["last_audited_candidate_invocation_index"] == 1


def test_time_only_refusal_keeps_prior_audit_ordinal_without_relabeling() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    digest = "b" * 64

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.last_audited_digest = None
            self.last_audited_candidate = None
            self.last_candidate_visibility_attestation = None
            self.last_audited_candidate_generation = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.calls += 1
            if self.calls == 1:
                self.last_audited_digest = digest
                self.last_audited_candidate = SimpleNamespace(digest=digest)
                self.last_candidate_visibility_attestation = object()
                self.last_audited_candidate_generation += 1
                disposition = GenerationDisposition.READY
            else:
                disposition = GenerationDisposition.STOP
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=self.calls,
                    tool_calls=1,
                    exec_attempts=0,
                    total_tokens=100,
                    uncached_tokens=10,
                    validated_digest=digest if self.calls == 1 else None,
                )
            )
            return disposition

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)

    assert generator.generate(object()) is GenerationDisposition.READY
    assert generator.generate(object()) is GenerationDisposition.STOP

    refusal = generator.snapshot()["invocations"][1]
    assert refusal["disposition"] == "refused"
    assert refusal["last_audited_candidate_invocation_index"] == 1


def test_time_only_uncommitted_proof_replacement_clears_prior_audit_ordinal() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    first_digest = "c" * 64
    replacement_digest = "d" * 64

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.last_audited_digest = None
            self.last_audited_candidate = None
            self.last_candidate_visibility_attestation = None
            self.last_audited_candidate_generation = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.calls += 1
            if self.calls == 1:
                self.last_audited_digest = first_digest
                self.last_audited_candidate = SimpleNamespace(digest=first_digest)
                self.last_candidate_visibility_attestation = object()
                self.last_audited_candidate_generation += 1
                disposition = GenerationDisposition.READY
            else:
                # Simulate a buggy delegate replacing proof fields without the
                # host-owned commit marker. The wrapper must fail closed.
                self.last_audited_digest = replacement_digest
                self.last_audited_candidate = SimpleNamespace(digest=replacement_digest)
                self.last_candidate_visibility_attestation = object()
                disposition = GenerationDisposition.STOP
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=self.calls,
                    tool_calls=1,
                    exec_attempts=0,
                    total_tokens=100,
                    uncached_tokens=10,
                    validated_digest=first_digest if self.calls == 1 else None,
                )
            )
            return disposition

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)

    assert generator.generate(object()) is GenerationDisposition.READY
    assert generator.generate(object()) is GenerationDisposition.STOP

    refusal = generator.snapshot()["invocations"][1]
    assert refusal["disposition"] == "refused"
    assert refusal["last_audited_candidate_invocation_index"] is None


def test_time_only_counter_only_change_cannot_rebind_prior_proof() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    digest = "e" * 64

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.last_audited_digest = None
            self.last_audited_candidate = None
            self.last_candidate_visibility_attestation = None
            self.last_audited_candidate_generation = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.calls += 1
            if self.calls == 1:
                self.last_audited_digest = digest
                self.last_audited_candidate = SimpleNamespace(digest=digest)
                self.last_candidate_visibility_attestation = object()
                self.last_audited_candidate_generation += 1
                disposition = GenerationDisposition.READY
            else:
                self.last_audited_candidate_generation += 1
                disposition = GenerationDisposition.STOP
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=self.calls,
                    tool_calls=1,
                    exec_attempts=0,
                    total_tokens=100,
                    uncached_tokens=10,
                    validated_digest=digest if self.calls == 1 else None,
                )
            )
            return disposition

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)

    assert generator.generate(object()) is GenerationDisposition.READY
    assert generator.generate(object()) is GenerationDisposition.STOP

    refusal = generator.snapshot()["invocations"][1]
    assert refusal["last_audited_candidate_invocation_index"] is None


def test_time_only_initial_preexisting_proof_has_no_invocation_ordinal() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    digest = "f" * 64

    class Delegate:
        def __init__(self) -> None:
            self.last_audited_digest = digest
            self.last_audited_candidate = SimpleNamespace(digest=digest)
            self.last_candidate_visibility_attestation = object()
            self.last_audited_candidate_generation = 7
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=1,
                    tool_calls=1,
                    exec_attempts=0,
                    total_tokens=100,
                    uncached_tokens=10,
                )
            )
            return GenerationDisposition.STOP

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)

    assert generator.generate(object()) is GenerationDisposition.STOP

    refusal = generator.snapshot()["invocations"][0]
    assert refusal["last_audited_candidate_invocation_index"] is None


def test_time_only_observability_is_incomplete_without_gating_future_calls() -> None:
    from webarchiver.site_ai.workflow_runner import (
        GenerationDisposition,
        ValidationRevisionAdmission,
        ValidationRevisionAdmissionRequest,
    )

    secret = "PRIVATE_MALFORMED_AUDIT"

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.calls += 1
            metric = _time_only_metric(
                invocation_index=self.calls,
                tool_calls=1 if self.calls == 1 else 300,
                exec_attempts=0,
                total_tokens=100,
                uncached_tokens=10,
            )
            if self.calls == 1:
                audit = metric["authoring_tool_audit"]
                assert isinstance(audit, dict)
                audit["raw_result"] = secret
            self.generation_metrics_history.append(metric)
            return GenerationDisposition.READY

    delegate = Delegate()
    generator = benchmark._TimeOnlyGenerator(delegate, timeout_seconds=5400)
    admission = ValidationRevisionAdmissionRequest(
        candidate_digest="a" * 64,
        validation_fingerprint="b" * 64,
    )

    assert generator.generate(object()) is GenerationDisposition.READY
    assert (
        generator.admit_validation_revision(admission)
        is ValidationRevisionAdmission.PROCEED
    )
    assert generator.generate(object()) is GenerationDisposition.READY
    snapshot = generator.snapshot()

    assert delegate.calls == 2
    assert snapshot["telemetry_complete"] is False
    malformed, truncated = snapshot["invocations"]
    assert malformed["usage_delta_complete"] is True
    assert malformed["delivery"] == {"complete": False}
    assert malformed["closure"] is None
    assert malformed["complete"] is False
    assert truncated["delivery"]["attempted"] == 300
    assert truncated["delivery"]["complete"] is True
    assert len(truncated["tool_events"]) == 256
    assert truncated["tool_events_complete"] is False
    assert truncated["closure_complete"] is True
    assert truncated["complete"] is False
    assert secret not in json.dumps(snapshot, sort_keys=True)


def test_time_only_missing_and_replayed_metrics_are_value_free_incomplete() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.calls += 1
            if self.calls == 1:
                return GenerationDisposition.READY
            metric = _time_only_metric(
                invocation_index=self.calls,
                tool_calls=1,
                exec_attempts=0,
                total_tokens=100,
                uncached_tokens=10,
            )
            if self.calls == 3:
                first_sealed = self.generation_metrics_history[0]
                first_usage = first_sealed["authoring_tool_usage"]
                first_audit = first_sealed["authoring_tool_audit"]
                usage = metric["authoring_tool_usage"]
                audit = metric["authoring_tool_audit"]
                assert all(
                    isinstance(value, dict)
                    for value in (first_usage, first_audit, usage, audit)
                )
                usage["ledger_id"] = first_usage["ledger_id"]
                audit["ledger_id"] = first_audit["ledger_id"]
            self.generation_metrics_history.append(metric)
            return GenerationDisposition.READY

    delegate = Delegate()
    generator = benchmark._TimeOnlyGenerator(delegate, timeout_seconds=5400)

    for _ in range(3):
        assert generator.generate(object()) is GenerationDisposition.READY
    snapshot = generator.snapshot()

    assert delegate.calls == 3
    assert snapshot["telemetry_rows"] == 3
    assert snapshot["telemetry_complete"] is False
    missing, valid, replayed = snapshot["invocations"]
    assert missing["ordinal"] == 1
    assert missing["usage_delta_complete"] is False
    assert missing["delivery"] == {"complete": False}
    assert valid["ordinal"] == 2
    assert valid["complete"] is True
    assert replayed["ordinal"] == 3
    assert replayed["usage_delta_complete"] is False
    assert replayed["delivery"] == {"complete": False}
    assert replayed["complete"] is False
    rendered = json.dumps(snapshot, sort_keys=True)
    for forbidden in (
        "ledger_id",
        "usage_binding",
        "generation_invocation_id",
        "conversation_id",
    ):
        assert forbidden not in rendered


@pytest.mark.parametrize(
    "field",
    ("generation_invocation_index", "generation_invocations"),
)
def test_time_only_invocation_identity_rejects_boolean_integer_spoofs(
    field: str,
) -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            metric = _time_only_metric(
                invocation_index=1,
                tool_calls=0,
                exec_attempts=0,
                total_tokens=0,
                uncached_tokens=0,
            )
            metric[field] = True
            self.generation_metrics_history.append(metric)
            return GenerationDisposition.READY

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)

    assert generator.generate(object()) is GenerationDisposition.READY
    snapshot = generator.snapshot()

    assert snapshot["telemetry_complete"] is False
    assert snapshot["invocations"][0]["usage_delta_complete"] is False
    assert snapshot["invocations"][0]["delivery"] == {"complete": False}


@pytest.mark.parametrize("elapsed_seconds", (1e308, 6e17))
def test_time_only_elapsed_overflow_is_incomplete_and_json_safe(
    elapsed_seconds: float,
) -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.calls += 1
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=self.calls,
                    tool_calls=0,
                    exec_attempts=0,
                    total_tokens=0,
                    uncached_tokens=0,
                    elapsed_seconds=elapsed_seconds,
                )
            )
            return GenerationDisposition.READY

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)

    assert generator.generate(object()) is GenerationDisposition.READY
    assert generator.generate(object()) is GenerationDisposition.READY
    snapshot = generator.snapshot()

    assert snapshot["telemetry_complete"] is False
    assert math.isfinite(snapshot["usage"]["model_elapsed_seconds"])
    assert "Infinity" not in benchmark._json(snapshot)
    if elapsed_seconds > benchmark._ROUND_METRIC_COUNTER_MAX:
        assert all(
            row["usage_delta_complete"] is False for row in snapshot["invocations"]
        )
    else:
        assert all(
            row["usage_delta_complete"] is True for row in snapshot["invocations"]
        )


def test_time_only_observability_seals_rows_and_never_persists_exception() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    metric = _time_only_metric(
        invocation_index=1,
        tool_calls=1,
        exec_attempts=1,
        total_tokens=100,
        uncached_tokens=10,
    )

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history = [metric]

        def generate(self, _request: object) -> object:
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=1,
                    tool_calls=1,
                    exec_attempts=1,
                    total_tokens=100,
                    uncached_tokens=10,
                )
            )
            return GenerationDisposition.READY

    delegate = Delegate()
    generator = benchmark._TimeOnlyGenerator(delegate, timeout_seconds=5400)
    # The pre-existing row is the baseline, not invocation telemetry.
    assert generator.generate(object()) is GenerationDisposition.READY
    before = generator.snapshot()

    appended = delegate.generation_metrics_history[-1]
    audit = appended["authoring_tool_audit"]
    assert isinstance(audit, dict)
    audit["events"] = [{"raw": "PRIVATE_LATE_MUTATION"}]
    appended["generation_invocation_id"] = "PRIVATE_REBOUND_SESSION"

    assert generator.snapshot() == before
    assert "PRIVATE" not in json.dumps(before, sort_keys=True)

    class FailingDelegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=1,
                    tool_calls=0,
                    exec_attempts=0,
                    total_tokens=0,
                    uncached_tokens=0,
                )
            )
            raise RuntimeError("PRIVATE_PROVIDER_EXCEPTION")

    failing = benchmark._TimeOnlyGenerator(
        FailingDelegate(),
        timeout_seconds=5400,
    )
    with pytest.raises(RuntimeError, match="PRIVATE_PROVIDER_EXCEPTION"):
        failing.generate(object())
    failed_snapshot = failing.snapshot()
    assert failed_snapshot["invocations"][0]["disposition"] == "error"
    assert "PRIVATE_PROVIDER_EXCEPTION" not in json.dumps(
        failed_snapshot,
        sort_keys=True,
    )


def test_attach_time_only_report_detaches_allowlisted_observability() -> None:
    from webarchiver.site_ai.workflow_runner import GenerationDisposition

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.generation_metrics_history.append(
                _time_only_metric(
                    invocation_index=1,
                    tool_calls=0,
                    exec_attempts=0,
                    total_tokens=0,
                    uncached_tokens=0,
                )
            )
            return GenerationDisposition.READY

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)
    assert generator.generate(object()) is GenerationDisposition.READY
    report: dict[str, object] = {
        "generation_metrics": {"raw": "PRIVATE_TOP_METRICS"},
        "authoring_tool_usage": {"raw": "PRIVATE_TOP_USAGE"},
        "authoring_tool_audit": {"raw": "PRIVATE_TOP_AUDIT"},
        "workflow": {
            "generation_metrics": {"raw": "PRIVATE_RAW_METRICS"},
            "authoring_tool_usage": {"raw": "PRIVATE_RAW_USAGE"},
            "authoring_tool_audit": {"raw": "PRIVATE_RAW_AUDIT"},
        },
    }

    benchmark._attach_time_only_generation_report(report, generator)

    for forbidden_key in (
        "generation_metrics",
        "authoring_tool_usage",
        "authoring_tool_audit",
    ):
        assert forbidden_key not in report
        assert forbidden_key not in report["workflow"]
    assert report["generation_usage"] == report["workflow"]["generation_usage"]
    assert report["generation_usage"] is not report["workflow"]["generation_usage"]
    report["generation_usage"]["invocations"][0]["disposition"] = "mutated"
    assert (
        report["workflow"]["generation_usage"]["invocations"][0]["disposition"]
        == "ready"
    )


def test_time_only_generation_failure_uses_only_narrow_ordinal_accessor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.generation_metrics_history.append(
                {
                    **_time_only_metric(
                        invocation_index=1,
                        tool_calls=0,
                        exec_attempts=0,
                        total_tokens=0,
                        uncached_tokens=0,
                    ),
                    "generation_failure": {
                        "profile": "webarchiver-site-ai-generation-failure-v1",
                        "phase": "post_generation",
                        "action": "host_integrity_error",
                    },
                }
            )
            raise RuntimeError("PRIVATE_PROVIDER_EXCEPTION")

    from webarchiver.site_ai import agent_workflow_adapter

    calls: list[tuple[object, int]] = []

    def sealed_accessor(delegate: object, ordinal: int) -> dict[str, str]:
        calls.append((delegate, ordinal))
        return {
            "profile": "webarchiver-site-ai-generation-failure-v1",
            "phase": "provider_turn",
            "action": "transport_error",
        }

    monkeypatch.setattr(
        agent_workflow_adapter,
        "agent_workflow_generation_failure",
        sealed_accessor,
    )
    delegate = Delegate()
    generator = benchmark._TimeOnlyGenerator(delegate, timeout_seconds=5400)
    with pytest.raises(RuntimeError, match="PRIVATE_PROVIDER_EXCEPTION"):
        generator.generate(object())

    assert calls == [(delegate, 1)]
    failed: dict[str, object] = {"status": "failed"}
    benchmark._attach_time_only_generation_report(failed, generator)
    assert failed["generation_failure"] == {
        "profile": "webarchiver-site-ai-generation-failure-v1",
        "phase": "provider_turn",
        "action": "transport_error",
    }

    complete: dict[str, object] = {"status": "complete"}
    benchmark._attach_time_only_generation_report(complete, generator)
    assert "generation_failure" not in complete


def test_time_only_generation_failure_ignores_public_metrics_spoof() -> None:
    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> object:
            self.generation_metrics_history.append(
                {
                    **_time_only_metric(
                        invocation_index=1,
                        tool_calls=0,
                        exec_attempts=0,
                        total_tokens=0,
                        uncached_tokens=0,
                    ),
                    "generation_failure": {
                        "profile": "webarchiver-site-ai-generation-failure-v1",
                        "phase": "provider_turn",
                        "action": "transport_error",
                    },
                }
            )
            raise RuntimeError("provider failure")

    generator = benchmark._TimeOnlyGenerator(Delegate(), timeout_seconds=5400)
    with pytest.raises(RuntimeError, match="provider failure"):
        generator.generate(object())
    report: dict[str, object] = {"status": "failed"}
    benchmark._attach_time_only_generation_report(report, generator)
    assert "generation_failure" not in report
    assert "PRIVATE" not in json.dumps(report, sort_keys=True)


@pytest.mark.parametrize(
    ("dimension", "below_floor"),
    [
        ("wall_seconds", 119.999),
        ("tool_calls", 7),
        ("exec_attempts", 7),
        ("total_tokens", 39_999),
        ("uncached_tokens", 39_999),
    ],
)
def test_round_budget_revision_admission_stops_before_model_with_fenced_candidate(
    dimension: str,
    below_floor: int | float,
) -> None:
    from webarchiver.site_ai.workflow_runner import (
        ValidationRevisionAdmission,
        ValidationRevisionAdmissionRequest,
    )

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> None:
            self.calls += 1

    limits: dict[str, int | float] = dict(benchmark._REVISION_ADMISSION_FLOORS)
    limits[dimension] = below_floor
    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=float(limits["wall_seconds"]),
        tool_calls=int(limits["tool_calls"]),
        exec_attempts=int(limits["exec_attempts"]),
        total_tokens=int(limits["total_tokens"]),
        uncached_tokens=int(limits["uncached_tokens"]),
        clock=lambda: 0.0,
    )

    decision = budget.admit_validation_revision(
        ValidationRevisionAdmissionRequest(
            candidate_digest="a" * 64,
            validation_fingerprint="b" * 64,
        )
    )

    assert decision is ValidationRevisionAdmission.STOP_WITH_CURRENT_CANDIDATE
    assert delegate.calls == 0
    snapshot = budget.snapshot()
    assert snapshot["model_calls"] == 0
    assert snapshot["exhausted"] is False
    assert snapshot["stop_reason"] == "revision_admission_floor_unmet"
    assert snapshot["revision_admission"] == {
        "profile": "webarchiver-site-ai-revision-admission-v1",
        "floors": benchmark._REVISION_ADMISSION_FLOORS,
        "checks": 1,
        "rechecks": 0,
        "last": {
            "allowed": False,
            "blocked_dimensions": [dimension],
            "candidate_digest": "a" * 64,
            "validation_fingerprint": "b" * 64,
        },
        "history": [
            {
                "allowed": False,
                "blocked_dimensions": [dimension],
                "candidate_digest": "a" * 64,
                "validation_fingerprint": "b" * 64,
            }
        ],
        "continuation_viable": False,
        "stopped_before_model": True,
    }


def test_round_budget_revision_permit_is_consumed_without_duplicate_admission() -> None:
    from webarchiver.site_ai.workflow_runner import (
        ValidationRevisionAdmission,
        ValidationRevisionAdmissionRequest,
        _validation_feedback_fingerprint,
    )

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=2,
                    tool_limit=20 if self.calls == 1 else 18,
                    exec_limit=20,
                    total_tokens=10_000,
                    uncached_tokens=10_000 if self.calls == 1 else 5_000,
                )
            )
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=200,
        tool_calls=20,
        exec_attempts=20,
        total_tokens=100_000,
        uncached_tokens=60_000,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"

    validation_feedback = (
        '{"status":"failed","error_kinds":["ValidationFailure"],'
        '"message":"candidate validation failed","diagnostics":['
        '{"kind":"ValidationFailure","message":"candidate validation failed",'
        '"code":"ValidationFailure"}]}'
    )
    validation_fingerprint = _validation_feedback_fingerprint(validation_feedback)
    decision = budget.admit_validation_revision(
        ValidationRevisionAdmissionRequest(
            candidate_digest="a" * 64,
            validation_fingerprint=validation_fingerprint,
        )
    )
    assert decision is ValidationRevisionAdmission.PROCEED
    assert (
        budget.generate(
            SimpleNamespace(
                validation_feedback=validation_feedback,
                job=SimpleNamespace(
                    candidate_digest="a" * 64,
                    review_instruction=None,
                ),
            )
        )
        == "ready"
    )

    snapshot = budget.snapshot()
    assert delegate.calls == 2
    assert snapshot["model_calls"] == 2
    assert snapshot["revision_admission"]["checks"] == 1
    assert snapshot["revision_admission"]["rechecks"] == 1
    assert snapshot["revision_admission"]["last"] == {
        "allowed": True,
        "blocked_dimensions": [],
        "candidate_digest": "a" * 64,
        "validation_fingerprint": validation_fingerprint,
    }


def test_round_budget_revision_permit_rechecks_wall_before_model() -> None:
    from webarchiver.site_ai.workflow_runner import (
        ValidationRevisionAdmission,
        ValidationRevisionAdmissionRequest,
        _validation_feedback_fingerprint,
    )

    now = [0.0]

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=2,
                    tool_limit=20,
                    exec_limit=20,
                    total_tokens=10_000,
                    uncached_tokens=10_000,
                )
            )
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=200,
        tool_calls=20,
        exec_attempts=20,
        total_tokens=100_000,
        uncached_tokens=60_000,
        clock=lambda: now[0],
    )
    assert budget.generate(object()) == "ready"
    feedback = (
        '{"status":"failed","error_kinds":["ValidationFailure"],'
        '"message":"candidate validation failed","diagnostics":['
        '{"kind":"ValidationFailure","message":"candidate validation failed",'
        '"code":"ValidationFailure"}]}'
    )
    fingerprint = _validation_feedback_fingerprint(feedback)
    assert (
        budget.admit_validation_revision(
            ValidationRevisionAdmissionRequest(
                candidate_digest="a" * 64,
                validation_fingerprint=fingerprint,
            )
        )
        is ValidationRevisionAdmission.PROCEED
    )

    now[0] = 81.0
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(
            SimpleNamespace(
                validation_feedback=feedback,
                job=SimpleNamespace(
                    candidate_digest="a" * 64,
                    review_instruction=None,
                ),
            )
        )

    snapshot = budget.snapshot()
    assert delegate.calls == 1
    assert snapshot["model_calls"] == 1
    assert snapshot["exhausted"] is False
    assert snapshot["stop_reason"] == "revision_admission_floor_unmet"
    assert snapshot["revision_admission"]["rechecks"] == 1
    assert snapshot["revision_admission"]["last"]["allowed"] is False
    assert snapshot["revision_admission"]["last"]["blocked_dimensions"] == [
        "wall_seconds"
    ]


def test_round_budget_revision_permit_is_bound_to_feedback_fingerprint() -> None:
    from webarchiver.site_ai.workflow_runner import (
        ValidationRevisionAdmission,
        ValidationRevisionAdmissionRequest,
        _validation_feedback_fingerprint,
    )

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=2,
                    tool_limit=20,
                    exec_limit=20,
                    total_tokens=10_000,
                    uncached_tokens=10_000,
                )
            )
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=200,
        tool_calls=20,
        exec_attempts=20,
        total_tokens=100_000,
        uncached_tokens=60_000,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"
    admitted_feedback = (
        '{"status":"failed","error_kinds":["InvocationFailed"],'
        '"message":"candidate execution failed","diagnostics":['
        '{"kind":"InvocationFailed","message":"candidate execution failed",'
        '"stage":"trial"}]}'
    )
    assert (
        budget.admit_validation_revision(
            ValidationRevisionAdmissionRequest(
                candidate_digest="a" * 64,
                validation_fingerprint=_validation_feedback_fingerprint(
                    admitted_feedback
                ),
            )
        )
        is ValidationRevisionAdmission.PROCEED
    )

    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(
            SimpleNamespace(
                validation_feedback=(
                    '{"status":"failed","error_kinds":["InvocationFailed"],'
                    '"message":"candidate execution failed","diagnostics":['
                    '{"kind":"InvocationFailed",'
                    '"message":"candidate execution failed","stage":"run"}]}'
                ),
                job=SimpleNamespace(
                    candidate_digest="a" * 64,
                    review_instruction=None,
                ),
            )
        )

    assert delegate.calls == 1
    snapshot = budget.snapshot()
    assert snapshot["model_calls"] == 1
    assert snapshot["stop_reason"] == "revision_admission_permit_mismatch"
    assert snapshot["revision_admission"]["rechecks"] == 0


def test_round_budget_uses_broker_authority_and_keeps_exec_separate() -> None:
    metric = _round_metric(
        tool_calls=8,
        tool_limit=10,
        exec_attempts=1,
        exec_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    final_stream = metric["turns"][-1]["stream_budget"]
    final_stream["observed"]["completed_tool_calls"] = 0

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        exec_attempts=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    consumed = budget.snapshot()["consumed"]
    assert consumed["tool_calls"] == 8
    assert consumed["exec_attempts"] == 1


def test_round_budget_report_replaces_raw_generation_metrics_with_safe_receipt() -> (
    None
):
    metric = _round_metric(
        tool_calls=2,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    raw_run_id = "do-not-persist-run-or-token"
    raw_ledger_id = "deadbeef" * 4
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["run_id"] = raw_run_id
    usage["usage_binding"] = raw_run_id
    usage["ledger_id"] = raw_ledger_id
    metric["tool_name_counts"] = {
        "read_notes": 2,
        "do-not-persist-tool-name": 0,
    }
    metric.update(
        {
            "params": {"secret": "do-not-persist-params"},
            "result": "do-not-persist-result",
            "broker_token": "do-not-persist-broker-token",
            "socket_path": "/tmp/do-not-persist-broker.sock",
            "raw_session_id": "do-not-persist-session",
            "raw_call_id": "do-not-persist-call",
        }
    )

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"
    report: dict[str, object] = {
        "workflow": {
            "status": "awaiting_review",
            "generation_metrics": budget.generation_metrics_history,
        }
    }

    benchmark._attach_round_budget_report(report, budget)

    workflow = report["workflow"]
    assert isinstance(workflow, dict)
    assert "generation_metrics" not in workflow
    assert workflow["authoring_tool_usage"] == {
        "ledger_count": 1,
        "attempted": 2,
        "accepted": 2,
        "completed": 2,
        "failed": 0,
        "rejected": 0,
        "response_delivery_failures": 0,
        "in_flight": 0,
        "exhausted": False,
        "complete": True,
    }
    serialized = json.dumps(report, sort_keys=True)
    for forbidden in (
        raw_run_id,
        raw_ledger_id,
        "do-not-persist-tool-name",
        "do-not-persist-params",
        "do-not-persist-result",
        "do-not-persist-broker-token",
        "/tmp/do-not-persist-broker.sock",
        "do-not-persist-session",
        "do-not-persist-call",
    ):
        assert forbidden not in serialized
    assert not {
        "generation_metrics",
        "ledger_id",
        "usage_binding",
        "run_id",
        "tool_name_counts",
        "params",
        "result",
        "broker_token",
        "socket_path",
        "raw_session_id",
        "raw_call_id",
    }.intersection(_nested_mapping_keys(report))


def test_round_budget_report_exports_only_fixed_host_tool_audit_events() -> None:
    metric = _round_metric(
        tool_calls=3,
        failed_tool_calls=3,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    raw_ledger_id = str(usage["ledger_id"])
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": raw_ledger_id,
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [
            {
                "sequence": 1,
                "tool_name": "patch_draft_files",
                "operation": "generic",
                "failed": True,
                "reason_code": "invalid_tool_arguments",
            },
            {
                "sequence": 2,
                "tool_name": "patch_draft_files",
                "operation": "generic",
                "failed": True,
                "reason_code": "digest_mismatch",
            },
            {
                "sequence": 3,
                "tool_name": "patch_draft_files",
                "operation": "generic",
                "failed": True,
                "reason_code": "replacement_cardinality_mismatch",
            },
        ],
        "closure": {
            "profile": "webarchiver-authoring-closure-audit-v2",
            "lifetime_state": "sealed",
            "state": "open",
            "events": [],
        },
    }
    metric["params"] = {"old": "PRIVATE_OLD", "new": "PRIVATE_NEW"}
    metric["source"] = "PRIVATE_SOURCE"
    metric["absolute_path"] = "/private/candidate.py"

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"
    report: dict[str, object] = {
        "workflow": {"generation_metrics": budget.generation_metrics_history}
    }

    benchmark._attach_round_budget_report(report, budget)

    expected = {
        "profile": "webarchiver-authoring-tool-audit-report-v4",
        "complete": True,
        "ledger_count": 1,
        "events": [
            {
                "model_call": 1,
                "sequence": 1,
                "tool_name": "patch_draft_files",
                "operation": "generic",
                "failed": True,
                "reason_code": "invalid_tool_arguments",
            },
            {
                "model_call": 1,
                "sequence": 2,
                "tool_name": "patch_draft_files",
                "operation": "generic",
                "failed": True,
                "reason_code": "digest_mismatch",
            },
            {
                "model_call": 1,
                "sequence": 3,
                "tool_name": "patch_draft_files",
                "operation": "generic",
                "failed": True,
                "reason_code": "replacement_cardinality_mismatch",
            },
        ],
        "closures": [
            {
                "model_call": 1,
                "profile": "webarchiver-authoring-closure-audit-v2",
                "lifetime_state": "sealed",
                "state": "open",
                "events": [],
            }
        ],
    }
    assert report["round_budget"]["authoring_tool_audit"] == expected
    assert report["workflow"]["authoring_tool_audit"] == expected
    round_audit = report["round_budget"]["authoring_tool_audit"]
    workflow_audit = report["workflow"]["authoring_tool_audit"]
    assert round_audit is not workflow_audit
    assert round_audit["events"] is not workflow_audit["events"]
    assert round_audit["closures"] is not workflow_audit["closures"]
    round_audit["events"][0]["reason_code"] = "detached-round-mutation"
    workflow_audit["closures"][0]["events"].append(
        {"sequence": 999, "transition": "detached-workflow-mutation"}
    )
    assert workflow_audit["events"][0]["reason_code"] == "invalid_tool_arguments"
    assert round_audit["closures"][0]["events"] == []
    rendered = json.dumps(report, sort_keys=True)
    for forbidden in (
        raw_ledger_id,
        "PRIVATE_OLD",
        "PRIVATE_NEW",
        "PRIVATE_SOURCE",
        "/private/candidate.py",
    ):
        assert forbidden not in rendered


def _closure_tool_event(
    sequence: int,
    tool_name: str,
    reason_code: str = "ok",
) -> dict[str, object]:
    return {
        "sequence": sequence,
        "tool_name": tool_name,
        "operation": "live_url_request" if tool_name == "fetch_live_url" else "generic",
        "failed": reason_code != "ok",
        "reason_code": reason_code,
    }


def _closure_audit(
    state: str,
    events: list[dict[str, object]],
) -> dict[str, object]:
    return {
        "profile": "webarchiver-authoring-closure-audit-v2",
        "lifetime_state": "sealed",
        "state": state,
        "events": events,
    }


@pytest.mark.parametrize(
    ("reason_codes", "valid"),
    (
        (
            (
                "ok",
                "authoring_stage_terminal_required",
                "authoring_tool_budget_exhausted",
            ),
            True,
        ),
        (
            (
                "ok",
                "authoring_tool_budget_exhausted",
                "authoring_stage_terminal_required",
            ),
            False,
        ),
        (("ok", "tool_error", "authoring_tool_budget_exhausted"), False),
    ),
    ids=("exhaustion-suffix", "accepted-after-rejection", "wrong-reject-reason"),
)
def test_tool_audit_binds_rejections_and_forbids_recovery_after_exhaustion(
    reason_codes: tuple[str, ...],
    valid: bool,
) -> None:
    metric = _round_metric(
        tool_calls=2,
        failed_tool_calls=1,
        rejected_tool_calls=1,
        tool_limit=2,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    events = [
        _closure_tool_event(sequence, tool_name, reason_code)
        for sequence, (tool_name, reason_code) in enumerate(
            zip(
                ("validate_candidate", "patch_draft_files", "patch_draft_files"),
                reason_codes,
                strict=True,
            ),
            start=1,
        )
    ]
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": events,
        "closure": _closure_audit(
            "terminal_only",
            [
                {
                    "sequence": 1,
                    "transition": "first_validation_succeeded",
                    "candidate_digest": "a" * 64,
                }
            ],
        ),
    }

    consumed = benchmark._round_budget_metric_authoring_tool_audit(metric)

    assert (consumed is not None) is valid


def test_round_report_remains_complete_with_rejections_after_capacity() -> None:
    metric = _round_metric(
        tool_calls=2,
        failed_tool_calls=1,
        rejected_tool_calls=1,
        tool_limit=2,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [
            _closure_tool_event(1, "validate_candidate"),
            _closure_tool_event(
                2,
                "list_draft_files",
                "authoring_stage_terminal_required",
            ),
            _closure_tool_event(
                3,
                "list_draft_files",
                "authoring_tool_budget_exhausted",
            ),
        ],
        "closure": _closure_audit(
            "terminal_only",
            [
                {
                    "sequence": 1,
                    "transition": "first_validation_succeeded",
                    "candidate_digest": "a" * 64,
                }
            ],
        ),
    }

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=2,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"

    audit = budget.authoring_tool_audit_snapshot()

    assert audit is not None
    assert audit["complete"] is True
    assert len(audit["events"]) == 3
    assert usage["ledger_id"] not in json.dumps(audit, sort_keys=True)


def test_tool_audit_binds_usage_limit_to_stream_authority_and_bad_binding_fails_closed() -> (
    None
):
    metric = _round_metric(
        tool_calls=0,
        tool_limit=2,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [],
        "closure": _closure_audit("open", []),
    }

    usage["limit"] = 3
    assert benchmark._round_budget_metric_authoring_tool_audit(metric) is None

    usage["limit"] = 2
    metric["run_id"] = "bad binding"
    usage["usage_binding"] = "bad binding"
    metric["authoring_tool_audit"]["usage_binding"] = "bad binding"
    assert benchmark._round_budget_metric_authoring_tool_audit(metric) is None


def test_tool_audit_rejects_budget_exhaustion_before_limit_is_reached() -> None:
    metric = _round_metric(
        tool_calls=0,
        rejected_tool_calls=1,
        tool_limit=1,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [
            _closure_tool_event(
                1,
                "list_draft_files",
                "authoring_tool_budget_exhausted",
            )
        ],
        "closure": _closure_audit("open", []),
    }

    assert benchmark._round_budget_metric_authoring_tool_audit(metric) is None


def test_round_budget_drops_invalid_closure_schema_without_leaking_it() -> None:
    secret = "PRIVATE_CLOSURE_RESULT"
    metric = _round_metric(
        tool_calls=0,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [],
        "closure": {
            **_closure_audit("open", []),
            "result": secret,
        },
    }

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"
    report: dict[str, object] = {
        "workflow": {"generation_metrics": budget.generation_metrics_history}
    }

    benchmark._attach_round_budget_report(report, budget)

    audit = report["round_budget"]["authoring_tool_audit"]
    assert audit == {
        "profile": "webarchiver-authoring-tool-audit-report-v4",
        "complete": False,
        "ledger_count": 0,
        "events": [],
        "closures": [],
    }
    assert secret not in json.dumps(report, sort_keys=True)
    assert "generation_metrics" not in report["workflow"]


def test_round_budget_removes_stale_workflow_audit_when_current_round_has_none() -> (
    None
):
    secret = "STALE_PRIVATE_AUDIT"
    metric = _round_metric(
        tool_calls=0,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"
    report: dict[str, object] = {
        "workflow": {
            "generation_metrics": budget.generation_metrics_history,
            "authoring_tool_audit": {"raw": secret},
        }
    }

    benchmark._attach_round_budget_report(report, budget)

    assert "authoring_tool_audit" not in report["workflow"]
    assert secret not in json.dumps(report, sort_keys=True)


def test_round_budget_timeout_report_keeps_only_sealed_usage_aggregate() -> None:
    metric = _round_metric(
        tool_calls=3,
        tool_limit=10,
        exec_attempts=4,
        exec_limit=10,
        total_tokens=250,
        uncached_tokens=50,
        elapsed_seconds=12.5,
    )
    raw_run_id = "timeout-run-id-must-not-persist"
    raw_ledger_id = "cafebabe" * 4
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["run_id"] = raw_run_id
    usage["usage_binding"] = raw_run_id
    usage["ledger_id"] = raw_ledger_id
    metric["tool_name_counts"] = {
        "read_notes": 3,
        "timeout-tool-name-must-not-persist": 0,
    }
    metric["params"] = {"secret": "timeout-params-must-not-persist"}

    failure = RuntimeError("deadline timeout")

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> None:
            # The adapter seals and records broker usage before re-raising the
            # original generation failure.
            self.generation_metrics_history.append(metric)
            raise failure

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        exec_attempts=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )
    with pytest.raises(RuntimeError) as raised:
        budget.generate(object())
    assert raised.value is failure

    report: dict[str, object] = {
        "workflow": {
            "status": "failed",
            "generation_metrics": delegate.generation_metrics_history,
        }
    }
    benchmark._attach_round_budget_report(report, budget)

    round_budget = report["round_budget"]
    assert isinstance(round_budget, dict)
    assert round_budget["usage_complete"] is True
    assert round_budget["consumed"] == {
        "wall_seconds": 0.0,
        "model_elapsed_seconds": 12.5,
        "tool_calls": 3,
        "exec_attempts": 4,
        "total_tokens": 250,
        "uncached_tokens": 50,
    }
    expected_usage = {
        "ledger_count": 1,
        "attempted": 3,
        "accepted": 3,
        "completed": 3,
        "failed": 0,
        "rejected": 0,
        "response_delivery_failures": 0,
        "in_flight": 0,
        "exhausted": False,
        "complete": True,
    }
    assert round_budget["authoring_tool_usage"] == expected_usage
    workflow = report["workflow"]
    assert isinstance(workflow, dict)
    assert workflow == {
        "status": "failed",
        "authoring_tool_usage": expected_usage,
    }
    serialized = json.dumps(report, sort_keys=True)
    for forbidden in (
        raw_run_id,
        raw_ledger_id,
        "timeout-tool-name-must-not-persist",
        "timeout-params-must-not-persist",
    ):
        assert forbidden not in serialized


def test_round_budget_fails_closed_when_provider_exceeds_broker() -> None:
    metric = _round_metric(
        tool_calls=4,
        tool_limit=10,
        exec_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    metric["turns"][-1]["stream_budget"]["observed"]["completed_tool_calls"] = 5
    metric["tool_name_counts"] = {"read_notes": 5}

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    assert budget.snapshot()["usage_complete"] is False


@pytest.mark.parametrize(
    "shape",
    [
        "extra_key",
        "unsealed",
        "boolean_counter",
        "inconsistent_attempted",
        "forged_exhausted",
    ],
)
def test_round_budget_rejects_malicious_broker_ledger_metrics(shape: str) -> None:
    metric = _round_metric(
        tool_calls=2,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    if shape == "extra_key":
        usage["broker_token"] = "must-never-be-reported"
    elif shape == "unsealed":
        usage["state"] = "active"
    elif shape == "boolean_counter":
        usage["failed_tool_calls"] = False
    elif shape == "inconsistent_attempted":
        usage["attempted_tool_calls"] = 3
    else:
        usage["exhausted"] = True

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is False
    assert snapshot["consumed"]["tool_calls"] == 0
    assert snapshot["authoring_tool_usage"] == {
        "ledger_count": 0,
        "attempted": 0,
        "accepted": 0,
        "completed": 0,
        "failed": 0,
        "rejected": 0,
        "response_delivery_failures": 0,
        "in_flight": 0,
        "exhausted": False,
        "complete": False,
    }
    assert "must-never-be-reported" not in json.dumps(snapshot)


def test_round_budget_counts_exception_metrics_and_restores_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class MeteredFailure(RuntimeError):
        def __init__(self) -> None:
            self.metrics = _round_metric(
                tool_calls=4,
                tool_limit=4,
                failed_tool_calls=3,
                rejected_tool_calls=1,
                response_delivery_failures=1,
                exec_limit=4,
                total_tokens=200,
                uncached_tokens=40,
            )
            super().__init__("provider failed")

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise MeteredFailure

    tool_env = benchmark._RoundBudgetGenerator._ENV["tool_calls"]
    monkeypatch.setenv(tool_env, "original")
    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=4,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(MeteredFailure):
        budget.generate(object())
    assert os.environ[tool_env] == "original"
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())

    assert delegate.calls == 1
    snapshot = budget.snapshot()
    assert snapshot["consumed"]["total_tokens"] == 200
    assert snapshot["authoring_tool_usage"] == {
        "ledger_count": 1,
        "attempted": 5,
        "accepted": 4,
        "completed": 4,
        "failed": 3,
        "rejected": 1,
        "response_delivery_failures": 1,
        "in_flight": 0,
        "exhausted": True,
        "complete": True,
    }


def test_round_budget_preserves_sealed_receipt_when_exception_provider_metrics_are_empty() -> (
    None
):
    authority = _round_metric(
        tool_calls=3,
        tool_limit=10,
        failed_tool_calls=1,
        total_tokens=100,
        uncached_tokens=20,
    )

    class MeteredFailure(RuntimeError):
        metrics = {
            "run_id": authority["run_id"],
            "authoring_tool_usage": authority["authoring_tool_usage"],
        }

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise MeteredFailure("provider failed after broker sealed")

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(MeteredFailure, match="provider failed after broker sealed"):
        budget.generate(object())
    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is False
    assert snapshot["exhausted"] is True
    assert snapshot["consumed"]["tool_calls"] == 3
    assert snapshot["authoring_tool_usage"] == {
        "ledger_count": 1,
        "attempted": 3,
        "accepted": 3,
        "completed": 3,
        "failed": 1,
        "rejected": 0,
        "response_delivery_failures": 0,
        "in_flight": 0,
        "exhausted": False,
        "complete": True,
    }
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    assert delegate.calls == 1


def test_round_budget_projects_sealed_audit_recorded_before_delegate_error() -> None:
    metric = _round_metric(
        tool_calls=0,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [],
        "closure": _closure_audit("open", []),
    }

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> None:
            self.generation_metrics_history.append(metric)
            raise RuntimeError("delegate failed after sealing audit")

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(RuntimeError, match="after sealing audit"):
        budget.generate(object())

    audit = budget.authoring_tool_audit_snapshot()
    assert audit is not None
    assert audit["complete"] is True
    assert audit["ledger_count"] == 1


def test_round_budget_projects_sealed_audit_from_history_empty_exception_metrics() -> (
    None
):
    metric = _round_metric(
        tool_calls=0,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    raw_ledger_id = str(usage["ledger_id"])
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": raw_ledger_id,
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [],
        "closure": _closure_audit("open", []),
    }

    class MeteredFailure(RuntimeError):
        metrics = metric

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> None:
            raise MeteredFailure("provider failed after sealing audit")

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(MeteredFailure, match="after sealing audit"):
        budget.generate(object())

    secret = "PRIVATE_EXCEPTION_AUDIT_PAYLOAD"
    metric["authoring_tool_audit"]["provider_raw"] = secret
    audit = budget.authoring_tool_audit_snapshot()
    assert audit == {
        "profile": "webarchiver-authoring-tool-audit-report-v4",
        "complete": True,
        "ledger_count": 1,
        "events": [],
        "closures": [
            {
                "model_call": 1,
                **_closure_audit("open", []),
            }
        ],
    }
    rendered = json.dumps(audit, sort_keys=True)
    assert raw_ledger_id not in rendered
    assert secret not in rendered


def test_round_budget_orders_exception_sidecar_before_later_history_metric() -> None:
    first = _round_metric(
        tool_calls=2,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    second = _round_metric(
        tool_calls=1,
        tool_limit=8,
        total_tokens=200,
        uncached_tokens=30,
    )
    for metric, event_count in ((first, 2), (second, 1)):
        usage = metric["authoring_tool_usage"]
        assert isinstance(usage, dict)
        metric["authoring_tool_audit"] = {
            "profile": "webarchiver-authoring-tool-audit-v4",
            "ledger_id": usage["ledger_id"],
            "usage_binding": usage["usage_binding"],
            "state": "sealed",
            "events": [
                _closure_tool_event(sequence, "read_notes")
                for sequence in range(1, event_count + 1)
            ],
            "closure": _closure_audit("open", []),
        }

    class FirstCallFailure(RuntimeError):
        metrics = first

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            if self.calls == 1:
                raise FirstCallFailure("first call failed after sealing metrics")
            self.generation_metrics_history.append(second)
            return "second-call-ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(FirstCallFailure, match="after sealing metrics"):
        budget.generate(object())
    assert budget.generate(object()) == "second-call-ready"

    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is True
    assert snapshot["model_calls"] == 2
    assert snapshot["consumed"]["tool_calls"] == 3
    assert snapshot["consumed"]["total_tokens"] == 300
    assert snapshot["consumed"]["uncached_tokens"] == 50
    assert snapshot["remaining"]["tool_calls"] == 7
    assert snapshot["stop_reason"] is None
    assert snapshot["authoring_tool_usage"]["ledger_count"] == 2
    assert snapshot["authoring_tool_usage"]["accepted"] == 3
    assert snapshot["authoring_tool_usage"]["complete"] is True
    history = budget.generation_metrics_history
    assert [row["authoring_tool_usage"]["limit"] for row in history] == [10, 8]
    assert [row["authoring_tool_usage"]["accepted_tool_calls"] for row in history] == [
        2,
        1,
    ]
    audit = budget.authoring_tool_audit_snapshot()
    assert audit is not None
    assert audit["complete"] is True
    assert [row["model_call"] for row in audit["closures"]] == [1, 2]


def test_round_budget_seals_history_evidence_at_model_call_boundary() -> None:
    original = _round_metric(
        tool_calls=5,
        tool_limit=10,
        total_tokens=500,
        uncached_tokens=50,
    )

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(original)
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )
    assert budget.generate(object()) == "ready"
    sealed = copy.deepcopy(budget.snapshot())

    delegate.generation_metrics_history[0] = _round_metric(
        tool_calls=0,
        tool_limit=10,
        total_tokens=0,
        uncached_tokens=0,
    )
    original["elapsed_seconds"] = 0
    exposed = budget.generation_metrics_history
    exposed[0]["authoring_tool_usage"]["accepted_tool_calls"] = 0

    assert budget.snapshot() == sealed
    assert budget.snapshot()["usage_complete"] is True
    assert budget.snapshot()["consumed"]["tool_calls"] == 5
    assert budget.snapshot()["consumed"]["total_tokens"] == 500


def test_round_budget_malformed_exception_audit_fails_closed_without_leakage() -> None:
    secret = "PRIVATE_MALFORMED_EXCEPTION_AUDIT"
    metric = _round_metric(
        tool_calls=0,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": usage["ledger_id"],
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [],
        "closure": _closure_audit("open", []),
        "provider_raw": secret,
    }

    class MeteredFailure(RuntimeError):
        metrics = metric

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> None:
            raise MeteredFailure("provider failed with malformed audit")

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(MeteredFailure, match="malformed audit"):
        budget.generate(object())

    report: dict[str, object] = {
        "workflow": {"generation_metrics": [metric]},
    }
    benchmark._attach_round_budget_report(report, budget)
    audit = report["round_budget"]["authoring_tool_audit"]
    assert audit == {
        "profile": "webarchiver-authoring-tool-audit-report-v4",
        "complete": False,
        "ledger_count": 0,
        "events": [],
        "closures": [],
    }
    assert secret not in json.dumps(report, sort_keys=True)
    assert "generation_metrics" not in report["workflow"]


def test_round_budget_duplicate_exception_audit_ledger_fails_closed_once() -> None:
    metric = _round_metric(
        tool_calls=0,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    usage = metric["authoring_tool_usage"]
    assert isinstance(usage, dict)
    raw_ledger_id = str(usage["ledger_id"])
    metric["authoring_tool_audit"] = {
        "profile": "webarchiver-authoring-tool-audit-v4",
        "ledger_id": raw_ledger_id,
        "usage_binding": usage["usage_binding"],
        "state": "sealed",
        "events": [],
        "closure": _closure_audit("open", []),
    }

    class MeteredFailure(RuntimeError):
        metrics = metric

    inner = MeteredFailure("inner provider failure")
    outer = MeteredFailure("outer provider failure")
    outer.__cause__ = inner

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> None:
            raise outer

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(MeteredFailure, match="outer provider failure"):
        budget.generate(object())

    audit = budget.authoring_tool_audit_snapshot()
    assert audit is not None
    assert audit["complete"] is False
    assert audit["ledger_count"] == 1
    assert len(audit["closures"]) == 1
    assert raw_ledger_id not in json.dumps(audit, sort_keys=True)


def test_round_budget_preserves_sealed_receipt_when_stream_metrics_are_malformed() -> (
    None
):
    metric = _round_metric(
        tool_calls=3,
        tool_limit=10,
        failed_tool_calls=1,
        total_tokens=100,
        uncached_tokens=20,
    )
    metric["turns"][-1]["stream_budget"]["observed"] = {
        "completed_tool_calls": "forged"
    }

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    budget = benchmark._RoundBudgetGenerator(
        Delegate(),
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is False
    assert snapshot["consumed"]["tool_calls"] == 3
    assert snapshot["authoring_tool_usage"] == {
        "ledger_count": 1,
        "attempted": 3,
        "accepted": 3,
        "completed": 3,
        "failed": 1,
        "rejected": 0,
        "response_delivery_failures": 0,
        "in_flight": 0,
        "exhausted": False,
        "complete": True,
    }
    metric["broker_token"] = "malformed-stream-secret-token"
    metric["socket_path"] = "/tmp/malformed-stream-secret.sock"
    metric["params"] = {"secret": "malformed-stream-secret-params"}
    report: dict[str, object] = {
        "workflow": {"generation_metrics": [metric]},
    }
    benchmark._attach_round_budget_report(report, budget)
    serialized = json.dumps(report, sort_keys=True)
    assert "malformed-stream-secret" not in serialized
    assert "generation_metrics" not in serialized
    assert report["workflow"]["authoring_tool_usage"]["complete"] is True


def test_round_budget_duplicate_sealed_receipt_is_incomplete_and_not_double_counted() -> (
    None
):
    metric = _round_metric(
        tool_calls=2,
        tool_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is False
    assert snapshot["model_calls"] == 2
    assert snapshot["authoring_tool_usage"] == {
        "ledger_count": 1,
        "attempted": 2,
        "accepted": 2,
        "completed": 2,
        "failed": 0,
        "rejected": 0,
        "response_delivery_failures": 0,
        "in_flight": 0,
        "exhausted": False,
        "complete": False,
    }


def test_round_budget_reconciles_stale_stream_tokens_from_session_usage() -> None:
    authority = _round_metric(
        tool_calls=5,
        total_tokens=79_956,
        uncached_tokens=28_500,
    )
    stream_budget = authority["turns"][-1]["stream_budget"]
    metric = {
        "elapsed_seconds": 572.0,
        "run_id": authority["run_id"],
        "authoring_tool_usage": authority["authoring_tool_usage"],
        "tool_name_counts": authority["tool_name_counts"],
        "stream_budget": stream_budget,
        "usage": {
            "input_tokens": 112_674,
            "cached_input_tokens": 76_800,
            "output_tokens": 966,
            "reasoning_output_tokens": 551,
            "uncached_input_tokens": 35_874,
            "total_tokens": 113_640,
        },
        "attempts": [
            {
                "_usage_session_group": 1,
                "usage_scope": "session_cumulative",
                "usage": {
                    "input_tokens": 112_674,
                    "cached_input_tokens": 76_800,
                    "output_tokens": 966,
                    "reasoning_output_tokens": 551,
                    "total_tokens": 113_640,
                },
                "stream_budget": stream_budget,
            }
        ],
    }

    assert benchmark._round_budget_metric_counters(metric) == {
        "tool_calls": 5,
        "exec_attempts": 0,
        "total_tokens": 113_640,
        "uncached_tokens": 36_840,
    }


def test_round_budget_attempt_recovery_is_bounded_and_fails_closed() -> None:
    metric = _round_metric(
        tool_calls=5,
        total_tokens=100,
        uncached_tokens=40,
    )
    attempts = [{} for _ in range(benchmark._ROUND_METRIC_ATTEMPT_LIMIT)]
    metric["attempts"] = attempts

    assert benchmark._round_budget_metric_counters(metric) == {
        "tool_calls": 5,
        "exec_attempts": 0,
        "total_tokens": 100,
        "uncached_tokens": 40,
    }

    attempts.append({})
    assert benchmark._round_budget_metric_counters(metric) is None


def test_evaluation_failure_classification_lifts_only_clean_inconclusive() -> None:
    class ProviderStall(RuntimeError):
        def __init__(self, *, audit_passed: bool) -> None:
            self.metrics = {
                "inconclusive": True,
                "quality_failure": False,
                "provider_stall": True,
                "model_visible_leakage_audit": {"passed": audit_passed},
            }
            super().__init__("provider stalled")

    outer = RuntimeError("workflow failed")
    outer.__cause__ = ProviderStall(audit_passed=True)
    assert benchmark._evaluation_failure_classification(outer) == {
        "evaluation_classification": "inconclusive",
        "inconclusive": True,
        "quality_failure": False,
        "provider_stall": True,
    }

    leaked = RuntimeError("workflow failed")
    leaked.__cause__ = ProviderStall(audit_passed=False)
    assert benchmark._evaluation_failure_classification(leaked) is None

    quality_failed = RuntimeError("workflow failed")
    quality_failed.__cause__ = ProviderStall(audit_passed=True)
    quality_failed.__cause__.metrics["quality_failure"] = True
    assert benchmark._evaluation_failure_classification(quality_failed) is None


def test_provider_failure_report_diagnostics_omit_raw_metrics_and_identifiers() -> None:
    ledger_id = "deadc0de" * 4
    binding = f"run-{ledger_id}"
    secret = "PRIVATE_PROVIDER_DIAGNOSTIC_SENTINEL"

    class SecretProviderFailure(RuntimeError):
        metrics = {
            "ledger_id": ledger_id,
            "usage_binding": binding,
            "provider_raw": secret,
        }

    provider = SecretProviderFailure(
        f"ledger_id={ledger_id} usage_binding={binding} raw={secret}"
    )
    outer = RuntimeError(f"wrapped {secret}")
    outer.__cause__ = provider

    assert benchmark._failure_type_names(outer) == ["ProviderFailure"]
    assert benchmark._failure_report_message(outer) == "provider generation failed"
    diagnostics = benchmark._failure_diagnostics(outer)
    assert diagnostics == [
        {"type": "ProviderFailure", "message": ""},
        {"type": "ProviderFailure", "message": ""},
    ]
    rendered = json.dumps(diagnostics, sort_keys=True)
    assert ledger_id not in rendered
    assert binding not in rendered
    assert secret not in rendered


def test_round_budget_malformed_exception_metrics_preserve_original_failure() -> None:
    class MeteredFailure(RuntimeError):
        metrics = {"tool_call_count": "not-an-integer"}

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise MeteredFailure("provider failed")

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(MeteredFailure, match="provider failed"):
        budget.generate(object())
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())

    snapshot = budget.snapshot()
    assert delegate.calls == 1
    assert snapshot["usage_complete"] is False
    assert snapshot["stop_reason"] == "model_call_metrics_unavailable"
    assert snapshot["authoring_tool_usage"]["ledger_count"] == 0
    assert snapshot["authoring_tool_usage"]["complete"] is False


@pytest.mark.parametrize("shape", ["partial", "stale"])
def test_round_budget_rejects_partial_or_stale_stream_snapshots(shape: str) -> None:
    metric = _round_metric(
        tool_calls=3,
        tool_limit=10,
        exec_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    turns = metric["turns"]
    assert isinstance(turns, list)
    if shape == "partial":
        final_turn = turns[-1]
        assert isinstance(final_turn, dict)
        stream_budget = final_turn["stream_budget"]
        assert isinstance(stream_budget, dict)
        stream_budget["observed"] = {"completed_tool_calls": 3}
    else:
        turns.append({"status": "failed"})

    class Delegate:
        def __init__(self) -> None:
            self.calls = 0
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.calls += 1
            self.generation_metrics_history.append(metric)
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is False
    assert snapshot["exhausted"] is True
    assert snapshot["stop_reason"] == "model_call_metrics_unavailable"
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    assert delegate.calls == 1


def test_round_budget_hostile_exception_diagnostics_preserve_original_failure() -> None:
    class HostileFailure(RuntimeError):
        def __getattribute__(self, name: str) -> object:
            if name in {"metrics", "exceptions"}:
                raise KeyboardInterrupt("forged provider diagnostics")
            return super().__getattribute__(name)

    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise HostileFailure("provider failed")

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(HostileFailure, match="provider failed"):
        budget.generate(object())
    snapshot = budget.snapshot()
    assert snapshot["usage_complete"] is False
    assert snapshot["stop_reason"] == "model_call_metrics_unavailable"


def test_round_budget_hostile_history_fails_closed_without_calling_model() -> None:
    class Delegate:
        calls = 0

        @property
        def generation_metrics_history(self) -> list[dict[str, object]]:
            raise KeyboardInterrupt("forged metrics history")

        def generate(self, _request: object) -> None:
            self.calls += 1

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())
    assert delegate.calls == 0
    assert budget.snapshot()["stop_reason"] == "model_call_metrics_unavailable"


@pytest.mark.parametrize("shape", ["top_level", "attempts"])
def test_round_budget_accepts_real_codex_turn_snapshot_shapes(shape: str) -> None:
    authority = _round_metric(
        tool_calls=3,
        tool_limit=10,
        exec_limit=10,
        total_tokens=100,
        uncached_tokens=20,
    )
    stream_budget = authority["turns"][-1]["stream_budget"]
    metric: dict[str, object] = {
        "elapsed_seconds": 1.0,
        "run_id": authority["run_id"],
        "authoring_tool_usage": authority["authoring_tool_usage"],
        "tool_name_counts": authority["tool_name_counts"],
    }
    if shape == "top_level":
        metric["stream_budget"] = stream_budget
    else:
        metric["attempts"] = [{"stream_budget": stream_budget}]

    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = []

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(metric)
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    assert budget.snapshot()["usage_complete"] is True
    assert budget.snapshot()["consumed"]["tool_calls"] == 3
    assert budget.snapshot()["consumed"]["total_tokens"] == 100
    assert budget.snapshot()["consumed"]["uncached_tokens"] == 20


def test_round_budget_ignores_preexisting_history_before_round_offset() -> None:
    class Delegate:
        def __init__(self) -> None:
            self.generation_metrics_history: list[dict[str, object]] = [
                {"legacy": "not a stream snapshot"}
            ]

        def generate(self, _request: object) -> str:
            self.generation_metrics_history.append(
                _round_metric(
                    tool_calls=2,
                    tool_limit=10,
                    exec_limit=10,
                    total_tokens=10,
                    uncached_tokens=5,
                )
            )
            return "ready"

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=100,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    assert budget.generate(object()) == "ready"
    assert budget.snapshot()["usage_complete"] is True
    assert budget.snapshot()["consumed"]["tool_calls"] == 2


def test_round_budget_fails_closed_when_model_call_metrics_are_unavailable() -> None:
    class Delegate:
        generation_metrics_history: list[dict[str, object]] = []
        calls = 0

        def generate(self, _request: object) -> None:
            self.calls += 1
            raise RuntimeError("unmetered failure")

    delegate = Delegate()
    budget = benchmark._RoundBudgetGenerator(
        delegate,
        wall_seconds=100,
        tool_calls=10,
        total_tokens=1_000,
        uncached_tokens=100,
        clock=lambda: 0.0,
    )

    with pytest.raises(RuntimeError, match="unmetered"):
        budget.generate(object())
    with pytest.raises(benchmark._RoundModelBudgetExceeded):
        budget.generate(object())

    snapshot = budget.snapshot()
    assert delegate.calls == 1
    assert snapshot["usage_complete"] is False
    assert snapshot["stop_reason"] == "model_call_metrics_unavailable"
