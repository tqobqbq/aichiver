from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from aichiver.site_ai.package.layout import PackageLayout
from aichiver.site_ai.source.current import CurrentReleaseReader
from aichiver.site_ai.source.exports import CommitExportStore
from aichiver.site_ai.source.repository import PackageRepository
from aichiver.site_ai.source.workspaces import CandidateWorkspaceStore


class _Result:
    def __init__(self, row: object | None) -> None:
        self._row = row

    def one_or_none(self) -> object | None:
        return self._row


class _Session:
    def __init__(self, row: object | None) -> None:
        self.row = row
        self.closed = False

    def execute(self, _statement: object) -> _Result:
        return _Result(self.row)

    def close(self) -> None:
        self.closed = True


def _source_graph(tmp_path: Path) -> tuple[
    PackageLayout,
    CandidateWorkspaceStore,
    PackageRepository,
    CommitExportStore,
]:
    project = tmp_path / "project"
    default = project / "scripts" / "site_packages" / "0"
    default.mkdir(parents=True)
    layout = PackageLayout(tmp_path / "state", default, project_root=project)
    layout.ensure_directories()
    candidates = CandidateWorkspaceStore(layout)
    repository = PackageRepository(layout)
    repository.ensure()
    return layout, candidates, repository, CommitExportStore(layout, repository)


def test_package_zero_reads_application_deployment_source_directly(tmp_path: Path) -> None:
    layout, _candidates, _repository, exports = _source_graph(tmp_path)
    (layout.default_package_root / "router.py").write_bytes(b"deployed")
    sessions: list[_Session] = []

    def session_factory() -> _Session:
        session = _Session(None)
        sessions.append(session)
        return session

    snapshot = CurrentReleaseReader(
        layout,
        exports,
        session_factory,  # type: ignore[arg-type]
        application_deployment_revision="aichiver-test-deployment",
    ).current(0)

    assert snapshot.source == layout.default_package_root
    assert snapshot.revision == "aichiver-test-deployment"
    assert snapshot.source.joinpath("router.py").read_bytes() == b"deployed"
    assert sessions == []


def test_nonzero_current_revision_comes_only_from_db_and_rebuilds_export(
    tmp_path: Path,
) -> None:
    layout, candidates, repository, exports = _source_graph(tmp_path)
    work = candidates.prepare(job_id=10, claim_epoch=1, source=None)
    (work / "router.py").write_bytes(b"db-current")
    candidate = repository.commit_candidate(
        package_id=9,
        job_id=10,
        claim_epoch=1,
        expected_current=None,
        base_commit=None,
    )
    repository.retain_revision(9, candidate.commit_oid)
    sessions: list[_Session] = []

    def session_factory() -> _Session:
        session = _Session(
            SimpleNamespace(
                is_active=True,
                current_commit_oid=candidate.commit_oid,
            )
        )
        sessions.append(session)
        return session

    reader = CurrentReleaseReader(
        layout,
        exports,
        session_factory,  # type: ignore[arg-type]
        application_deployment_revision="unused-for-nonzero",
    )
    first = reader.current(9)
    assert first.revision == candidate.commit_oid
    assert first.source == layout.release(9, candidate.commit_oid)
    assert first.source.joinpath("router.py").read_bytes() == b"db-current"
    assert sessions[-1].closed is True

    assert exports.discard(package_id=9, commit_oid=candidate.commit_oid)
    rebuilt = reader.current(9)
    assert rebuilt == first
    assert rebuilt.source.joinpath("router.py").read_bytes() == b"db-current"
