from __future__ import annotations

from pathlib import Path

import pytest

from aichiver.application.execution.coordination.leadership import (
    CoordinatorLeadershipUnavailable,
    PostgresCoordinatorLeadership,
)
from aichiver.composition.coordinator import build_coordinator_runtime
from aichiver.composition.execution import compose_execution_runtime
from aichiver.composition.package_bootstrap import (
    bootstrap_execution_package_sources,
)
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.frontend import FrontendReleaseRepository
from aichiver.site_ai.runtime.recovery import hold_process_url_rollover_fence
from aichiver.site_ai.runtime.worker import TrustedPackageWorker
from aichiver.site_ai.source.accepted import AcceptedSourceReader
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository


def _storage_graph(tmp_path: Path):
    project = tmp_path / "project"
    default_package = project / "scripts/site_packages/0"
    default_package.mkdir(parents=True)
    (default_package / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (default_package / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )
    layout = PackageLayout(
        state_root=tmp_path / "state",
        default_package_root=default_package,
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    releases = PackageReleaseStore(layout, repository)
    return layout, repository, releases


def test_execution_composition_has_no_authoring_or_candidate_store(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _storage_graph(tmp_path)
    sources = bootstrap_execution_package_sources(
        layout=layout,
        releases=releases,
    )
    worker = TrustedPackageWorker()
    frontend_repository = FrontendReleaseRepository()
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
        operation_worker=worker,
        frontend_repository=frontend_repository,
    )
    try:
        assert runtime.frontier_runner.operation_executor is worker
        assert (
            runtime.frontier_runner.rollover_fence
            is hold_process_url_rollover_fence
        )
        assert runtime.periodic_runner.operation_executor is worker
        assert runtime.frontend_runtime.worker is worker
        assert runtime.package_render_service.worker is worker
        assert runtime.frontend_runtime.repository is frontend_repository
        assert callable(runtime.frontend_runtime.releases.current)
        assert not hasattr(runtime.frontend_runtime.releases, "activate")
        assert not hasattr(runtime.frontend_runtime.releases, "verify_release")
        assert not hasattr(runtime.frontend_runtime.releases, "pointer_commit")
        reader = runtime.frontend_runtime.releases._CurrentPackageSnapshots__reader
        assert type(reader) is CurrentReleaseReader
        accepted = reader._CurrentReleaseReader__accepted
        assert type(accepted) is AcceptedSourceReader
        assert not hasattr(reader, "repository")
        assert not hasattr(reader, "activate")
        assert not hasattr(reader, "materialize")
        assert runtime.status_snapshot().ready is True
        assert not hasattr(runtime, "layout")
        assert not hasattr(runtime, "repository")
        assert not hasattr(runtime, "releases")
        assert not hasattr(runtime, "session_scope")
        assert not hasattr(runtime, "operation_runtime")
        assert not hasattr(runtime, "runner")
        assert not hasattr(runtime, "candidates")
        assert not hasattr(runtime, "generator")
    finally:
        runtime.close()
    assert runtime.status_snapshot().state == "stopped"


def test_execution_composition_rejects_mismatched_storage_graph(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _storage_graph(tmp_path)
    other_layout = PackageLayout(
        state_root=tmp_path / "other-state",
        default_package_root=layout.default_package_root,
        project_root=layout.project_root,
    )

    with pytest.raises(ValueError, match="must agree"):
        bootstrap_execution_package_sources(
            layout=other_layout,
            releases=releases,
        )


def test_execution_runtime_releases_injected_leadership_once(
    tmp_path: Path,
) -> None:
    layout, repository, releases = _storage_graph(tmp_path)
    sources = bootstrap_execution_package_sources(
        layout=layout,
        releases=releases,
    )
    closed: list[object] = []

    class Leadership:
        def assert_held(self) -> None:
            return None

        def close(self) -> None:
            closed.append(self)

    leadership = Leadership()
    runtime = compose_execution_runtime(
        layout=sources.layout,
        current_packages=sources.current_packages,
        sweep_min_round_interval_seconds=0,
        coordinator_leadership=leadership,
    )

    assert runtime.frontier_runner.leadership is leadership
    assert runtime.periodic_runner.leadership is leadership
    runtime.close()
    runtime.close()
    assert closed == [leadership]


def test_coordinator_builder_exposes_leadership_contention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(_factory: object) -> object:
        raise CoordinatorLeadershipUnavailable("already held")

    monkeypatch.setattr(PostgresCoordinatorLeadership, "acquire", refuse)

    with pytest.raises(CoordinatorLeadershipUnavailable, match="already held"):
        build_coordinator_runtime()
