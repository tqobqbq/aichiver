from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "site_ai_authoring_candidate_tool.py"


def test_sdk_reference_uses_current_host_signatures_and_function_contracts() -> None:
    from aichiver.authoring.sdk_reference import sdk_reference

    store = sdk_reference("archive.store")
    assert set(store["interfaces"]) == {"archive.store"}
    assert "response:" in store["interfaces"]["archive.store"]
    assert "if_changed:" in store["interfaces"]["archive.store"]
    assert "archive.store(http.get(url)" in store["details"]["archive.store"]
    archive = sdk_reference("archive")["interfaces"]
    assert archive["archive.store"] == store["interfaces"]["archive.store"]
    assert "archive.read" in archive
    assert "archive.capture" not in archive
    assert "timeout_seconds:" in sdk_reference("http.get")["interfaces"]["http.get"]
    with pytest.raises(ValueError, match="Unknown API topic"):
        sdk_reference("archive.capture")
    assert "capacity_in_cost_units" in sdk_reference("http.set_rate_limit")["details"]["http.set_rate_limit"]
    assert "SqlResult" in sdk_reference("db.execute")["interfaces"]["db.execute"]
    assert "rows:" in sdk_reference("types.SqlResult")["interfaces"]["types.SqlResult"]
    assert "frontend.read" in sdk_reference("frontend")["interfaces"]
    assert "periodic.list" in sdk_reference("periodic")["interfaces"]


@pytest.mark.parametrize("topic", ["types", "types.FetchedResponse", "db.execute", "archive.store"])
def test_sdk_help_reflects_records_once_per_topic(monkeypatch, topic) -> None:
    from unittest.mock import Mock

    from aichiver.authoring import sdk_reference as reference

    expected = reference.sdk_reference(topic)
    reflect = Mock(wraps=reference._record_types)
    monkeypatch.setattr(reference, "_record_types", reflect)
    assert reference.sdk_reference(topic) == expected
    reflect.assert_called_once_with()


def test_sdk_help_describes_host_owned_return_records_without_importing_them() -> None:
    from aichiver.authoring.sdk_reference import sdk_reference

    register = sdk_reference("periodic.register")["interfaces"]["periodic.register"]
    assert "PeriodicPlanView" in register
    record = sdk_reference("types.PeriodicPlanView")
    fields = record["interfaces"]["types.PeriodicPlanView"]
    assert "plan_id:" in fields and "next_run_at:" in fields and "schedule_version:" in fields
    assert "without importing host code" in record["semantics"]
    # Other public result records follow the same mechanism, rather than a
    # special case for the record encountered in the experiment.
    assert "types.LearningPrediction" in sdk_reference("types.LearningPrediction")["interfaces"]
    with pytest.raises(ValueError, match="available:.*PeriodicPlanView"):
        sdk_reference("types.MissingRecord")


def test_function_help_is_focused_and_includes_direct_input_and_output_records() -> None:
    from aichiver.authoring.sdk_reference import sdk_reference

    get = sdk_reference("http.get")
    assert "types.FetchedResponse.decoded_body" in get["types"]
    assert "RateLimitDeferred" in get["details"]["http.get"]
    assert "sameSite" not in json.dumps(get)
    assert "sameSite" in sdk_reference("http.set_cookies")["details"]["http.set_cookies"]
    assert "capacity_in_cost_units" not in json.dumps(get)
    assert "types.ArchiveStoreResult" in sdk_reference("archive.store")["types"]
    assert "types.FetchedResponse" in sdk_reference("archive.store")["types"]
    assert "types.PeriodicPlanView" in sdk_reference("periodic.register")["types"]
    assert "types.SqlResult" in sdk_reference("db.execute")["types"]
    assert sdk_reference("site.process_url")["interfaces"]["site.process_url"].startswith("async ")
    # Shared contracts stay intact until their rules have moved to function help.
    assert "failed Capture can have no body" in sdk_reference("archive.read")["semantics"]
    assert "not routed yet" in sdk_reference("urls.submit_discovered")["semantics"]
    assert "PeriodicResult.deferred" in sdk_reference("periodic.register")["semantics"]


def test_auth_help_exposes_storage_types_and_local_login_callbacks() -> None:
    from aichiver.authoring.sdk_reference import sdk_reference

    assert "auth" in sdk_reference()["topics"]
    methods = sdk_reference("auth")["interfaces"]
    assert set(methods) == {
        "auth.list_accounts", "auth.get_credentials", "auth.set_credentials",
        "auth.get_cookies", "auth.set_cookies", "auth.delete_account", "auth.ensure_login",
    }
    assert "username:" in methods["auth.set_credentials"]
    assert "check_login:" in methods["auth.ensure_login"]
    assert "password:" in sdk_reference("types.Credentials")["interfaces"]["types.Credentials"]
    assert "has_password:" in sdk_reference("types.AccountInfo")["interfaces"]["types.AccountInfo"]
    for method in ("http.get_cookies", "http.set_cookies"):
        assert "proxy_route:" in sdk_reference(method)["interfaces"][method]
    login = sdk_reference("auth.ensure_login")
    assert "async def ensure_account" in login["details"]["auth.ensure_login"]
    assert "types.Credentials" in login["types"]
    assert "async def ensure_account" not in json.dumps(sdk_reference("auth.get_credentials"))
    assert "registrable domains" in sdk_reference("submission")["semantics"]


def _run(candidate: Path, *args: str, package_id: int | None = 1) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["AICHIVER_CANDIDATE_ROOT"] = str(candidate)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment.pop("AICHIVER_TARGET_PACKAGE_ID", None)
    if package_id is not None:
        environment["AICHIVER_TARGET_PACKAGE_ID"] = str(package_id)
    environment.pop("PYTHONPATH", None)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=REPO_ROOT,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
        timeout=20,
    )


def test_candidate_tool_checks_entry_files_without_executing_package_code(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "router.py").write_text(
        "raise RuntimeError('package source must not run in the checker')\n"
        "def select(url, function_name, kwargs):\n    return None\n",
        encoding="utf-8",
    )
    (candidate / "lifecycle.py").write_text(
        "def prepare():\n    return None\n\n"
        "def trial():\n    return None\n",
        encoding="utf-8",
    )

    completed = _run(candidate, package_id=0)
    payload = json.loads(completed.stdout)

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert payload["status"] == "ok"
    assert payload["phase"] == "structure"
    assert payload["validation_scope"] == "structure"
    assert payload["not_covered"] == []
    assert payload["frontend"] is None and payload["site_notes"] is False
    assert not list(candidate.rglob("__pycache__"))
    missing_notes = _run(candidate)
    assert missing_notes.returncode == 1
    assert "SITE_NOTES.md" in json.loads(missing_notes.stdout)["error"]["message"]
    (candidate / "SITE_NOTES.md").write_text("# Notes\n", encoding="utf-8")
    assert json.loads(_run(candidate).stdout)["site_notes"] is True


def test_static_check_reports_direct_sdk_argument_errors_before_import(tmp_path):
    (tmp_path / "router.py").write_text("raise RuntimeError('must not run')\n")
    (tmp_path / "lifecycle.py").write_text("")
    (tmp_path / "periodic.py").write_text(
        "from site_package_sdk.results import PeriodicResult as Result\n"
        "def refresh():\n    return Result.deferred('quota', 60)\n"
    )
    result = _run(tmp_path, "--check", package_id=0)
    assert result.returncode == 1 and not result.stderr
    error = json.loads(result.stdout)["error"]
    assert error["type"] == "PackageContractError"
    assert "periodic.py:3" in error["message"] and "too many positional arguments" in error["message"]
    assert "Result.deferred(" in error["message"] and "*, retry_after_seconds:" in error["message"]


@pytest.mark.parametrize("source", [
    "import site_package_sdk as sdk\nsdk.db.execute(sql='select 1')",
    "from site_package_sdk.aio import http as web\nweb.get('https://example.test', 30)",
    "from site_package_sdk.http import get as fetch\nfetch()",
    "from site_package_sdk import UrlCandidate\nUrlCandidate('https://example.test', topic_score=1)",
])
def test_sdk_check_binds_real_sdk_and_rpc_signatures(tmp_path, source):
    from aichiver.packages.contracts import PackageContractError
    from aichiver.packages.sdk_checks import check_sdk_calls

    (tmp_path / "api.py").write_text(source)
    with pytest.raises(PackageContractError, match="api.py:2"):
        check_sdk_calls(tmp_path)


def test_sdk_check_skips_unpacking_shadowed_names_and_runtime_values(tmp_path):
    from aichiver.packages.sdk_checks import check_sdk_calls

    (tmp_path / "api.py").write_text("""
from site_package_sdk import ProcessUrlResult, PeriodicResult, aio, db, http
from . import other
def check(http, delay, *args, **kwargs):
    http.get('example', timeout=1)
    other.PeriodicResult.deferred(20)
    db.execute(*args)
    aio.http.get(**kwargs)
    aio.db.execute('select 1')
    ProcessUrlResult.deferred('quota', retry_after_seconds=delay)
PeriodicResult = other.Result
PeriodicResult.deferred(20)
""")
    check_sdk_calls(tmp_path)


@pytest.mark.parametrize(
    ("filename", "source"),
    [
        ("router.py", "def select(:\n"),
        ("parsers/content.py", "return None\n"),
    ],
)
def test_candidate_tool_defers_python_syntax_checks_to_runtime(
    tmp_path: Path, filename: str, source: str,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "router.py").write_text(
        "def select(url, function_name, kwargs):\n    return None\n",
        encoding="utf-8",
    )
    (candidate / "lifecycle.py").write_text(
        "def prepare():\n    return None\n\n"
        "def trial():\n    return None\n",
        encoding="utf-8",
    )
    broken = candidate / filename
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text(source, encoding="utf-8")

    completed = _run(candidate, package_id=0)
    payload = json.loads(completed.stdout)

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert payload["status"] == "ok"
    assert payload["validation_scope"] == "structure"
    assert not list(candidate.rglob("__pycache__"))


def test_candidate_tool_returns_bounded_json_error_without_traceback(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()

    completed = _run(candidate)
    payload = json.loads(completed.stdout)

    assert completed.returncode == 1
    assert completed.stderr == ""
    assert payload["status"] == "error"
    assert payload["error"]["type"] == "PackageContractError"
    assert "router.py" in payload["error"]["message"]
    assert "Traceback" not in completed.stdout


def test_api_can_query_multiple_topics_without_a_candidate_or_target(tmp_path: Path) -> None:
    result = _run(tmp_path / "absent", "--api", "site", "lifecycle", "db", package_id=None)
    assert result.returncode == 0, result.stderr
    assert [item["topic"] for item in json.loads(result.stdout)["references"]] == ["site", "lifecycle", "db"]
    assert _run(tmp_path / "absent", "--api", package_id=None).returncode == 0
    unknown = _run(tmp_path / "absent", "--api", "unknown", package_id=None)
    assert unknown.returncode == 1
    payload = json.loads(unknown.stdout)
    assert payload["validation_scope"] == "api"
    assert payload["not_covered"] == []


def test_api_collapses_shared_records_and_expands_only_requested_details(tmp_path: Path):
    def query(*topics):
        response = _run(tmp_path, "--api", *topics, package_id=None)
        assert response.returncode == 0, response.stdout
        return json.loads(response.stdout)

    brief = query("http", "archive", "http")
    full = query("http", "archive", "--detail")
    focused = query("http.get")
    assert brief["interfaces"] == full["interfaces"]
    assert brief["references"] == full["references"]
    assert len(brief["references"]) == 2
    assert brief["http_defaults"] == full["http_defaults"] == focused["http_defaults"]
    assert full["http_defaults"]["headers"]["User-Agent"].startswith("Aichiver/")
    assert json.dumps(full["details"]).count("from aisolver import Solver") == 1
    assert "types.FetchedResponse" in brief["interfaces"]
    assert "http.get" not in brief.get("details", {})
    assert focused["details"]["http.get"] == full["details"]["http.get"]
    assert "http.post" not in focused["details"]
    assert len(json.dumps(brief)) < len(json.dumps(full))


def test_checks_require_the_host_bound_target(tmp_path: Path) -> None:
    result = _run(tmp_path, package_id=None)
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["phase"] == "configuration"
    assert "AICHIVER_TARGET_PACKAGE_ID" in payload["error"]["message"]


@pytest.mark.parametrize("failed", [False, True])
def test_validate_uses_bound_target_and_shared_report(tmp_path: Path, monkeypatch, capsys, failed) -> None:
    from aichiver.authoring import candidate_validation
    from aichiver.packages.contracts import (
        PackageCallFailed,
        ValidationError,
        ValidationReport,
    )
    from scripts import site_ai_authoring_candidate_tool as tool

    (tmp_path / "router.py").write_text("def select(*args): return None\n")
    (tmp_path / "lifecycle.py").write_text("def prepare(): pass\ndef trial(): pass\n")
    (tmp_path / "SITE_NOTES.md").write_text("# Notes\n")
    report = ValidationReport(
        0.125, {"db.execute": 2}, phase="trial" if failed else "complete",
        stages={"prepare": {"db.execute": 1}, "trial": {"db.execute": 1}},
        error=ValidationError("AssertionError", "wrong entity", "lifecycle.py:12") if failed else None,
    )
    def validate(root, package_id, settings):
        assert root == tmp_path and package_id == 37
        if failed:
            error = PackageCallFailed("runtime_error", "wrong entity", "full internal traceback")
            error.validation_report = report
            raise error
        return report
    monkeypatch.setattr(candidate_validation, "validate_candidate", validate)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--validate"])
    for name, value in {
        "AICHIVER_CANDIDATE_ROOT": str(tmp_path), "AICHIVER_TARGET_PACKAGE_ID": "37",
        "AICHIVER_AUTHORING_VALIDATION_SETTINGS_JSON": "{}",
        "AICHIVER_DATABASE_URL": "postgresql+psycopg://localhost/unused",
        "AICHIVER_ARTIFACT_PACKFILE_ROOT": str(tmp_path / "packfiles"),
        "AICHIVER_SITE_AI_AUTHORING_PROXY_POOL_JSON": '{"routes":[]}',
    }.items():
        monkeypatch.setenv(name, value)
    assert tool.main() == int(failed)
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out) == report.as_dict()
