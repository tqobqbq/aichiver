from __future__ import annotations

from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from aichiver.site_ai.extensions.blacklist import ApexBlacklist
from aichiver.site_ai.extensions.frontend import FrontendReleaseError
from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.context.base import RouteIdentity
from aichiver.site_ai.runtime.governance import (
    ProductionGovernanceOperationRuntime,
    _validate_candidate_frontend,
)
from aichiver.site_ai.runtime.package_registry import PackageSnapshot
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    OperationEnvelope,
    ProcessUrlOperation,
    ValidationOperation,
)
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository

_POSTGRESQL_URL = (
    "postgresql+psycopg://governance-test:governance-test@db.invalid/aichiver"
)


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
    exports = CommitExportStore(layout, repository)
    engine = sa.create_engine(_POSTGRESQL_URL)
    factory = sessionmaker(
        bind=engine,
        class_=Session,
        autoflush=False,
        expire_on_commit=False,
    )
    runtime = ProductionGovernanceOperationRuntime(
        layout=layout,
        repository=repository,
        exports=exports,
        application_deployment_revision="test-deployment",
        url_blacklist=ApexBlacklist(),
        session_factory=factory,
    )
    return engine, runtime


def test_governance_runtime_rejects_execution_before_building_services(
    tmp_path: Path,
) -> None:
    engine, runtime = _runtime(tmp_path)
    process = OperationEnvelope(
        ProcessUrlOperation(FrontierSelection(7, 100, None, None))
    )
    try:
        with pytest.raises(TypeError, match="execution composition"):
            runtime.services(process)
    finally:
        engine.dispose()


def test_validation_services_hold_the_operation_backend_fence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, runtime = _runtime(tmp_path)
    operation = ValidationOperation("job-7", 7, "d" * 40)
    held: list[tuple[Session, ValidationOperation]] = []
    monkeypatch.setattr(
        "aichiver.site_ai.runtime.governance.hold_validation_backend_fence",
        lambda session, request: held.append((session, request)),
    )

    services = runtime.services(OperationEnvelope(operation))
    try:
        assert held == [(services.session, operation)]
    finally:
        services.close()
        engine.dispose()


def test_validation_resources_are_ephemeral_and_removed_with_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, runtime = _runtime(tmp_path)
    operation = ValidationOperation("job-7", 7, "d" * 40)
    monkeypatch.setattr(
        "aichiver.site_ai.runtime.governance.hold_validation_backend_fence",
        lambda _session, _request: None,
    )
    services = runtime.services(OperationEnvelope(operation))
    scratch = services.contexts.dependencies.scratch
    try:
        resources = services.contexts.lifecycle_prepare(
            RouteIdentity(7, None, None)
        ).resources
        marker = resources / "validation-only-state"
        marker.write_text("ephemeral", encoding="utf-8")
        assert resources.is_relative_to(scratch)
        assert marker.is_file()
    finally:
        services.close()
        engine.dispose()

    assert not scratch.exists()


def _candidate_snapshot(root: Path) -> PackageSnapshot:
    return PackageSnapshot(
        package_id=-12,
        source=root,
        revision="d" * 40,
        kind="candidate",
        candidate_id=7,
    )


def test_candidate_frontend_validation_materializes_final_registration(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    static = candidate / "browser"
    static.mkdir(parents=True)
    (static / "index.html").write_text(
        '<script src="/assets/app.js"></script>',
        encoding="utf-8",
    )
    (candidate / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (candidate / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )
    (candidate / "frontend.json").write_text(
        '{"name":"console","static_root":"browser"}\n',
        encoding="utf-8",
    )

    with pytest.raises(FrontendReleaseError, match="unrevisioned absolute resource"):
        _validate_candidate_frontend(
            object(),  # type: ignore[arg-type]
            _candidate_snapshot(candidate),
        )


def test_candidate_frontend_validation_skips_unregistered_package(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (candidate / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )

    _validate_candidate_frontend(
        object(),  # type: ignore[arg-type]
        _candidate_snapshot(candidate),
    )


def test_activation_settlement_requires_retained_exported_revision(
    tmp_path: Path,
) -> None:
    engine, runtime = _runtime(tmp_path)
    workspace = runtime.layout.candidate_workspace("42", 3)
    workspace.mkdir(parents=True)
    (workspace / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (workspace / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )
    committed = runtime.repository.commit_candidate(
        package_id=12,
        job_id="42",
        claim_epoch=3,
        expected_current=None,
        base_commit=None,
    )
    operation = ActivationPrepareOperation(
        job_id="42",
        package_id=12,
        expected_claim_owner="worker-1",
        expected_claim_epoch=3,
        expected_current_package_id=0,
        candidate_commit_oid=committed.commit_oid,
        expected_current_commit_oid=None,
        frontend_registered_name=None,
        frontend_static_root=None,
    )

    with pytest.raises(RuntimeError, match="not retained"):
        runtime._require_activation_publication(operation)

    runtime.repository.retain_revision(12, committed.commit_oid)
    runtime.exports.materialize(package_id=12, commit_oid=committed.commit_oid)
    runtime._require_activation_publication(operation)
    engine.dispose()
