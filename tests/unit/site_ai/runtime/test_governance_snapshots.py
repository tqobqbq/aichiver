from __future__ import annotations

from pathlib import Path

from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.governance_snapshots import GovernanceSnapshotResolver
from aichiver.site_ai.runtime.protocol.operations import (
    ActivationPrepareOperation,
    ValidationOperation,
)
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository


class _Frontend:
    def frontend_action(self, operation):
        raise AssertionError(operation)


def _source(tmp_path: Path):
    project = tmp_path / "project"
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=project / "scripts" / "site_packages" / "0",
        project_root=project,
    )
    repository = PackageRepository(layout)
    repository.ensure()
    workspace = layout.candidate_workspace("7", 1)
    workspace.mkdir(parents=True)
    (workspace / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (workspace / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )
    committed = repository.commit_candidate(
        package_id=-12,
        job_id="7",
        claim_epoch=1,
        expected_current=None,
        base_commit=None,
    )
    return layout, repository, CommitExportStore(layout, repository), committed


def test_validation_resolver_exports_the_exact_candidate_commit(
    tmp_path: Path,
) -> None:
    _layout, repository, exports, committed = _source(tmp_path)
    resolver = GovernanceSnapshotResolver(
        repository=repository,
        exports=exports,
        frontend=_Frontend(),
        validation_admission=lambda _operation: -12,
        activation_admission=lambda _operation: None,
    )
    operation = ValidationOperation("7", 7, committed.commit_oid)

    snapshot = resolver.validation(operation)

    assert snapshot.kind == "candidate"
    assert snapshot.package_id == -12
    assert snapshot.candidate_id == 7
    assert snapshot.revision == committed.commit_oid
    assert snapshot.source == exports.locate(
        package_id=-12,
        commit_oid=committed.commit_oid,
    ).source


def test_activation_resolver_requires_retained_materialized_revision(
    tmp_path: Path,
) -> None:
    _layout, repository, exports, committed = _source(tmp_path)
    repository.retain_revision(-12, committed.commit_oid)
    exports.materialize(package_id=-12, commit_oid=committed.commit_oid)
    admitted: list[ActivationPrepareOperation] = []
    resolver = GovernanceSnapshotResolver(
        repository=repository,
        exports=exports,
        frontend=_Frontend(),
        validation_admission=lambda _operation: -12,
        activation_admission=admitted.append,
    )
    operation = ActivationPrepareOperation(
        job_id="7",
        package_id=-12,
        expected_claim_owner="worker-1",
        expected_claim_epoch=1,
        expected_current_package_id=0,
        candidate_commit_oid=committed.commit_oid,
        expected_current_commit_oid=None,
        frontend_registered_name=None,
        frontend_static_root=None,
    )

    snapshot = resolver.activation_prepare(operation)

    assert snapshot.kind == "activation"
    assert snapshot.package_id == -12
    assert snapshot.revision == committed.commit_oid
    assert admitted == [operation]
