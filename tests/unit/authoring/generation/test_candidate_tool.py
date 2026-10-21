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
    assert "types.PageRewardObservation" in sdk_reference("types.PageRewardObservation")["interfaces"]
    with pytest.raises(ValueError, match="available:.*PeriodicPlanView"):
        sdk_reference("types.MissingRecord")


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


def _run(candidate: Path) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["AICHIVER_CANDIDATE_ROOT"] = str(candidate)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment.pop("PYTHONPATH", None)
    return subprocess.run(
        [sys.executable, str(SCRIPT)],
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

    completed = _run(candidate)
    payload = json.loads(completed.stdout)

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert payload == {"status": "ok", "frontend": None, "site_notes": False}
    assert not list(candidate.rglob("__pycache__"))
    (candidate / "SITE_NOTES.md").write_text("# Notes\n", encoding="utf-8")
    assert json.loads(_run(candidate).stdout)["site_notes"] is True


@pytest.mark.parametrize(
    ("filename", "source"),
    [
        ("router.py", "def select(:\n"),
        ("parsers/content.py", "return None\n"),
    ],
)
def test_candidate_tool_reports_python_compile_errors(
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

    completed = _run(candidate)
    payload = json.loads(completed.stdout)

    assert completed.returncode == 1
    assert completed.stderr == ""
    assert payload["status"] == "error"
    assert payload["error_type"] == "SyntaxError"
    assert Path(filename).name in payload["message"]
    assert "line 1" in payload["message"]
    assert "Traceback" not in completed.stdout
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
    assert payload["error_type"] == "ValueError"
    assert "router.py" in payload["message"]
    assert "Traceback" not in completed.stdout
