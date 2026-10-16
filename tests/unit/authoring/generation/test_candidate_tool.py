from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT = REPO_ROOT / "scripts" / "site_ai_authoring_candidate_tool.py"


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
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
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
    assert payload == {"status": "ok", "frontend": None}
    assert not list(candidate.rglob("__pycache__"))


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
