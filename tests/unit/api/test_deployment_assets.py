from __future__ import annotations

from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]


def test_docker_deployment_assets_are_not_part_of_local_runtime() -> None:
    assert not (ROOT / "Dockerfile").exists()
    assert not (ROOT / "docker-compose.yml").exists()
    assert not (ROOT / ".dockerignore").exists()


def test_makefile_keeps_local_runtime_targets_without_docker_targets() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "local-install:" in makefile
    assert "local-bootstrap:" in makefile
    assert "local-readiness:" in makefile
    assert "local-gate:" in makefile
    assert "local-reset-schema:" in makefile
    assert "--i-understand-data-loss" in makefile
    assert "local-run-topic:" in makefile
    assert "local-serve:" in makefile
    assert "archive-url:" in makefile
    assert "replay-capture:" in makefile
    assert "docker compose" not in makefile
    assert "compose-config:" not in makefile
    assert "postgres-up:" not in makefile
    assert "app-up:" not in makefile


@pytest.mark.parametrize("external_url", [None, "postgresql://localhost/explicit"])
def test_integration_target_only_imports_the_test_url(tmp_path, monkeypatch, external_url):
    file_url = "postgresql://test:p$a@localhost/from_file"
    (tmp_path / ".env.local").write_text(
        f"export AICHIVER_TEST_POSTGRES_URL='{file_url}'\nAICHIVER_ENFORCE_WRITE_ORIGIN=false\n"
    )
    # Observe the environment delivered to python -m pytest without connecting to a database.
    (tmp_path / "pytest.py").write_text(
        'import os\nassert "AICHIVER_ENFORCE_WRITE_ORIGIN" not in os.environ\n'
        'print(os.environ["AICHIVER_TEST_POSTGRES_URL"])\n'
    )
    monkeypatch.delenv("AICHIVER_ENFORCE_WRITE_ORIGIN", raising=False)
    if external_url is None:
        monkeypatch.delenv("AICHIVER_TEST_POSTGRES_URL", raising=False)
    else:
        monkeypatch.setenv("AICHIVER_TEST_POSTGRES_URL", external_url)
    result = subprocess.run(
        ["make", "--no-print-directory", "-s", "-f", ROOT / "Makefile", "test-integration"],
        cwd=tmp_path, capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == (external_url or file_url)


def test_repository_does_not_define_github_actions_workflows() -> None:
    workflows = ROOT / ".github" / "workflows"
    assert not workflows.exists(), (
        "The repository owner forbids GitHub Actions workflows; "
        "the productization gate runs locally (make test / make productize)."
    )
    if (ROOT / ".github").exists():
        stray = [
            str(path.relative_to(ROOT))
            for path in (ROOT / ".github").rglob("*")
            if path.suffix in {".yml", ".yaml"}
        ]
        assert stray == []
