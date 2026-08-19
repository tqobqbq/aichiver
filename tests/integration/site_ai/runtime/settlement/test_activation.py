from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from aichiver.db.enums import LlmOperation, LlmState
from aichiver.db.models import ApexDomain, LlmJob, SiteAiPackage
from aichiver.site_ai.source.candidates import CandidateStore
from aichiver.site_ai.workflow.delete.store import PackageDeleteStore
from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    OperationEnvelope,
    ValidationOperation,
)
from aichiver.site_ai.runtime.package_registry import PackageSnapshotError
from aichiver.site_ai.runtime.governance import (
    ProductionGovernanceOperationRuntime,
)
from aichiver.site_ai.runtime.recovery import (
    activation_backend_terminated,
    hold_activation_backend_fence,
    hold_validation_backend_fence,
    validation_backend_terminated,
)
from aichiver.site_ai.runtime.validation import invoke_activation_prepare

PACKAGE_ID = -12
DIGEST = "d" * 64
COMMIT = "c" * 40
CLAIM_EXPIRES_AT = datetime(2026, 8, 18, tzinfo=UTC)


def _runtime(
    tmp_path: Path,
    session_factory,
) -> ProductionGovernanceOperationRuntime:
    project = tmp_path / "project"
    default_package = project / "scripts" / "site_packages" / "0"
    default_package.mkdir(parents=True)
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=default_package,
        project_root=project,
    )
    repository = PackageRepository(layout)
    return ProductionGovernanceOperationRuntime(
        layout=layout,
        repository=repository,
        releases=PackageReleaseStore(layout, repository),
        candidates=CandidateStore(layout.candidates),
        session_factory=session_factory,
    )


def _seed(session_factory) -> tuple[int, int]:
    with session_factory.begin() as db:
        db.add_all(
            (
                SiteAiPackage(id=0, is_active=True),
                SiteAiPackage(id=PACKAGE_ID, is_active=False),
            )
        )
        db.flush()
        apex = ApexDomain(
            apex_hostname="activation.example",
            site_ai_package_id=0,
            pending_site_ai_package_id=PACKAGE_ID,
            site_ai_package_waiting=True,
        )
        db.add(apex)
        db.flush()
        job = LlmJob(
            apex_domain_id=int(apex.id),
            target_package_id=PACKAGE_ID,
            operation=LlmOperation.CREATE,
            state=LlmState.PUBLISHING,
            candidate_digest=DIGEST,
            activation_expected_current_package_id=0,
            claim_owner="worker-1",
            claim_epoch=3,
            claim_expires_at=CLAIM_EXPIRES_AT,
        )
        db.add(job)
        db.flush()
        return int(apex.id), int(job.id)


def _operation(job_id: int) -> ActivationPrepareOperation:
    return ActivationPrepareOperation(
        job_id=str(job_id),
        package_id=PACKAGE_ID,
        expected_claim_owner="worker-1",
        expected_claim_epoch=3,
        expected_current_package_id=0,
        expected_commit=COMMIT,
        reviewed_digest=DIGEST,
        expected_pointer_predecessor=None,
    )


def _bypass_publication_storage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ProductionGovernanceOperationRuntime,
        "_require_activation_publication",
        lambda _self, _operation: None,
    )
    monkeypatch.setattr(
        ProductionGovernanceOperationRuntime,
        "_publish_frontend",
        lambda _self, _session, _operation: None,
    )


def test_activation_backend_fence_proves_the_root_connection_ended(
    postgres_session_factory,
) -> None:
    operation = _operation(7)
    holder = postgres_session_factory()
    contender = postgres_session_factory()
    try:
        hold_activation_backend_fence(holder, operation)
        assert activation_backend_terminated(contender, operation) is False
    finally:
        contender.close()
        holder.close()

    with postgres_session_factory() as fresh:
        assert activation_backend_terminated(fresh, operation) is True


def test_validation_backend_fence_proves_the_root_connection_ended(
    postgres_session_factory,
) -> None:
    operation = ValidationOperation("7", 7, DIGEST)
    holder = postgres_session_factory()
    contender = postgres_session_factory()
    try:
        hold_validation_backend_fence(holder, operation)
        assert validation_backend_terminated(contender, operation) is False
    finally:
        contender.close()
        holder.close()

    with postgres_session_factory() as fresh:
        assert validation_backend_terminated(fresh, operation) is True


@pytest.mark.parametrize(
    ("owner", "epoch"),
    (("worker-2", 3), ("worker-1", 4)),
)
def test_activation_requires_the_exact_frozen_claim_identity(
    postgres_session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    owner: str,
    epoch: int,
) -> None:
    apex_id, job_id = _seed(postgres_session_factory)
    runtime = _runtime(tmp_path, postgres_session_factory)
    _bypass_publication_storage(monkeypatch)
    operation = replace(
        _operation(job_id),
        expected_claim_owner=owner,
        expected_claim_epoch=epoch,
    )

    with postgres_session_factory() as db:
        with pytest.raises(RuntimeError, match="coordination baseline changed"):
            runtime._settle_activation(db, operation)
        db.rollback()

    with postgres_session_factory() as db:
        assert db.get(SiteAiPackage, PACKAGE_ID).is_active is False
        apex = db.get(ApexDomain, apex_id)
        job = db.get(LlmJob, job_id)
        assert apex.site_ai_package_id == 0
        assert apex.pending_site_ai_package_id == PACKAGE_ID
        assert apex.site_ai_package_waiting is True
        assert job.state == LlmState.PUBLISHING
        assert job.claim_owner == "worker-1"
        assert job.claim_epoch == 3


@pytest.mark.parametrize("drift", ("journal", "apex"))
def test_activation_rejects_a_drifted_frozen_apex_baseline(
    postgres_session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    drift: str,
) -> None:
    apex_id, job_id = _seed(postgres_session_factory)
    runtime = _runtime(tmp_path, postgres_session_factory)
    _bypass_publication_storage(monkeypatch)
    with postgres_session_factory.begin() as writer:
        if drift == "journal":
            writer.get(LlmJob, job_id).activation_expected_current_package_id = 17
        else:
            writer.add(SiteAiPackage(id=17, is_active=True))
            writer.flush()
            writer.get(ApexDomain, apex_id).site_ai_package_id = 17

    with postgres_session_factory() as admission_db:
        with pytest.raises(PackageSnapshotError, match="baseline changed"):
            runtime._require_activation_admission(
                admission_db,
                _operation(job_id),
            )

    with postgres_session_factory() as settlement_db:
        with pytest.raises(RuntimeError, match="baseline changed"):
            runtime._settle_activation(settlement_db, _operation(job_id))
        settlement_db.rollback()

    with postgres_session_factory() as db:
        assert db.get(SiteAiPackage, PACKAGE_ID).is_active is False
        assert db.get(LlmJob, job_id).state == LlmState.PUBLISHING


@pytest.mark.parametrize(
    "operation",
    (LlmOperation.CHANGE, LlmOperation.REPAIR),
)
def test_activation_rejects_a_baseline_with_the_wrong_operation_shape(
    postgres_session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: LlmOperation,
) -> None:
    apex_id, job_id = _seed(postgres_session_factory)
    runtime = _runtime(tmp_path, postgres_session_factory)
    _bypass_publication_storage(monkeypatch)
    with postgres_session_factory.begin() as writer:
        writer.get(LlmJob, job_id).operation = operation

    with postgres_session_factory() as admission_db:
        with pytest.raises(PackageSnapshotError, match="baseline changed"):
            runtime._require_activation_admission(
                admission_db,
                _operation(job_id),
            )

    with postgres_session_factory() as settlement_db:
        with pytest.raises(RuntimeError, match="baseline changed"):
            runtime._settle_activation(settlement_db, _operation(job_id))
        settlement_db.rollback()

    with postgres_session_factory() as db:
        package = db.get(SiteAiPackage, PACKAGE_ID)
        apex = db.get(ApexDomain, apex_id)
        job = db.get(LlmJob, job_id)
        assert package.is_active is False
        assert apex.site_ai_package_id == 0
        assert apex.pending_site_ai_package_id == PACKAGE_ID
        assert job.operation == operation
        assert job.state == LlmState.PUBLISHING


def test_activation_locked_reads_refresh_preloaded_orm_rows(
    postgres_session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _apex_id, job_id = _seed(postgres_session_factory)
    runtime = _runtime(tmp_path, postgres_session_factory)
    _bypass_publication_storage(monkeypatch)

    with postgres_session_factory() as stale_db:
        stale_job = stale_db.get(LlmJob, job_id)
        assert stale_job.claim_owner == "worker-1"

        with postgres_session_factory.begin() as writer:
            current = writer.get(LlmJob, job_id)
            current.claim_owner = "worker-2"
            current.claim_epoch = 4

        with pytest.raises(RuntimeError, match="coordination baseline changed"):
            runtime._settle_activation(stale_db, _operation(job_id))

        assert stale_job.claim_owner == "worker-2"
        assert stale_job.claim_epoch == 4
        stale_db.rollback()


def test_frontend_tree_is_durable_before_terminal_activation_rows(
    postgres_session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    apex_id, job_id = _seed(postgres_session_factory)
    runtime = _runtime(tmp_path, postgres_session_factory)
    marker = tmp_path / "browser-release-durable"
    monkeypatch.setattr(
        ProductionGovernanceOperationRuntime,
        "_require_activation_publication",
        lambda _self, _operation: None,
    )

    def publish_frontend(_self, db, _operation) -> None:
        assert db.get(SiteAiPackage, PACKAGE_ID).is_active is False
        assert db.get(ApexDomain, apex_id).site_ai_package_id == 0
        assert db.get(LlmJob, job_id).state == LlmState.PUBLISHING
        with marker.open("wb") as handle:
            handle.write(b"durable")
            handle.flush()
            os.fsync(handle.fileno())

    monkeypatch.setattr(
        ProductionGovernanceOperationRuntime,
        "_publish_frontend",
        publish_frontend,
    )

    with postgres_session_factory.begin() as db:
        runtime._settle_activation(db, _operation(job_id))
        assert marker.read_bytes() == b"durable"
        assert db.get(SiteAiPackage, PACKAGE_ID).is_active is True
        assert db.get(ApexDomain, apex_id).site_ai_package_id == PACKAGE_ID
        assert db.get(LlmJob, job_id).state == LlmState.ACTIVATED


def test_delete_takeover_fences_a_stale_activation_claim(
    postgres_session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    apex_id, job_id = _seed(postgres_session_factory)
    runtime = _runtime(tmp_path, postgres_session_factory)
    frontend_calls: list[str] = []
    monkeypatch.setattr(
        ProductionGovernanceOperationRuntime,
        "_require_activation_publication",
        lambda _self, _operation: None,
    )
    monkeypatch.setattr(
        ProductionGovernanceOperationRuntime,
        "_publish_frontend",
        lambda _self, _session, _operation: frontend_calls.append("published"),
    )

    with postgres_session_factory.begin() as delete_db:
        fence = PackageDeleteStore(delete_db).fence(PACKAGE_ID)
        assert fence.ticket.job_id == job_id
        assert fence.took_over_writer is True

    with postgres_session_factory() as activation_db:
        with pytest.raises(RuntimeError, match="coordination baseline changed"):
            runtime._settle_activation(activation_db, _operation(job_id))
        activation_db.rollback()

    assert frontend_calls == []
    with postgres_session_factory() as db:
        package = db.get(SiteAiPackage, PACKAGE_ID)
        apex = db.get(ApexDomain, apex_id)
        job = db.get(LlmJob, job_id)
        assert package.is_active is False
        assert apex.site_ai_package_id == 0
        assert job.operation == LlmOperation.DELETE
        assert job.state == LlmState.FENCING
        assert job.activation_expected_current_package_id is None
        assert job.claim_owner is None
        assert job.claim_epoch == 4


def test_delete_takeover_rejects_stale_activation_before_prepare_runs(
    postgres_session_factory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _apex_id, job_id = _seed(postgres_session_factory)
    runtime = _runtime(tmp_path, postgres_session_factory)
    operation = _operation(job_id)
    marker = tmp_path / "prepare-ran"
    source = tmp_path / "frozen-release"
    source.mkdir()
    (source / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (source / "lifecycle.py").write_text(
        "from pathlib import Path\n"
        f"def prepare(ctx): Path({str(marker)!r}).write_text('ran')\n"
        "def trial(ctx): return None\n",
        encoding="utf-8",
    )

    with postgres_session_factory.begin() as delete_db:
        fence = PackageDeleteStore(delete_db).fence(PACKAGE_ID)
        assert fence.took_over_writer is True

    monkeypatch.setattr(
        runtime.repository,
        "publishing_candidate",
        lambda _package_id, _job_id: COMMIT,
    )
    monkeypatch.setattr(
        runtime.repository,
        "accepted_commit",
        lambda _package_id: COMMIT,
    )
    monkeypatch.setattr(
        runtime.repository,
        "commit_parents",
        lambda _commit: (),
    )
    monkeypatch.setattr(
        runtime.releases,
        "pointer_commit",
        lambda _package_id: COMMIT,
    )
    monkeypatch.setattr(
        runtime.releases,
        "verify_release",
        lambda **_kwargs: SimpleNamespace(
            source=source,
            commit_oid=COMMIT,
            digest=DIGEST,
        ),
    )

    services = runtime.services(OperationEnvelope(operation))
    try:
        with pytest.raises(PackageSnapshotError, match="before package execution"):
            invoke_activation_prepare(
                services.registry,
                services.contexts,
                services.snapshots,
                operation,
            )
    finally:
        services.close()

    assert not marker.exists()
