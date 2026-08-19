from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.extensions.periodic import PeriodicSelection
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.context.base import RouteIdentity
from aichiver.site_ai.runtime.context.controls import (
    DirectFrontendRegistration,
    DirectPeriodicControl,
)
from aichiver.site_ai.runtime.production import ProductionExecutionOperationRuntime
from aichiver.site_ai.runtime.protocol.operations import (
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
    ValidationOperation,
)
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.source.accepted import AcceptedSourceReader
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository


def _runtime(tmp_path: Path):
    project = tmp_path / "project"
    default_package = project / "scripts" / "site_packages" / "0"
    default_package.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default_package,
        project_root=project,
    )
    repository = PackageRepository(layout)
    releases = PackageReleaseStore(layout, repository)
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    factory = sessionmaker(
        bind=engine,
        class_=Session,
        autoflush=False,
        expire_on_commit=False,
    )
    runtime = ProductionExecutionOperationRuntime(
        current_packages=CurrentPackageSnapshots(
            CurrentReleaseReader(layout, AcceptedSourceReader(layout))
        ),
        session_factory=factory,
    )
    return engine, runtime, layout, releases


def test_execution_runtime_exposes_only_the_current_source_reader(
    tmp_path: Path,
) -> None:
    engine, runtime, _layout, _releases = _runtime(tmp_path)
    try:
        assert not hasattr(runtime, "layout")
        assert not hasattr(runtime, "repository")
        assert not hasattr(runtime, "releases")
        assert not hasattr(runtime, "candidates")
        assert not hasattr(runtime, "activation_settler")
        assert not hasattr(runtime, "session_factory")
        assert callable(runtime.current_packages.current)
        assert not hasattr(runtime.current_packages, "activate")
        assert not hasattr(runtime.current_packages, "verify_release")
        assert not hasattr(runtime.current_packages, "pointer_commit")
    finally:
        engine.dispose()


def test_execution_runtime_rejects_governance_before_building_services(
    tmp_path: Path,
) -> None:
    engine, runtime, _layout, _releases = _runtime(tmp_path)
    validation = OperationEnvelope(ValidationOperation("job-7", 7, "d" * 64))
    try:
        with pytest.raises(TypeError, match="governance composition"):
            runtime.services(validation)
    finally:
        engine.dispose()


def test_services_bind_direct_controls_to_the_resolved_package(
    tmp_path: Path,
) -> None:
    engine, runtime, _layout, _releases = _runtime(tmp_path)
    services = runtime.services(
        OperationEnvelope(ProcessUrlOperation(FrontierSelection(7, 100, None, None)))
    )
    scratch = services.contexts.dependencies.scratch
    identity = RouteIdentity(12, 3, "example.com")
    try:
        process = services.contexts.process(identity)
        prepare = services.contexts.lifecycle_prepare(identity)

        assert isinstance(process.periodic, DirectPeriodicControl)
        assert process.periodic is services.contexts.process(identity).periodic
        assert isinstance(prepare.frontend, DirectFrontendRegistration)
        assert services.contexts.dependencies.session is services.session
        assert scratch.is_dir()
    finally:
        services.close()
        engine.dispose()

    assert not scratch.exists()


def test_periodic_mutation_batch_reaches_the_settlement_driver(
    tmp_path: Path,
) -> None:
    engine, runtime, _layout, _releases = _runtime(tmp_path)
    selection = PeriodicSelection(
        plan_id=11,
        schedule_version=4,
        enabled=True,
        next_run_at=100,
        site_ai_package_id=12,
        task_name="refresh",
        interval_seconds=60,
        apex_domain_id=None,
        last_settlement_token=None,
        consecutive_failures=0,
        settlement_token=UUID("12345678-1234-5678-1234-567812345678"),
    )
    services = runtime.services(OperationEnvelope(PeriodicOperation(selection)))
    try:
        context = services.contexts.periodic(RouteIdentity(12, None, None))
        context.periodic.disable("refresh")

        overlay = services.settlements._periodic_overlay()  # type: ignore[attr-defined]
        assert overlay is not None
        assert overlay.selection == selection
        (mutation,) = overlay.mutations
        assert mutation.plan_id == selection.plan_id
        assert mutation.final is not None
        assert mutation.final.enabled is False
    finally:
        services.close()
        engine.dispose()


def test_package_zero_runtime_uses_the_selected_deployment(tmp_path: Path) -> None:
    engine, runtime, layout, releases = _runtime(tmp_path)
    source = layout.default_package_root
    router = source / "router.py"
    router.write_text("def route(ctx, url): return object()\n", encoding="utf-8")
    (source / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )
    deployed = releases.deploy_default()

    router.write_text("raise RuntimeError('unselected source')\n", encoding="utf-8")
    resolved = releases.current(0)
    services = runtime.services(
        OperationEnvelope(ProcessUrlOperation(FrontierSelection(7, 100, None, None)))
    )
    scratch = services.contexts.dependencies.scratch
    services.close()

    assert resolved == deployed
    assert resolved.source != source
    assert "unselected source" not in resolved.source.joinpath("router.py").read_text(
        encoding="utf-8"
    )
    assert not scratch.exists()
    assert resolved.source.is_dir()
    engine.dispose()
