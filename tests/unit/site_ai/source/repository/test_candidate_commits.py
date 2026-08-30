from __future__ import annotations

from pathlib import Path

from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.source.workspaces import CandidateWorkspaceStore


def _repository(
    tmp_path: Path,
) -> tuple[PackageLayout, CandidateWorkspaceStore, PackageRepository]:
    default = tmp_path / "project" / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    state = tmp_path / "state"
    layout = PackageLayout(state, default, project_root=tmp_path / "project")
    layout.ensure_directories()
    candidates = CandidateWorkspaceStore(layout)
    repository = PackageRepository(layout)
    repository.ensure()
    return layout, candidates, repository


def test_candidate_commit_uses_epoch_private_index_and_reuses_same_tree(
    tmp_path: Path,
) -> None:
    layout, candidates, repository = _repository(tmp_path)
    work = candidates.prepare(job_id=7, claim_epoch=1, source=None)
    (work / "router.py").write_text("def route(ctx, url): return None\n")

    first = repository.commit_candidate(
        package_id=5,
        job_id=7,
        claim_epoch=1,
        expected_current=None,
        base_commit=None,
    )
    second = repository.commit_candidate(
        package_id=5,
        job_id=7,
        claim_epoch=1,
        expected_current=first.commit_oid,
        base_commit=first.commit_oid,
    )

    assert first.created_commit is True
    assert second.created_commit is False
    assert second.commit_oid == first.commit_oid
    assert repository.candidate_commit(7, 1) == first.commit_oid
    assert layout.candidate_index("7", 1).is_file()


def test_claim_epoch_refs_revision_reachability_and_exact_export(tmp_path: Path) -> None:
    layout, candidates, repository = _repository(tmp_path)
    first_work = candidates.prepare(job_id="8", claim_epoch=1, source=None)
    (first_work / "router.py").write_bytes(b"first")
    first = repository.commit_candidate(
        package_id=6,
        job_id="8",
        claim_epoch=1,
        expected_current=None,
        base_commit=None,
    )

    second_work = candidates.prepare(job_id="8", claim_epoch=2, source=None)
    (second_work / "router.py").write_bytes(b"second")
    second = repository.commit_candidate(
        package_id=6,
        job_id="8",
        claim_epoch=2,
        expected_current=None,
        base_commit=first.commit_oid,
    )

    assert repository.candidate_commit("8", 1) == first.commit_oid
    assert repository.candidate_commit("8", 2) == second.commit_oid
    revision_ref = repository.retain_revision(6, second.commit_oid)
    assert revision_ref == f"refs/packages/6/revisions/{second.commit_oid}"
    assert repository.read_ref(revision_ref, require_commit=True) == second.commit_oid

    destination = tmp_path / "export"
    exported = repository.export_commit(second.commit_oid, destination)
    assert exported.commit_oid == second.commit_oid
    assert exported.source.joinpath("router.py").read_bytes() == b"second"
