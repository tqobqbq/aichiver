from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_docker_deployment_assets_are_not_part_of_local_runtime() -> None:
    assert not (ROOT / "Dockerfile").exists()
    assert not (ROOT / "docker-compose.yml").exists()
    assert not (ROOT / ".dockerignore").exists()


def test_makefile_keeps_local_runtime_targets_without_docker_targets() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "local-install:" in makefile
    assert "local-migrate:" in makefile
    assert "local-bootstrap:" in makefile
    assert "local-readiness:" in makefile
    assert "local-schema-drift-check:" in makefile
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


def test_web_search_placeholder_does_not_claim_body_search() -> None:
    index_html = (ROOT / "src/webarchiver/web/templates/index.html").read_text(encoding="utf-8")

    assert "Search captures by URL, status, or metadata" in index_html
    assert "page text" not in index_html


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
