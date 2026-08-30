from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

import aichiver.site_ai.runtime.operation_graph as operation_graph
from aichiver.site_ai.extensions.blacklist import ApexBlacklist
from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.extensions.periodic import PeriodicSelection
from aichiver.site_ai.package.layout import PackageLayout, PackageLayoutError
from aichiver.site_ai.runtime.context.base import RouteIdentity
from aichiver.site_ai.runtime.context.controls import (
    DirectPeriodicControl,
)
from aichiver.site_ai.runtime.learning_rpc.proxy import (
    LearningRpcProxy,
    ReadOnlyLearningFacade,
    UNAVAILABLE_FAST_FEEDBACK_LEASES,
    UNAVAILABLE_LEARNING,
    bind_learning_proxy,
)
from aichiver.site_ai.runtime.production import ProductionExecutionOperationRuntime
from aichiver.site_ai.runtime.protocol.operations import (
    OperationEnvelope,
    PeriodicOperation,
    ProcessUrlOperation,
    ValidationOperation,
)
from aichiver.site_ai.runtime.snapshots import CurrentPackageSnapshots
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository

_POSTGRESQL_URL = (
    "postgresql+psycopg://runtime-test:runtime-test@db.invalid/aichiver"
)


def _runtime(tmp_path: Path, *, page_reward_resolver=None):
    project = tmp_path / "project"
    default_package = project / "scripts" / "site_packages" / "0"
    default_package.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default_package,
        project_root=project,
    )
    repository = PackageRepository(layout)
    exports = CommitExportStore(layout, repository)
    engine = sa.create_engine(_POSTGRESQL_URL)
    factory = sessionmaker(
        bind=engine,
        class_=Session,
        autoflush=False,
        expire_on_commit=False,
    )
    runtime = ProductionExecutionOperationRuntime(
        current_packages=CurrentPackageSnapshots(
            CurrentReleaseReader(
                layout,
                exports,
                factory,
                application_deployment_revision="test-deployment",
            )
        ),
        session_factory=factory,
        page_reward_resolver=page_reward_resolver,
        url_blacklist=ApexBlacklist(),
    )
    return engine, runtime, layout, exports


def test_execution_runtime_injects_the_neutral_page_reward_resolver(
    tmp_path: Path,
) -> None:
    class Resolver:
        def resolve_authoritative_page_rewards(self, url_ids):
            return tuple(None for _url_id in url_ids)

    resolver = Resolver()
    engine, runtime, _layout, _releases = _runtime(
        tmp_path,
        page_reward_resolver=resolver,
    )
    services = runtime.services(
        OperationEnvelope(ProcessUrlOperation(FrontierSelection(7, 100, None, None)))
    )
    try:
        assert services.contexts.dependencies.urls._page_reward_resolver is resolver
    finally:
        services.close()
        engine.dispose()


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
    validation = OperationEnvelope(ValidationOperation("job-7", 7, "d" * 40))
    try:
        with pytest.raises(TypeError, match="governance composition"):
            runtime.services(validation)
    finally:
        engine.dispose()


def test_services_bind_direct_controls_to_the_resolved_package(
    tmp_path: Path,
) -> None:
    engine, runtime, _layout, _releases = _runtime(tmp_path)
    learning = LearningRpcProxy(None, deadline=0.0)
    with bind_learning_proxy(learning):
        services = runtime.services(
            OperationEnvelope(
                ProcessUrlOperation(FrontierSelection(7, 100, None, None))
            )
        )
    scratch = services.contexts.dependencies.scratch
    identity = RouteIdentity(12, 3, "example.com")
    try:
        process = services.contexts.process(identity)
        prepare = services.contexts.lifecycle_prepare(identity)

        assert isinstance(process.periodic, DirectPeriodicControl)
        assert process.periodic is services.contexts.process(identity).periodic
        assert not hasattr(prepare, "frontend")
        assert isinstance(process.learning, ReadOnlyLearningFacade)
        assert process.learning is not learning
        assert process.learning is services.contexts.dependencies.learning
        assert callable(process.learning.predict_links_batch)
        assert not hasattr(process.learning, "reserve_fast_feedback")
        assert not hasattr(process.learning, "cancel_fast_feedback")
        assert services.contexts.dependencies.session is services.session
        assert scratch.is_dir()
    finally:
        services.close()
        engine.dispose()

    assert not scratch.exists()


def test_disabled_learning_constructs_no_rpc_facades(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, runtime, _layout, _releases = _runtime(tmp_path)
    monkeypatch.setattr(
        operation_graph,
        "ReadOnlyLearningFacade",
        lambda _proxy: pytest.fail("disabled learning constructed a public facade"),
    )
    monkeypatch.setattr(
        operation_graph,
        "FastFeedbackLeasePort",
        lambda _proxy: pytest.fail("disabled learning constructed a lease facade"),
    )

    services = runtime.services(
        OperationEnvelope(ProcessUrlOperation(FrontierSelection(7, 100, None, None)))
    )
    try:
        assert services.contexts.dependencies.learning is UNAVAILABLE_LEARNING
        assert (
            services.contexts.dependencies.urls._feedback_leases
            is UNAVAILABLE_FAST_FEEDBACK_LEASES
        )
    finally:
        services.close()
        engine.dispose()


def test_production_resources_persist_across_graphs_and_isolate_packages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, runtime, layout, _releases = _runtime(tmp_path)
    monkeypatch.setattr(operation_graph, "default_package_layout", lambda: layout)
    envelope = OperationEnvelope(
        ProcessUrlOperation(FrontierSelection(7, 100, None, None))
    )
    identity = RouteIdentity(12, 3, "example.com")
    other_identity = RouteIdentity(13, 3, "example.com")

    first = runtime.services(envelope)
    try:
        resources = first.contexts.process(identity).resources
        marker = resources / "state.bin"
        marker.write_bytes(b"durable-state")
        other_resources = first.contexts.process(other_identity).resources
        assert resources != other_resources
        assert resources == layout.package_resources(12)
        assert other_resources == layout.package_resources(13)
        assert resources.stat().st_mode & 0o777 == 0o700
    finally:
        first.close()

    second = runtime.services(envelope)
    try:
        assert second.contexts.process(identity).resources == resources
        assert marker.read_bytes() == b"durable-state"
    finally:
        second.close()
        engine.dispose()


def test_production_resources_fail_closed_if_the_root_becomes_a_symlink(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, runtime, layout, _releases = _runtime(tmp_path)
    monkeypatch.setattr(operation_graph, "default_package_layout", lambda: layout)
    resources = layout.ensure_package_resources(12)
    resources.rmdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    resources.symlink_to(outside, target_is_directory=True)
    services = runtime.services(
        OperationEnvelope(ProcessUrlOperation(FrontierSelection(7, 100, None, None)))
    )
    try:
        with pytest.raises(PackageLayoutError, match="plain directory"):
            services.contexts.process(RouteIdentity(12, 3, "example.com"))
    finally:
        services.close()
        engine.dispose()


def test_resource_layout_failure_closes_the_open_operation_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, base_runtime, layout, _releases = _runtime(tmp_path)

    class TrackingSession(Session):
        close_calls = 0

        def close(self) -> None:
            type(self).close_calls += 1
            super().close()

    created: list[TrackingSession] = []

    def session_factory() -> Session:
        session = TrackingSession(bind=engine)
        created.append(session)
        return session

    runtime = ProductionExecutionOperationRuntime(
        current_packages=base_runtime.current_packages,
        session_factory=session_factory,
        url_blacklist=ApexBlacklist(),
    )
    layout.ensure_directories()
    layout.resources.rmdir()
    outside = tmp_path / "outside-resource-parent"
    outside.mkdir()
    layout.resources.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(operation_graph, "default_package_layout", lambda: layout)

    try:
        with pytest.raises(PackageLayoutError, match="plain directory"):
            runtime.services(
                OperationEnvelope(
                    ProcessUrlOperation(FrontierSelection(7, 100, None, None))
                )
            )
        assert created and TrackingSession.close_calls == 1
    finally:
        engine.dispose()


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


def test_package_zero_runtime_reads_application_deployment_directly(tmp_path: Path) -> None:
    engine, runtime, layout, _exports = _runtime(tmp_path)
    source = layout.default_package_root
    router = source / "router.py"
    router.write_text("def route(ctx, url): return object()\n", encoding="utf-8")
    (source / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )
    resolved = runtime.current_packages.current(0)
    services = runtime.services(
        OperationEnvelope(ProcessUrlOperation(FrontierSelection(7, 100, None, None)))
    )
    scratch = services.contexts.dependencies.scratch
    services.close()

    assert resolved.package_id == 0
    assert resolved.revision == "test-deployment"
    assert resolved.source == source
    assert not scratch.exists()
    assert resolved.source.is_dir()
    engine.dispose()
