from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_docker_compose_defines_postgres_service_for_default_database_url() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")

    assert "app:" in compose
    assert "build:" in compose
    assert "depends_on:" in compose
    assert "postgres:" in compose
    assert "condition: service_healthy" in compose
    assert "WEBARCHIVER_DATABASE_URL: postgresql+psycopg://webarchiver:webarchiver@postgres:5432/webarchiver" in compose
    assert "WEBARCHIVER_LOCAL_ARTIFACT_ROOT: /app/data/artifacts" in compose
    assert "WEBARCHIVER_CODEX_PROVIDER_ID: ${WEBARCHIVER_CODEX_PROVIDER_ID:-}" in compose
    assert '"${WEBARCHIVER_HTTP_PORT:-8000}:8000"' in compose
    assert "http://127.0.0.1:8000/health" in compose
    assert "${CODEX_HOME:-/root/.codex}:/root/.codex:ro" in compose
    assert "postgres:" in compose
    assert "postgres:16" in compose
    assert "POSTGRES_DB: webarchiver" in compose
    assert "POSTGRES_USER: webarchiver" in compose
    assert "POSTGRES_PASSWORD: webarchiver" in compose
    assert '"5432:5432"' in compose
    assert "pg_isready -U webarchiver -d webarchiver" in compose


def test_dockerfile_defines_app_runtime_entrypoint() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "FROM python:3.12-slim" in dockerfile
    assert "pip install --no-cache-dir -e ." in dockerfile
    assert "alembic.ini" in dockerfile
    assert "EXPOSE 8000" in dockerfile
    assert 'CMD ["webarchiver", "serve"]' in dockerfile


def test_dockerignore_excludes_local_runtime_and_worktree_noise() -> None:
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")

    assert ".git" in dockerignore
    assert ".worktrees" in dockerignore
    assert "__pycache__" in dockerignore
    assert ".pytest_cache" in dockerignore
    assert ".env" in dockerignore


def test_ci_workflow_runs_tests_and_compose_validation_without_live_llm() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "python-version: \"3.12\"" in workflow
    assert "python -m pip install -e .[dev]" in workflow
    assert "python -m pytest -q" in workflow
    assert "docker compose config" in workflow
    assert "productization-gate" not in workflow
    assert "ai-provider-smoke" not in workflow


def test_makefile_exposes_productization_operator_targets() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert ".PHONY:" in makefile
    assert "test:" in makefile
    assert "\tenv -u WEBARCHIVER_CODEX_PROVIDER_ID python3 -m pytest -q" in makefile
    assert "productize: test compose-config gate" in makefile
    assert "postgres-up:" in makefile
    assert "\tdocker compose up -d postgres" in makefile
    assert "app-up:" in makefile
    assert "\tdocker compose up --build app" in makefile
    assert "compose-config:" in makefile
    assert "\tdocker compose config" in makefile
    assert "migrate:" in makefile
    assert "\talembic upgrade head" in makefile
    assert "bootstrap:" in makefile
    assert "\tpython3 -m webarchiver.main bootstrap" in makefile
    assert "readiness:" in makefile
    assert "\tpython3 -m webarchiver.main readiness-snapshot" in makefile
    assert "ai-status:" in makefile
    assert "\tpython3 -m webarchiver.main ai-provider-status" in makefile
    assert "ai-smoke:" in makefile
    assert "\tpython3 -m webarchiver.main ai-provider-smoke" in makefile
    assert "gate:" in makefile
    assert "\tpython3 -m webarchiver.main productization-gate" in makefile
    assert "secret:" in makefile
    assert "\tpython3 -m webarchiver.main generate-secret-key" in makefile


def test_makefile_exposes_local_no_docker_targets() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "local-db-status:" in makefile
    assert "\tpg_isready -h localhost -p 5432 -U webarchiver -d webarchiver" in makefile
    assert "local-install:" in makefile
    assert "\tpython3 -m pip install -e .[dev]" in makefile
    assert "local-setup: local-db-status migrate bootstrap" in makefile
    assert "local-serve:" in makefile
    assert "\tWEBARCHIVER_LOCAL_READINESS_MODE=true python3 -m webarchiver.main serve" in makefile


def test_productization_readiness_doc_lists_gates_and_known_blockers() -> None:
    doc = (ROOT / "docs" / "productization-readiness.md").read_text(encoding="utf-8")

    assert "python3 -m pytest -q" in doc
    assert "docker compose config" in doc
    assert "python3 -m webarchiver.main productization-gate" in doc
    assert "AI provider live smoke" in doc
    assert "PostgreSQL" in doc
    assert "WEBARCHIVER_SECRET_KEY" in doc
    assert "${WEBARCHIVER_HTTP_PORT:-8000}" in doc
    assert "Do not mark the project productized until every gate is green." in doc


def test_env_example_documents_productization_gate_inputs() -> None:
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")

    assert "WEBARCHIVER_DATABASE_URL=postgresql+psycopg://webarchiver:webarchiver@localhost:5432/webarchiver" in env_example
    assert "WEBARCHIVER_LOCAL_READINESS_MODE=true" in env_example
    assert "WEBARCHIVER_CODEX_CONFIG_PATH=/root/.codex/config.toml" in env_example
    assert "WEBARCHIVER_CODEX_PROVIDER_ID=" in env_example
    assert "CODEX_HOME=/root/.codex" in env_example
    assert "WEBARCHIVER_AI_REQUEST_TIMEOUT_SECONDS=20" in env_example
    assert "WEBARCHIVER_LOCAL_ARTIFACT_ROOT=.artifacts" in env_example
    assert "WEBARCHIVER_HTTP_PORT=8000" in env_example
    assert "WEBARCHIVER_TRIAL_DATABASE_URL=" in env_example
