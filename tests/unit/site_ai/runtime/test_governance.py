from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from aichiver.db.models import FrontendRegistration
from aichiver.site_ai.extensions.frontend import FrontendReleaseError
from aichiver.site_ai.extensions.frontier import FrontierSelection
from aichiver.site_ai.package.layout import PackageLayout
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
from aichiver.site_ai.source.candidates import CandidateStore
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
    runtime = ProductionGovernanceOperationRuntime(
        layout=layout,
        repository=repository,
        releases=releases,
        candidates=CandidateStore(layout.candidates),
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
    operation = ValidationOperation("job-7", 7, "d" * 64)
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


class _RegistrationSession:
    def __init__(self, row) -> None:
        self.row = row
        self.flushed = False

    def flush(self) -> None:
        self.flushed = True

    def get(self, model, package_id):
        assert model is FrontendRegistration
        assert package_id == -12
        return self.row


def _candidate_snapshot(root: Path) -> PackageSnapshot:
    return PackageSnapshot(
        package_id=-12,
        source=root,
        digest="d" * 64,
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
    session = _RegistrationSession(
        SimpleNamespace(registered_name="console", static_root="browser")
    )

    with pytest.raises(FrontendReleaseError, match="unrevisioned absolute resource"):
        _validate_candidate_frontend(
            session,  # type: ignore[arg-type]
            _candidate_snapshot(candidate),
        )

    assert session.flushed is True


def test_candidate_frontend_validation_skips_unregistered_package(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    session = _RegistrationSession(None)

    _validate_candidate_frontend(
        session,  # type: ignore[arg-type]
        _candidate_snapshot(candidate),
    )

    assert session.flushed is True


def test_activation_settlement_requires_the_pointer_at_the_frozen_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, runtime = _runtime(tmp_path)
    operation = ActivationPrepareOperation(
        job_id="42",
        package_id=12,
        expected_claim_owner="worker-1",
        expected_claim_epoch=3,
        expected_current_package_id=0,
        expected_commit="c" * 40,
        reviewed_digest="d" * 64,
        expected_pointer_predecessor="b" * 40,
    )
    pointer = {"value": operation.expected_pointer_predecessor}
    monkeypatch.setattr(
        runtime.repository,
        "publishing_candidate",
        lambda package_id, job_id: operation.expected_commit,
    )
    monkeypatch.setattr(
        runtime.repository,
        "accepted_commit",
        lambda package_id: operation.expected_commit,
    )
    monkeypatch.setattr(
        runtime.releases,
        "pointer_commit",
        lambda package_id: pointer["value"],
    )
    monkeypatch.setattr(
        runtime.repository,
        "commit_parents",
        lambda commit: (operation.expected_pointer_predecessor,),
    )
    monkeypatch.setattr(
        runtime.releases,
        "verify_release",
        lambda **kwargs: SimpleNamespace(
            commit_oid=operation.expected_commit,
            digest=operation.reviewed_digest,
        ),
    )

    with pytest.raises(RuntimeError, match="frozen target"):
        runtime._require_activation_publication(operation)

    pointer["value"] = operation.expected_commit
    runtime._require_activation_publication(operation)
    engine.dispose()
