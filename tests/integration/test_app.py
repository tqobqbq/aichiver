from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

import aichiver.app as application
from aichiver.infra.postgres_locks import CoordinatorLeadershipUnavailable
from aichiver.config import Settings
from aichiver.authoring.llm import LLMConfig
from aichiver.packages.layout import PackageLayout
from aichiver.packages.runtime import PackageRuntime


class _Authoring:
    def __init__(self) -> None:
        self.closed = False
        self.llm_config = LLMConfig("codex", "fake-model", "low")

    def close(self) -> None:
        self.closed = True


def test_application_owns_one_runtime_and_releases_runs_resources_and_leadership(
    postgres_database_engine: Engine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project_root = Path(__file__).resolve().parents[2]
    layout = PackageLayout(
        state_root=tmp_path / "package-store",
        default_package_root=project_root / "scripts" / "site_packages" / "0",
    )
    with postgres_database_engine.connect() as connection:
        owner_role = connection.scalar(text("SELECT current_user"))
    settings = Settings(
        _env_file=None,
        database_url=postgres_database_engine.url.render_as_string(hide_password=False),
        database_owner_role=owner_role,
        local_artifact_root=str(tmp_path / "artifacts"),
        learning_checkpoint_dir=str(tmp_path / "learning"),
        site_ai_package_store_root=str(layout.state_root),
        site_ai_authoring_run_root=str(tmp_path / "authoring"),
        site_ai_authoring_cgroup_root=str(tmp_path / "authoring-cgroups"),
        crawl_workers=1,
        periodic_workers=0,
        tldextract_offline=True,
    )
    authoring: list[_Authoring] = []
    runtimes: list[PackageRuntime] = []

    def build_authoring(**_kwargs):
        service = _Authoring()
        authoring.append(service)
        return service, {"status": "ready", "checks": {}, "reasons": []}

    def build_runtime(*args, **kwargs):
        runtime = PackageRuntime(*args, **kwargs)
        runtimes.append(runtime)
        return runtime

    monkeypatch.setattr(application, "default_package_layout", lambda _settings=None: layout)
    monkeypatch.setattr(application, "PackageRuntime", build_runtime)
    monkeypatch.setattr(
        "aichiver.authoring.factory.build_authoring_service", build_authoring
    )
    monkeypatch.setenv("AICHIVER_TLDEXTRACT_OFFLINE", "true")
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.delenv("UVICORN_WORKERS", raising=False)

    resources = application.build_app_resources(settings)
    try:
        runtime = resources.package_runtime
        assert runtimes == [runtime]
        assert resources.frontier_runner.package_runtime is runtime
        assert resources.periodic_runner.package_runtime is runtime
        assert resources.frontend_runtime.package_runtime is runtime
        assert resources.workflow.package_runtime is runtime
        assert resources.coordinator.pool.runner is resources.frontier_runner
        assert resources.coordinator.workflow is resources.workflow
        resources.coordinator.start()

        url = "https://example.com/app-resource-check"
        assert runtime.call(
            0, "router", "can_admit_url", {"url": url}, url=url, timeout=15.0
        ) is True
        status = runtime.status_snapshot()
        assert status["active_count"] == 0
        assert status["runs"] == []
        assert resources.script_resources.session_factory is resources.session_factory

        with pytest.raises(CoordinatorLeadershipUnavailable, match="another"):
            application.build_app_resources(settings)
        assert runtimes == [runtime]
        assert len(authoring) == 1
        resources.leadership.assert_held()
    finally:
        resources.close()

    resources.close()
    assert authoring[0].closed
    assert not resources.coordinator.accepting
    assert resources.package_runtime.status_snapshot()["closed"] is True
    assert resources.package_runtime.status_snapshot()["active_count"] == 0
    with pytest.raises(CoordinatorLeadershipUnavailable, match="closed"):
        resources.leadership.assert_held()

    replacement = application.build_app_resources(settings)
    try:
        replacement.leadership.assert_held()
        assert len(runtimes) == 2
        assert replacement.package_runtime is not runtime
    finally:
        replacement.close()
    assert all(service.closed for service in authoring)
