from __future__ import annotations

from pathlib import Path

from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.runtime.governance_snapshots import GovernanceSnapshotResolver
from aichiver.site_ai.runtime.protocol.operations import ValidationOperation
from aichiver.site_ai.source.candidates import CandidateScope, CandidateStore
from aichiver.site_ai.source.releases import PackageReleaseStore
from aichiver.site_ai.source.repository import PackageRepository


def test_validation_resolver_pins_the_sealed_candidate_tree(tmp_path: Path) -> None:
    project = tmp_path / "project"
    layout = PackageLayout(
        state_root=tmp_path / "package-state",
        default_package_root=project / "scripts" / "site_packages" / "0",
        project_root=project,
    )
    repository = PackageRepository(layout)
    releases = PackageReleaseStore(layout, repository)
    candidates = CandidateStore(layout.candidates)
    candidates.ensure()
    scope = CandidateScope(job_id=7, claim_epoch=1)
    workspace = candidates.create_workspace(scope, package_id=-12)
    (workspace / "router.py").write_text(
        "def route(ctx, url): return object()\n",
        encoding="utf-8",
    )
    (workspace / "lifecycle.py").write_text(
        "def prepare(ctx): return None\ndef trial(ctx): return None\n",
        encoding="utf-8",
    )
    seal = candidates.freeze(scope)

    class Frontend:
        def frontend_action(self, operation):
            raise AssertionError(operation)

    resolver = GovernanceSnapshotResolver(
        candidates=candidates,
        releases=releases,
        frontend=Frontend(),
        activation_admission=lambda _operation: None,
    )
    snapshot = resolver.validation(
        ValidationOperation("job-7", scope.job_id, seal.digest)
    )

    assert snapshot.kind == "candidate"
    assert snapshot.package_id == -12
    assert snapshot.candidate_id == scope.job_id
    assert snapshot.digest == seal.digest
    assert snapshot.source == candidates.snapshot_path(seal)
